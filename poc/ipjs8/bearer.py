"""JS8 bearer: NDAS over JS8.

draft-pesce-ndas-js8-00.

The J-API profile carries NDAS PDUs as JS8Call directed-message text through
the application's JSON interface.  The J-NATIVE profile would use the JS8
physical layer directly; its burst layer is implemented here and its modem is
not, for the reason given in Appendix A.
"""

from __future__ import annotations

import logging
from typing import List, Optional

from ndas.bearer import Bearer, Received
from ndas.pdu import FcsMode

from . import burst
from .api import Js8CallClient
from .base32 import DEFAULT as B32
from .base32 import Base32Error, Codec

log = logging.getLogger("ndas.js8")


class Js8ApiBearer(Bearer):
    """The J-API profile: an unmodified JS8Call through its JSON interface."""

    name = "js8-api"
    fcs = FcsMode.OMITTED          # Section 5: JS8's CRC-12 and LDPC suffice
    max_pdu = 128

    def __init__(self, client: Js8CallClient, peer_call: str,
                 speed: str = burst.DEFAULT_SPEED,
                 codec: Optional[Codec] = None,
                 slot_share: int = 2) -> None:
        self.client = client
        self.peer_call = peer_call.upper()
        self.speed = speed
        self.codec = codec or B32
        #: 2 under the even/odd slot allocation of Section 6.
        self.slot_share = slot_share
        self.stats = {"sent": 0, "refused_queue": 0, "received": 0,
                      "non_ndas": 0}

    @property
    def rate_bps(self) -> float:
        # Section 5.2.4: the J-API figure is an estimate, 40 to 60 percent of
        # the J-NATIVE goodput.  The midpoint is used here and the
        # implementation should report measured goodput instead.
        return burst.frame_rate(self.speed) * 0.5 / self.slot_share

    def airtime(self, wire_octets: int) -> float:
        chars = self.codec.chars_for(wire_octets)
        # JS8's text encoder is variable-length; charge 6 bits per character,
        # the same mid-range assumption the simulator uses, and say so.
        frames = max(1, int(-(-chars * 6 // 72)))
        return frames * burst.SPEEDS[self.speed][0] * self.slot_share

    def send(self, wire: bytes) -> float:
        text = self.codec.encode(wire)
        if not self.client.send_directed(self.peer_call, text):
            self.stats["refused_queue"] += 1
            raise RuntimeError(
                "JS8Call already has a message outstanding; Section 5.2.2 "
                "bounds the queue to one because it cannot be flow controlled "
                "or easily cancelled by the operator")
        self.stats["sent"] += 1
        return self.airtime(len(wire))

    def recv(self, timeout: float = 0.0) -> Optional[Received]:
        d = self.client.poll_directed(timeout)
        if d is None:
            return None
        try:
            wire = self.codec.decode(d.text)
        except Base32Error as exc:
            self.stats["non_ndas"] += 1
            # Section 5.2.1: surface it, since it is probably a person.
            log.warning("message from %s is not NDAS traffic (%s): %r",
                        d.frm, exc, d.text[:60])
            return None
        self.stats["received"] += 1
        return Received(wire, True, float(d.snr) if d.snr is not None else None)

    def identify(self, callsign: str) -> float:
        """Section 8: identification is automatic in J-API, because JS8Call
        puts the call sign in every directed message it sends."""
        log.info("identification is implicit in J-API: JS8Call includes %s "
                 "in every directed message", callsign)
        return 0.0

    def is_busy(self) -> bool:
        """RX.ACTIVITY and RX.SPOT events indicate channel occupancy."""
        msg = self.client.poll()
        while msg is not None:
            if msg.get("type") in ("RX.ACTIVITY", "RX.SPOT"):
                return True
            msg = self.client.poll()
        return False


class Js8NativeBearer(Bearer):
    """The J-NATIVE profile.  Burst layer complete, modem not.

    Appendix A: the LDPC(174,87) generator matrix is published only as a table
    in the WSJT-X source distribution, so this bearer carries the burst layer
    and raises on transmit until a modem is supplied.
    """

    name = "js8-native"
    fcs = FcsMode.OMITTED
    max_pdu = burst.MAX_PDU_OCTETS

    def __init__(self, speed: str = burst.DEFAULT_SPEED, modem=None,
                 slot_share: int = 2) -> None:
        self.speed = speed
        self.modem = modem
        self.slot_share = slot_share
        self._bid = 0
        self.reasm = burst.Reassembler()
        self.inbox: List[Received] = []
        self.sent_frames: List[bytes] = []

    @property
    def rate_bps(self) -> float:
        return burst.frame_rate(self.speed) / self.slot_share

    def airtime(self, wire_octets: int) -> float:
        return burst.burst_seconds(wire_octets, self.speed, self.slot_share)

    def send(self, wire: bytes) -> float:
        frames = burst.build(wire, self._bid)
        self._bid = (self._bid + 1) & 3
        self.sent_frames.extend(frames)
        if self.modem is None:
            raise NotImplementedError(
                "J-NATIVE needs a JS8 modem implementing LDPC(174,87); see "
                "draft-pesce-ndas-js8-00 Appendix A. The burst layer is "
                "complete and testable: use feed_frames() against it.")
        for f in frames:
            self.modem.send_frame(f)
        return self.airtime(len(wire))

    def recv(self, timeout: float = 0.0) -> Optional[Received]:
        return self.inbox.pop(0) if self.inbox else None

    def feed_frames(self, frames: List[bytes], pdu_length=None) -> None:
        """Offer received frame payloads to the burst reassembler."""
        self.reasm.pdu_length = pdu_length
        for f in frames:
            out = self.reasm.feed(f)
            if out is not None:
                self.inbox.append(Received(out, True))
