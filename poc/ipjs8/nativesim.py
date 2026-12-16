"""A simulated J-NATIVE channel, for testing everything above the LDPC code.

draft-pesce-ndas-js8-00, "Reference Implementation Notes".

The LDPC(174,87) codec and the waveform are not implemented, so this models
the channel at the level of 87-bit codewords: what one station's modem
transmits in a slot, every other station's modem "decodes" in that slot,
subject to independent per-frame loss.  Time is simulated, slot by slot, so
a 16-frame burst at Normal speed takes no real time at all.

:class:`SimModem` stands in for a modem.  Its ``heartbeat`` is NOT JS8Call's
encoding of a heartbeat -- that packing belongs to the real modem -- only a
75-bit value that carries the call sign recognisably, so the identification
path can be exercised.
"""

from __future__ import annotations

import random
from typing import Dict, List, Optional, Tuple

from . import burst, slots
from .frame import INFO_BITS
from .slots import TimeReference

#: 2026-12-16 00:00:00 UTC, an arbitrary simulated start at a day boundary.
EPOCH = 1797379200.0


class ManualClock:
    def __init__(self, t: float = EPOCH) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class SimModem:
    """One station's modem on a :class:`SlotAir`."""

    def __init__(self, air: "SlotAir", name: str,
                 offset: Optional[float] = None) -> None:
        self.air = air
        self.name = name
        self.offset = offset
        self.bearer = None

    def transmit(self, codeword: int, at: float) -> None:
        self.air.on_air.append((at, self.name, codeword, self.offset))

    def heartbeat(self, callsign: str) -> int:
        """A stand-in, not JS8Call's packing: the call sign as ASCII, padded
        to 75 bits."""
        raw = callsign.upper().encode("ascii")[:9].ljust(9, b" ")
        return int.from_bytes(raw, "big") << 3 & ((1 << INFO_BITS) - 1)


class SlotAir:
    """A shared channel stepped one slot at a time."""

    def __init__(self, speed: str = burst.DEFAULT_SPEED, loss: float = 0.0,
                 seed: Optional[int] = None,
                 clock: Optional[ManualClock] = None) -> None:
        self.speed = speed
        self.loss = loss
        self.rng = random.Random(seed)
        self.clock = clock or ManualClock()
        self.modems: Dict[str, SimModem] = {}
        self.on_air: List[Tuple[float, str, int, Optional[float]]] = []
        self.log: List[Tuple[float, str, int]] = []
        self.lost = 0

    @property
    def period(self) -> float:
        return burst.SPEEDS[self.speed].slot

    def attach(self, name: str, bearer, offset: Optional[float] = None) -> SimModem:
        m = SimModem(self, name, offset)
        m.bearer = bearer
        bearer.modem = m
        self.modems[name] = m
        return m

    def step(self) -> None:
        """Advance to the next slot boundary, let every station transmit, and
        deliver what was sent."""
        boundary = slots.slot_start(self.clock.t, self.speed)
        if boundary < self.clock.t - 1e-9:
            boundary += self.period
        self.clock.t = boundary
        for m in self.modems.values():
            m.bearer.on_slot(boundary)
        sent, self.on_air = self.on_air, []
        for at, frm, cw, off in sent:
            self.log.append((at, frm, cw))
            for name, m in self.modems.items():
                if name == frm:
                    continue
                if self.rng.random() < self.loss:
                    self.lost += 1
                    continue
                m.bearer.receive(cw, at=at, offset=off, snr=-10.0)
        # Leave the clock inside the slot, just after the transmissions.
        self.clock.t = boundary + self.period - 0.01

    def run(self, n: int) -> None:
        for _ in range(n):
            self.step()

    def run_until(self, done, max_slots: int = 200) -> int:
        for i in range(max_slots):
            if done():
                return i
            self.step()
        return max_slots


def native_pair(call_a: str, call_b: str, mask: Optional[int] = None,
                speed: str = burst.DEFAULT_SPEED, loss: float = 0.0,
                seed: Optional[int] = None,
                t_lbt: float = 5.0, error: Optional[float] = 0.05):
    """Two J-NATIVE bearers on one simulated channel.

    Returns (a, b, air).  Both share the air's clock as their time source,
    with the given estimated *error*.  *mask* None is JS8-NDAS-MASK.
    """
    from .bearer import Js8NativeBearer
    air = SlotAir(speed, loss, seed)
    bearers = []
    for me, peer in ((call_a, call_b), (call_b, call_a)):
        tr = TimeReference("simulated", error=error, clock=air.clock)
        b = Js8NativeBearer(me, peer, mask, speed=speed, timeref=tr,
                            t_lbt=t_lbt, offset=1500.0)
        air.attach(me, b, offset=1500.0)
        bearers.append(b)
    return bearers[0], bearers[1], air
