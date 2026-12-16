"""The bearer interface.

draft-pesce-ndas-morse-00, "Model": the service NDAS requires downward is
the ability to transmit an octet string of a mapping-determined maximum
length, to be told when transmission completed, and to be delivered received
octet strings with an indication of whether the bearer's own integrity check
passed.

Everything mapping-specific lives behind this interface, which is what lets
one NDAS implementation drive Morse, JS8 and JTTY unchanged.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass
from typing import FrozenSet, List, Optional

from .pdu import FcsMode


@dataclass
class Received:
    wire: bytes
    ok: bool = True            # did the bearer's own check pass
    snr_db: Optional[float] = None
    note: str = ""


class Bearer(abc.ABC):
    """One mapping's transmit and receive path."""

    name = "abstract"
    #: Largest NDAS PDU, in octets, the mapping can carry in one unit.
    max_pdu = 128
    #: Whether this mapping carries the NDAS frame check sequence.
    fcs = FcsMode.REQUIRED
    #: Nominal payload bit/s while transmitting, for the timer scaling of
    #: "Timers".
    rate_bps = 7.11
    #: The profile this station transmits in, carried in PARAM of HELLO and
    #: HELLO-ACK, or None if the mapping has no profile identifiers to
    #: negotiate.
    profile: Optional[int] = None
    #: Profiles this bearer can receive.  A HELLO proposing any other is
    #: answered with ABORT, reason 2.  None means "do not check".
    supported_profiles: Optional[FrozenSet[int]] = None

    @abc.abstractmethod
    def send(self, wire: bytes) -> float:
        """Transmit (or queue) one serialized PDU.  Returns its airtime: the
        seconds the transmitter is keyed, which is what the duty cycle is
        charged.  A bearer that will not transmit now raises RuntimeError
        (or a subclass) saying why; the engine logs it and drops the PDU."""

    @abc.abstractmethod
    def recv(self, timeout: float = 0.0) -> Optional[Received]:
        """Return one received PDU, or None."""

    def is_busy(self) -> bool:
        """Is the channel occupied?  "Channel Access" requires this to be real;
        a bearer that cannot measure it MUST say so rather than return
        False."""
        return False

    def airtime(self, wire_octets: int) -> float:
        """Predicted transmitting time, in seconds: what the duty cycle of
        "Channel Access" is charged."""
        return wire_octets * 8 / self.rate_bps

    def wallclock(self, wire_octets: int) -> float:
        """Predicted elapsed time to deliver a PDU, in seconds, which is what
        the timers of "Timers" scale with.  The same as :meth:`airtime` for a
        bearer that transmits continuously; longer for a slotted one."""
        return self.airtime(wire_octets)

    def identify(self, callsign: str) -> float:
        """Send station identification in the bearer's own native form.

        "Station Identification" requires identification a listener can read:
        on Morse, the call sign keyed as plain-language Morse outside the NDAS
        framing; on JS8 and JTTY, identification in the bearer's own mode.
        Returns the airtime.  A bearer that does not override this falls back
        to an NDAS ID PDU in the engine.
        """
        raise NotImplementedError(
            f"{self.name} does not implement native identification")

    def close(self) -> None:
        pass


class LoopbackBearer(Bearer):
    """A pair of in-memory bearers, for testing the engine without radios.

    Created with :func:`loopback_pair`.
    """

    name = "loopback"

    def __init__(self, max_pdu: int = 128, fcs: FcsMode = FcsMode.REQUIRED,
                 rate_bps: float = 7.11, loss: float = 0.0,
                 seed: Optional[int] = None) -> None:
        import random
        self.max_pdu = max_pdu
        self.fcs = fcs
        self.rate_bps = rate_bps
        self.loss = loss
        self._rng = random.Random(seed)
        self.peer: Optional["LoopbackBearer"] = None
        self.inbox: List[Received] = []
        self.sent: List[bytes] = []
        self.stats = {"sent": 0, "dropped": 0, "received": 0}

    def send(self, wire: bytes) -> float:
        if len(wire) > self.max_pdu + 4:
            raise ValueError(f"{len(wire)} octets exceeds what {self.name} "
                             f"can carry")
        self.sent.append(wire)
        self.stats["sent"] += 1
        if self.peer is not None:
            if self._rng.random() < self.loss:
                self.stats["dropped"] += 1
            else:
                self.peer.inbox.append(Received(wire, True, -10.0))
        return self.airtime(len(wire))

    def recv(self, timeout: float = 0.0) -> Optional[Received]:
        if not self.inbox:
            return None
        self.stats["received"] += 1
        return self.inbox.pop(0)

    def identify(self, callsign: str) -> float:
        return 2.0

    def pending(self) -> int:
        return len(self.inbox)


def loopback_pair(**kw) -> tuple[LoopbackBearer, LoopbackBearer]:
    """Two bearers wired to each other."""
    a = LoopbackBearer(seed=kw.pop("seed_a", 1), **kw)
    b = LoopbackBearer(seed=kw.pop("seed_b", 2), **kw)
    a.peer, b.peer = b, a
    return a, b
