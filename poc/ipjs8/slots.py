"""Slot discipline, listen before transmit, and the time reference.

draft-pesce-ndas-js8-00, "Slot Discipline" and "The Time Reference Problem".

Slot allocation (J-NATIVE only): order the two call signs as octet strings of
their uppercase US-ASCII representation; the lower transmits in even slots
and the higher in odd slots, where a slot is even if the number of whole slot
periods elapsed since 00:00:00 UTC of the current day is even.

Listen before transmit is split in two.  Channel acquisition -- before the
first transmission on a link, and after the link has been idle in both
directions for longer than T_lbt plus one slot period -- observes the channel
for at least T_lbt, extended to the station's next own slot boundary, and
defers on any signal.  On an active link a station transmits in each of its
own slots unless, during the preceding slot or guard time, it detected within
the link's passband a signal it could not attribute to its peer.

Every time here is UTC in seconds since the epoch, as returned by
:meth:`TimeReference.now`.
"""

from __future__ import annotations

import logging
import time
from typing import Callable, List, Optional, Tuple

from .burst import DEFAULT_SPEED, SPEEDS

log = logging.getLogger("ndas.js8")

DAY = 86400.0

#: The kinds of signal :class:`ChannelMonitor` records.
PEER = "peer"            # attributable to the link's peer
OTHER = "other"          # an ordinary JS8 frame from another station, or an
                         # NDAS frame of another link
ENERGY = "energy"        # energy that could not be decoded


class Js8TimeError(RuntimeError):
    """Refusing to transmit because the time source is not good enough."""


# ------------------------------------------------------------- allocation

def slot_index(utc: float, speed: str = DEFAULT_SPEED) -> int:
    """Whole slot periods elapsed since 00:00:00 UTC of the current day."""
    return int((utc % DAY) // SPEEDS[speed].slot)


def slot_start(utc: float, speed: str = DEFAULT_SPEED) -> float:
    """UTC of the boundary that begins the slot containing *utc*."""
    period = SPEEDS[speed].slot
    day = utc - (utc % DAY)
    return day + slot_index(utc, speed) * period


def parity(mycall: str, peercall: str) -> int:
    """0 if this station transmits in even slots, 1 if in odd slots."""
    a = mycall.strip().upper().encode("ascii")
    b = peercall.strip().upper().encode("ascii")
    if a == b:
        raise ValueError("a link needs two different call signs")
    return 0 if a < b else 1


def is_own_slot(utc: float, mycall: str, peercall: str,
                speed: str = DEFAULT_SPEED) -> bool:
    return slot_index(utc, speed) % 2 == parity(mycall, peercall)


def next_own_slot(utc: float, mycall: str, peercall: str,
                  speed: str = DEFAULT_SPEED) -> float:
    """UTC of the first own slot boundary at or after *utc*."""
    period = SPEEDS[speed].slot
    t = slot_start(utc, speed)
    if t < utc - 1e-9:
        t += period
    # Every slot period divides the day an even number of times, so parity
    # alternates across midnight and at most two steps are needed.
    for _ in range(3):
        if is_own_slot(t + 1e-6, mycall, peercall, speed):
            return t
        t += period
    raise AssertionError("slot parity did not alternate")


def tx_start(boundary: float, speed: str = DEFAULT_SPEED) -> float:
    """When transmission begins in the slot starting at *boundary*."""
    return boundary + SPEEDS[speed].tx_delay


# --------------------------------------------------------- time reference

class TimeReference:
    """The station's estimate of UTC, its source, and its error.

    "The Time Reference Problem" requires an implementation to display or log
    its UTC offset estimate and source, and to refuse to transmit if the
    estimated error exceeds the time-error bound for the speed (one second at
    Slow, Normal and Fast, half a second at JS8 40 and JS8 60).  "Time as an
    Attack Surface" requires every accepted adjustment to be logged, and
    recommends refusing one larger than the bound without operator
    confirmation.

    *error* None means the source gives no error estimate.  That is not an
    estimate exceeding the bound, so transmission is permitted, but it is
    logged on every check so the operator knows the station is trusting an
    unmeasured clock.
    """

    def __init__(self, source: str = "system clock", error: Optional[float] = None,
                 offset: float = 0.0,
                 clock: Callable[[], float] = time.time) -> None:
        self.source = source
        self.error = error
        self.offset = offset
        self._clock = clock
        self.adjustments: List[Tuple[float, str]] = []
        log.info("time reference: %s", self.describe())

    def now(self) -> float:
        return self._clock() + self.offset

    def describe(self) -> str:
        err = ("error not estimated" if self.error is None
               else f"estimated error {self.error:.3f} s")
        return f"UTC offset {self.offset:+.3f} s from {self.source}, {err}"

    def set_error(self, error: Optional[float], source: Optional[str] = None) -> None:
        if source is not None:
            self.source = source
        self.error = error
        log.info("time reference: %s", self.describe())

    def adjust(self, delta: float, source: str, bound: float = 1.0,
               confirmed: bool = False) -> None:
        """Apply a correction of *delta* seconds from *source*."""
        if abs(delta) > bound and not confirmed:
            log.warning("refusing a %+.3f s clock adjustment from %s: larger "
                        "than the %.1f s time-error bound and not confirmed "
                        "by the operator", delta, source, bound)
            raise Js8TimeError(f"adjustment of {delta:+.3f} s from {source} "
                               f"exceeds {bound} s; operator confirmation "
                               f"required")
        self.offset += delta
        self.source = source
        self.adjustments.append((delta, source))
        log.warning("accepted a %+.3f s clock adjustment from %s; %s",
                    delta, source, self.describe())

    def check(self, speed: str = DEFAULT_SPEED) -> None:
        """Raise Js8TimeError if the station must not transmit at *speed*."""
        bound = SPEEDS[speed].time_bound
        if self.error is None:
            log.info("transmitting on an unmeasured clock: %s", self.describe())
            return
        if self.error > bound:
            msg = (f"refusing to transmit: {self.describe()}, exceeding the "
                   f"{bound} s time-error bound at {speed}. A timing failure "
                   f"looks like a propagation failure -- fix the time source, "
                   f"or fall back to the Morse or JTTY mapping")
            log.error(msg)
            raise Js8TimeError(msg)


# -------------------------------------------------------- channel monitor

class ChannelMonitor:
    """The JS8 listen-before-transmit rules for one link.

    The receive side calls :meth:`observe` for every signal it detects in the
    link's passband, and :meth:`note_tx` when the station transmits.
    :meth:`busy` then answers whether the station may transmit in a slot
    starting now.  For J-NATIVE the "own slot boundary" extension of channel
    acquisition is supplied by the caller, which only transmits on its own
    boundaries anyway.
    """

    def __init__(self, t_lbt: float, speed: str = DEFAULT_SPEED,
                 now: Callable[[], float] = time.time) -> None:
        self.t_lbt = t_lbt
        self.speed = speed
        self._now = now
        self.listening_since = now()
        self.signals: List[Tuple[float, str]] = []
        self.last_link_activity: Optional[float] = None

    @property
    def period(self) -> float:
        return SPEEDS[self.speed].slot

    def observe(self, kind: str, at: Optional[float] = None) -> None:
        at = self._now() if at is None else at
        self.signals.append((at, kind))
        if kind == PEER:
            self.last_link_activity = max(at, self.last_link_activity or at)
        # Nothing older than the acquisition window is ever consulted.
        horizon = at - (4 * self.t_lbt + 4 * self.period)
        self.signals = [s for s in self.signals if s[0] >= horizon]

    def note_tx(self, end: float) -> None:
        self.last_link_activity = max(end, self.last_link_activity or end)

    def acquiring(self, now: Optional[float] = None) -> bool:
        """True if the next transmission needs full channel acquisition."""
        now = self._now() if now is None else now
        if self.last_link_activity is None:
            return True
        return now - self.last_link_activity > self.t_lbt + self.period

    def busy(self, now: Optional[float] = None,
             since: Optional[float] = None) -> Optional[str]:
        """The reason the station must defer, or None if it may transmit.

        *since* is when the station began wanting to transmit; in channel
        acquisition the observation runs from then (or T_lbt ago, if longer)
        to *now*, which the caller makes its own slot boundary.
        """
        now = self._now() if now is None else now
        if self.acquiring(now):
            if now - self.listening_since < self.t_lbt:
                return (f"channel acquisition: observed for "
                        f"{now - self.listening_since:.1f} s of T_lbt "
                        f"{self.t_lbt:.1f} s")
            start = now - self.t_lbt
            if since is not None:
                start = min(start, since)
            for at, kind in self.signals:
                if kind != PEER and start <= at <= now:
                    return f"channel acquisition: {kind} signal detected"
            return None
        window = slot_start(now, self.speed) - self.period
        for at, kind in self.signals:
            if kind != PEER and window <= at <= now:
                return f"active link: {kind} signal in the preceding slot"
        return None
