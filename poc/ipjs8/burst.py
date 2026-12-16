"""JS8 burst segmentation, and the per-speed constants of the JS8 bearer.

draft-pesce-ndas-js8-00, "Bursts: Carrying an NDAS PDU Across Frames" and
"Speeds".

A JS8 frame carries 75 information bits: a 72-bit message field followed by a
three-bit transmission-type field.  In a J-NATIVE frame the message field is
opaque to JS8 (see ``ipjs8.frame``), so NDAS has 72 bits -- nine octets -- per
frame.  That is smaller than any useful NDAS PDU, so one PDU is carried in a
burst of one to sixteen frames.  The first octet of each frame payload is the
burst header:

     0   1   2   3   4   5   6   7
   +---+---+---+---+---+---+---+---+
   | S | E |  BID  |     INDEX     |
   +---+---+---+---+---+---+---+---+

leaving eight octets of segment, so sixteen frames carry 128 octets: the
maximum PDU size on a JS8 link, NDAS header included.  Every segment but the
last is eight octets; the last is one to eight, and its length minus one is
carried in the three transmission-type bits of the frame bearing E, which are
zero in every other frame.  Octets after it are padding and must be zero.  That is a different
quantity from the NDAS MTU.  A 128-octet datagram sent uncompressed is a
129-octet PDU with its short header, so it goes as two NDAS fragments; eight
fragments of at most 127 octets of datagram each put an upper bound of 1016
octets on the NDAS MTU of a JS8 link.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple

FRAME_PAYLOAD_OCTETS = 9        # 72 bits
SEGMENT_OCTETS = FRAME_PAYLOAD_OCTETS - 1      # 8
MAX_FRAMES = 16
MAX_PDU_OCTETS = SEGMENT_OCTETS * MAX_FRAMES   # 128
#: Eight NDAS fragments, each a short header and up to 127 octets of datagram.
MAX_NDAS_FRAGMENTS = 8
MAX_MTU = MAX_NDAS_FRAGMENTS * (MAX_PDU_OCTETS - 1)      # 1016
#: T_burst, in slot periods after the most recent frame of a burst.
T_BURST_SLOTS = 4

#: Symbols per frame and the sample rate the symbol lengths are given at.
SYMBOLS = 79
SAMPLE_RATE = 12000


class BurstError(ValueError):
    """A burst could not be built or reassembled."""


class BurstFrame(bytes):
    """One frame of a burst: the nine-octet payload (header and segment),
    carrying as ``ttype`` the three transmission-type bits that travel with
    it in the JS8 frame."""

    def __new__(cls, payload: bytes, ttype: int = 0) -> "BurstFrame":
        if not 0 <= ttype <= 7:
            raise BurstError("transmission-type field is three bits")
        obj = super().__new__(cls, payload)
        obj.ttype = ttype
        return obj

    @property
    def payload(self) -> bytes:
        return bytes(self)


class Speed(NamedTuple):
    """One row of the draft's speed table, plus the per-speed timing it
    states elsewhere.  The transmit time is 79 symbol periods and the
    bandwidth eight times the symbol rate, from the symbol lengths in the
    JS8Call source."""
    slot: float            # slot period, s
    tx: float              # transmit time, s
    bandwidth: float       # Hz
    sensitivity: float     # dB, 50 % decode threshold in 2500 Hz
    duty: float            # percent of the slot spent transmitting
    nsps: int              # samples per symbol at 12000 samples/s
    tx_delay: float        # transmission start after the slot boundary, s
    time_bound: float      # "The Time Reference Problem": max clock error, s
    submode: int           # JS8Call's numeric speed (MODE.SET_SPEED)


def _speed(slot: float, nsps: int, sens: float, delay: float, bound: float,
           submode: int) -> Speed:
    tx = round(SYMBOLS * nsps / SAMPLE_RATE, 2)
    return Speed(slot, tx, 8.0 * SAMPLE_RATE / nsps, sens,
                 round(100.0 * tx / slot), nsps, delay, bound, submode)


SPEEDS: Dict[str, Speed] = {
    "slow":   _speed(30.0, 3840, -28.0, 0.5, 1.0, 4),
    "normal": _speed(15.0, 1920, -24.0, 0.5, 1.0, 0),
    "fast":   _speed(10.0, 1200, -20.0, 0.2, 1.0, 1),
    "js8-40": _speed(6.0, 600, -18.0, 0.1, 0.5, 2),     # formerly Turbo
    "js8-60": _speed(4.0, 384, -16.0, 0.1, 0.5, 8),
}
#: "Speeds": Normal is the RECOMMENDED default; JS8 60 MUST NOT be.
DEFAULT_SPEED = "normal"
SPEED_BY_SUBMODE = {v.submode: k for k, v in SPEEDS.items()}


def guard_time(speed: str = DEFAULT_SPEED) -> float:
    """Seconds between the end of a transmission and the next slot boundary,
    within which the transmit-to-receive turnaround must complete."""
    sp = SPEEDS[speed]
    return sp.slot - sp.tx_delay - sp.tx


def t_burst(speed: str = DEFAULT_SPEED) -> float:
    """The default T_burst: four slot periods."""
    return T_BURST_SLOTS * SPEEDS[speed].slot


def frame_rate(speed: str = DEFAULT_SPEED) -> float:
    """Payload bit/s while transmitting in consecutive slots, after the burst
    header.  Halve for one direction under even/odd slot allocation."""
    slot = SPEEDS[speed][0]
    return SEGMENT_OCTETS * 8 / slot


def native_rate(speed: str = DEFAULT_SPEED) -> float:
    """The same figure before the burst header is deducted: 72 bits per
    slot."""
    return 72.0 / SPEEDS[speed][0]


def build(pdu: bytes, bid: int) -> List[BurstFrame]:
    """Split an NDAS PDU into burst frames.

    Every segment is eight octets except the last, which is one to eight,
    zero-padded to eight; its length minus one goes in the transmission-type
    bits of the frame bearing E, and those bits are zero in every other
    frame.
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
    out: List[BurstFrame] = []
    for i, seg in enumerate(segs):
        s = 1 if i == 0 else 0
        e = 1 if i == len(segs) - 1 else 0
        hdr = (s << 7) | (e << 6) | (bid << 4) | i
        out.append(BurstFrame(bytes([hdr]) + seg.ljust(SEGMENT_OCTETS, b"\x00"),
                              len(seg) - 1 if e else 0))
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
    """Burst reassembly with the T_burst timer.

    The PDU length is exact: eight octets for every frame before the one
    bearing E, and the transmission-type bits of that frame plus one.
    """

    def __init__(self, t_burst: float = 60.0, clock=time.monotonic) -> None:
        self.t_burst = t_burst
        self._clock = clock
        self._cur: Optional[Partial] = None
        self.stats = {"delivered": 0, "timed_out": 0, "orphans": 0,
                      "restarted": 0, "bad_padding": 0, "bad_ttype": 0}

    def feed(self, frame: bytes, ttype: Optional[int] = None
             ) -> Optional[bytes]:
        """Offer one burst frame and its transmission-type bits (by default
        those of a :class:`BurstFrame`, else zero); returns the PDU when the
        burst is complete."""
        if ttype is None:
            ttype = getattr(frame, "ttype", 0)
        self.expire()
        s, e, bid, index = parse_header(frame)
        seg = frame[1:]
        if not 0 <= ttype <= 7:
            raise BurstError("transmission-type field is three bits")

        if not e and ttype:
            # Non-zero length bits outside the final frame: discard the burst.
            self.stats["bad_ttype"] += 1
            if self._cur is not None and (s or self._cur.bid == bid):
                self._cur = None
            return None
        if s:
            if index != 0:
                raise BurstError("S set but INDEX is not 0")
            if self._cur is not None:
                self.stats["restarted"] += 1
            self._cur = Partial(bid=bid)
        if self._cur is None or self._cur.bid != bid:
            self.stats["orphans"] += 1
            return None

        if e:
            n = ttype + 1
            if any(seg[n:]):
                self.stats["bad_padding"] += 1
                self._cur = None
                return None
            seg = seg[:n]
            self._cur.last = index
        self._cur.frames[index] = seg
        self._cur.touched = self._clock()

        p = self._cur
        if p.last is None or any(i not in p.frames for i in range(p.last + 1)):
            return None
        if any(len(p.frames[i]) != SEGMENT_OCTETS for i in range(p.last)):
            # A frame below the final index was itself marked final.
            self.stats["bad_padding"] += 1
            self._cur = None
            return None

        raw = b"".join(p.frames[i] for i in range(p.last + 1))
        self._cur = None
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


#: "The Cost of J-API".  JS8Call sends "<peercall> ND<base32>" as one
#: directed frame carrying both call signs, then data frames of text.  These
#: characters-per-data-frame figures were computed with JS8Call v2.3.1's
#: encoder for the default alphabet and random PDUs of 1 to 128 octets (not
#: measured on air) and are conservative: at Normal, where JS8Call picks the
#: better of its Huffman and dense codes, no message needed more data frames
#: than ceil(C / 10) for C characters; at the other speeds, dense code only,
#: none needed more than ceil(C / 7).  No message at any speed needed more
#: than ceil(C / 6), the bound the draft's completion fallback uses.
API_CHARS_PER_FRAME = {"normal": 10}
API_CHARS_PER_FRAME_OTHER = 7
API_CHARS_PER_FRAME_BOUND = 6


def api_frames(chars: int, speed: str = DEFAULT_SPEED) -> int:
    """Frames JS8Call uses for a J-API message of *chars* characters after
    the call sign (prefix included): one directed frame and the data
    frames."""
    cpf = API_CHARS_PER_FRAME.get(speed, API_CHARS_PER_FRAME_OTHER)
    return 1 + -(-chars // cpf)


def api_frames_bound(chars: int) -> int:
    """The frame count "Slot Discipline" tells a J-API implementation to
    assume when it cannot observe its own transmission completing."""
    return 1 + -(-chars // API_CHARS_PER_FRAME_BOUND)


def frames_for(pdu_octets: int) -> int:
    return -(-pdu_octets // SEGMENT_OCTETS)


def burst_seconds(pdu_octets: int, speed: str = DEFAULT_SPEED,
                  slot_share: int = 2) -> float:
    """Wall-clock seconds for a burst.

    *slot_share* is 2 under the even/odd allocation of "Slot Discipline",
    where a station owns every other slot, and 1 if it owns consecutive slots.
    """
    return frames_for(pdu_octets) * SPEEDS[speed][0] * slot_share


def burst_airtime(pdu_octets: int, speed: str = DEFAULT_SPEED) -> float:
    """Seconds actually spent transmitting a burst: what the duty cycle is
    charged, as opposed to the wall-clock time of :func:`burst_seconds`."""
    return frames_for(pdu_octets) * SPEEDS[speed].tx
