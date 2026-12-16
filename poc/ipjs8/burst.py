"""JS8 burst segmentation.

draft-pesce-ndas-js8-00 Section 4.

A JS8 frame carries 75 information bits, of which a three-bit frame type
leaves 72 -- nine octets.  That is smaller than any useful NDAS PDU, so one
PDU is carried in a burst of one to sixteen frames.  The first octet of each
frame payload is the burst header:

     0   1   2   3   4   5   6   7
   +---+---+---+---+---+---+---+---+
   | S | E |  BID  |     INDEX     |
   +---+---+---+---+---+---+---+---+

leaving eight octets of segment, so sixteen frames carry 128 octets, which is
exactly the default NDAS MTU.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

FRAME_PAYLOAD_OCTETS = 9        # 72 bits
SEGMENT_OCTETS = FRAME_PAYLOAD_OCTETS - 1      # 8
MAX_FRAMES = 16
MAX_PDU_OCTETS = SEGMENT_OCTETS * MAX_FRAMES   # 128

#: Slot period and transmit time per speed, from the JS8Call documentation.
SPEEDS: Dict[str, Tuple[float, float, float, str]] = {
    # name:      (slot s, tx s, bandwidth Hz, sensitivity dB)
    "slow":      (30.0, 25.28, 25.0, "-28"),
    "normal":    (15.0, 12.64, 50.0, "-24"),
    "fast":      (10.0, 7.90, 80.0, "-20"),
    "js8-40":    (6.0, 3.95, 160.0, "-18"),
    "js8-60":    (4.0, 3.00, 250.0, "-16"),
}
DEFAULT_SPEED = "normal"


class BurstError(ValueError):
    """A burst could not be built or reassembled."""


def frame_rate(speed: str = DEFAULT_SPEED) -> float:
    """Payload bit/s while transmitting in consecutive slots, after the burst
    header.  Halve for one direction under even/odd slot allocation."""
    slot = SPEEDS[speed][0]
    return SEGMENT_OCTETS * 8 / slot


def native_rate(speed: str = DEFAULT_SPEED) -> float:
    """The same figure before the burst header is deducted: 72 bits per
    slot."""
    return 72.0 / SPEEDS[speed][0]


def build(pdu: bytes, bid: int) -> List[bytes]:
    """Split an NDAS PDU into frame payloads of nine octets each.

    The final segment is one to eight octets and its length is not
    transmitted; the receiver recovers the PDU length from the PDU itself and
    treats trailing octets as padding, which must be zero.
    """
    if not pdu:
        raise BurstError("refusing to send an empty PDU")
    if len(pdu) > MAX_PDU_OCTETS:
        raise BurstError(f"{len(pdu)} octets exceeds the {MAX_PDU_OCTETS}-octet "
                         f"maximum for one burst")
    if not 0 <= bid <= 3:
        raise BurstError("burst identifier is two bits")

    segs = [pdu[i:i + SEGMENT_OCTETS]
            for i in range(0, len(pdu), SEGMENT_OCTETS)]
    out: List[bytes] = []
    for i, seg in enumerate(segs):
        s = 1 if i == 0 else 0
        e = 1 if i == len(segs) - 1 else 0
        hdr = (s << 7) | (e << 6) | (bid << 4) | i
        out.append(bytes([hdr]) + seg.ljust(SEGMENT_OCTETS, b"\x00"))
    return out


def parse_header(frame: bytes) -> Tuple[int, int, int, int]:
    """-> (S, E, BID, INDEX)."""
    if len(frame) != FRAME_PAYLOAD_OCTETS:
        raise BurstError(f"frame payload is {len(frame)} octets, "
                         f"expected {FRAME_PAYLOAD_OCTETS}")
    h = frame[0]
    return (h >> 7) & 1, (h >> 6) & 1, (h >> 4) & 3, h & 0x0F


@dataclass
class Partial:
    bid: int
    frames: Dict[int, bytes] = field(default_factory=dict)
    last: Optional[int] = None
    touched: float = field(default_factory=time.monotonic)


class Reassembler:
    """Burst reassembly with the T_burst timer of Section 4.

    *pdu_length* is a callable that, given the concatenated segment octets,
    returns the true PDU length -- supplied by the caller because only NDAS
    knows how to read its own headers.  If it returns None the burst is
    delivered whole and the caller strips the padding.
    """

    def __init__(self, t_burst: float = 60.0, pdu_length=None,
                 clock=time.monotonic) -> None:
        self.t_burst = t_burst
        self.pdu_length = pdu_length
        self._clock = clock
        self._cur: Optional[Partial] = None
        self.stats = {"delivered": 0, "timed_out": 0, "orphans": 0,
                      "restarted": 0, "bad_padding": 0}

    def feed(self, frame: bytes) -> Optional[bytes]:
        self.expire()
        s, e, bid, index = parse_header(frame)
        seg = frame[1:]

        if s:
            if index != 0:
                raise BurstError("S set but INDEX is not 0")
            if self._cur is not None:
                self.stats["restarted"] += 1
            self._cur = Partial(bid=bid)
        if self._cur is None or self._cur.bid != bid:
            self.stats["orphans"] += 1
            return None

        self._cur.frames[index] = seg
        self._cur.touched = self._clock()
        if e:
            self._cur.last = index

        p = self._cur
        if p.last is None or any(i not in p.frames for i in range(p.last + 1)):
            return None

        raw = b"".join(p.frames[i] for i in range(p.last + 1))
        self._cur = None
        if self.pdu_length is not None:
            n = self.pdu_length(raw)
            if n is None or not 1 <= n <= len(raw):
                self.stats["bad_padding"] += 1
                return None
            if any(raw[n:]):
                self.stats["bad_padding"] += 1
                return None
            raw = raw[:n]
        self.stats["delivered"] += 1
        return raw

    def expire(self) -> bool:
        if self._cur is None:
            return False
        if self._clock() - self._cur.touched > self.t_burst:
            self._cur = None
            self.stats["timed_out"] += 1
            return True
        return False

    def reset(self) -> None:
        self._cur = None

    def missing(self) -> List[int]:
        p = self._cur
        if p is None or p.last is None:
            return []
        return [i for i in range(p.last + 1) if i not in p.frames]


def frames_for(pdu_octets: int) -> int:
    return -(-pdu_octets // SEGMENT_OCTETS)


def burst_seconds(pdu_octets: int, speed: str = DEFAULT_SPEED,
                  slot_share: int = 2) -> float:
    """Wall-clock seconds for a burst.

    *slot_share* is 2 under the even/odd allocation of Section 6, where a
    station owns every other slot, and 1 if it owns consecutive slots.
    """
    return frames_for(pdu_octets) * SPEEDS[speed][0] * slot_share
