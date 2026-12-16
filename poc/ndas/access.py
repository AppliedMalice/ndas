"""Channel access, duty cycle, and station identification.

draft-pesce-ndas-morse-00, "Channel Access" and "Station Identification".

These are the rules that make an NDAS station a tolerable occupant of a shared
sub-band and a lawful one.  They are implemented as hard gates rather than
advice: the specification says an implementation MUST enforce the duty cycle
even when the upper layer offers more traffic, and MUST identify even when the
duty-cycle budget is exhausted.
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

log = logging.getLogger("ndas.access")

#: "Channel Access" defaults.
T_LBT_DEFAULT = 5.0            # listen-before-transmit, seconds
T_LBT_SUPERVISED = 2.0         # when both stations are human-supervised
MAX_DEFERRALS = 8
DUTY_WINDOW = 600.0            # seconds
DUTY_DEFAULT_PERCENT = 50.0
#: "Timers": T_id, below the 600 s regulatory limit, to leave deferral margin.
T_ID_DEFAULT = 540.0


class ChannelBusy(RuntimeError):
    """The channel was unavailable after MAX_DEFERRALS attempts."""


class DutyExhausted(RuntimeError):
    """The duty-cycle budget for the current window is spent."""


@dataclass
class Transmission:
    start: float
    duration: float


class DutyCycle:
    """A sliding-window transmit-time budget.

    "Channel Access": transmit for no more than D percent of any 600-second
    window.
    """

    def __init__(self, percent: float = DUTY_DEFAULT_PERCENT,
                 window: float = DUTY_WINDOW,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if not 0.0 < percent <= 100.0:
            raise ValueError("duty cycle percent must be in (0, 100]")
        self.percent = percent
        self.window = window
        self._clock = clock
        self._log: List[Transmission] = []

    def _prune(self) -> float:
        now = self._clock()
        cutoff = now - self.window
        self._log = [t for t in self._log if t.start + t.duration > cutoff]
        used = 0.0
        for t in self._log:
            begin = max(t.start, cutoff)
            used += max(0.0, t.start + t.duration - begin)
        return used

    @property
    def budget(self) -> float:
        """Seconds of transmission still permitted in this window."""
        return max(0.0, self.window * self.percent / 100.0 - self._prune())

    def permits(self, seconds: float) -> bool:
        return seconds <= self.budget

    def charge(self, seconds: float) -> None:
        """Record a transmission.  Called after transmitting, not before."""
        self._log.append(Transmission(self._clock(), seconds))

    def used_percent(self) -> float:
        return 100.0 * self._prune() / self.window


class ChannelAccess:
    """Listen before transmit, randomized deferral, duty cycle, turnaround.

    *is_busy* is a callable returning True when energy above the configured
    threshold is present in the intended channel.  The caller supplies it
    because only the mapping knows how to measure its own passband.
    """

    def __init__(self, is_busy: Callable[[], bool],
                 t_lbt: float = T_LBT_DEFAULT,
                 duty: Optional[DutyCycle] = None,
                 t_turn: float = 0.1,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic,
                 rng: Optional[random.Random] = None) -> None:
        self.is_busy = is_busy
        self.t_lbt = t_lbt
        self.duty = duty if duty is not None else DutyCycle(clock=clock)
        self.t_turn = t_turn
        self._sleep = sleep
        self._clock = clock
        self._rng = rng or random.Random()
        self._last_tx_end: Optional[float] = None
        self.stats = {"deferrals": 0, "busy_failures": 0,
                      "duty_blocks": 0, "transmissions": 0}

    def acquire(self, seconds: float, is_identification: bool = False) -> None:
        """Block until it is permissible to transmit for *seconds*.

        Raises DutyExhausted or ChannelBusy rather than transmitting anyway.
        Identification bypasses the duty-cycle check, as "Station
        Identification" requires, but not the listen-before-transmit check:
        transmitting on top of someone else is not made acceptable by being
        an identification.
        """
        if not is_identification and not self.duty.permits(seconds):
            self.stats["duty_blocks"] += 1
            raise DutyExhausted(
                f"{seconds:.1f} s requested, {self.duty.budget:.1f} s of "
                f"budget left in the {self.duty.window:.0f} s window "
                f"({self.duty.used_percent():.0f}% used)")

        # Turnaround discipline: stay in receive so the peer can reply.
        if self._last_tx_end is not None:
            quiet_until = self._last_tx_end + self.t_turn + 2.0
            gap = quiet_until - self._clock()
            if gap > 0:
                self._sleep(gap)

        for attempt in range(MAX_DEFERRALS):
            if not self._listen():
                return
            self.stats["deferrals"] += 1
            wait = self._rng.uniform(self.t_lbt, 4.0 * self.t_lbt)
            log.info("channel busy, deferring %.1f s (attempt %d/%d)",
                     wait, attempt + 1, MAX_DEFERRALS)
            self._sleep(wait)

        self.stats["busy_failures"] += 1
        raise ChannelBusy(
            f"channel busy after {MAX_DEFERRALS} deferrals; the appropriate "
            f"response is operational -- change frequency, change band, or stop")

    def _listen(self) -> bool:
        """Observe for t_lbt and report whether the channel was busy.

        The poll count is bounded as well as the deadline.  An unattended
        station must not be able to spin here if its clock stalls, because the
        station would then never transmit and never report why; the bound turns
        a stalled clock into a completed observation.
        """
        step = min(0.25, max(0.01, self.t_lbt / 20))
        max_polls = max(1, int(self.t_lbt / step) + 2)
        deadline = self._clock() + self.t_lbt
        for _ in range(max_polls):
            if self.is_busy():
                return True
            if self._clock() >= deadline:
                break
            self._sleep(step)
        return False

    def charge(self, seconds: float) -> None:
        self.duty.charge(seconds)
        self._last_tx_end = self._clock()
        self.stats["transmissions"] += 1


class Identifier:
    """The scheduler for "Station Identification".

    Tracks whether identification is due, which is a function of having
    transmitted at all in the interval, not of elapsed time alone: a station
    that has been silent need not identify.
    """

    def __init__(self, callsign: str, t_id: float = T_ID_DEFAULT,
                 clock: Callable[[], float] = time.monotonic) -> None:
        cs = callsign.strip().upper()
        if not cs:
            raise ValueError("Authorization: a call sign MUST be configured "
                             "before the station will transmit")
        if cs in ("N0CALL", "NOCALL", "XXXXX", "MYCALL", "EXAMPLE"):
            raise ValueError(
                f"Authorization: {cs} is an example call sign and MUST NOT be "
                f"transmitted; configure the operator's own call sign")
        self.callsign = cs
        self.t_id = t_id
        self._clock = clock
        self._last_id: Optional[float] = None
        self._tx_since_id = False

    def note_transmission(self) -> None:
        self._tx_since_id = True

    def note_identification(self) -> None:
        self._last_id = self._clock()
        self._tx_since_id = False

    def due(self) -> bool:
        if not self._tx_since_id:
            return False
        if self._last_id is None:
            return True
        return self._clock() - self._last_id >= self.t_id

    def seconds_remaining(self) -> Optional[float]:
        if not self._tx_since_id:
            return None
        if self._last_id is None:
            return 0.0
        return max(0.0, self.t_id - (self._clock() - self._last_id))

    def end_of_communication(self) -> bool:
        """"Station Identification" also requires identification at the end of a
        communication, regardless of the timer."""
        return self._tx_since_id
