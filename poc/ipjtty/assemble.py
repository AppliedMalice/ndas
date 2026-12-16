"""JTTY receive-side frame assembly and missing-frame detection.

draft-pesce-ndas-jtty-00, "Frame Contiguity".

JTTY marks where a transmission ends (the end-of-message bit) but not where
one begins, so a receiver that simply strings decoded frames together until it
sees end-of-message will glue the tail of one transmission onto whatever it
heard before.  The draft's rules, which this module implements:

  * Once a frame with end-of-message clear has been decoded, the next frame
    must begin one frame period later, at the same frequency.  A frame more
    than 0.1 s or 10 Hz away is not the next frame; a receiver may use tighter
    tolerances (CONTIGUITY_T_MAX_S, CONTIGUITY_F_MAX_HZ).

  * The transmission is abandoned, every frame decoded so far discarded, if at
    that position the sync vector is detected but the frame fails the CRC-12
    or the T-NATIVE checks; if no frame is detected there at all; or if a
    seventeenth frame would be needed.  A frame that arrives late is not
    appended to the abandoned transmission.

  * A sync vector whose frame fails to decode means the frame one period
    later, if any, is not the first of its transmission: that transmission is
    discarded.

The module is pure bookkeeping over (start, frequency, outcome) events, with
positions in samples, so it is tested without a modem.  ``ipjtty.bearer``
drives it from audio.

Judgement calls, where the draft is silent:

  * The time and frequency tolerances are the caller's, within the caps
    below; ``ipjtty.bearer`` uses half a symbol and 3.125 Hz.

  * A frame that is "not the first of its transmission" is followed, not just
    dropped: if its end-of-message bit is clear, the frame one period after it
    is not a first frame either, and so on until end-of-message or a gap.  The
    same applies to the frame that would have been a seventeenth, and to a
    frame that decodes but is not T-NATIVE (ordinary JTTY traffic, whose
    continuation frames are no more NDAS first frames than it is).

  * After a transmission is abandoned because nothing arrived where its next
    frame was due, a frame that turns up later is treated as a candidate
    first frame.  That is the case the draft says nothing in JTTY framing can
    detect; the NDAS frame check sequence, which every JTTY profile carries,
    catches it.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

from .source import MAX_FRAMES, SourceError, check_native, parse_payload

Payload = List[int]

#: "Frame Contiguity": the widest tolerances a receiver may apply to "one frame
#: period later" and "the same frequency".  They are the ones WSJT-X 3.2.0-rc1
#: applies when assembling consecutive frames (CONTINUATION_TIME_TOLERANCE and
#: the one-period frequency match in lib/jtty/jtty_mdecode.f90).
CONTIGUITY_T_MAX_S = 0.1
CONTIGUITY_F_MAX_HZ = 10.0


class FrameAssembler:
    """Assemble T-NATIVE frames into transmissions, applying the
    missing-frame rules of "Frame Contiguity".

    *period* is one frame period in samples, *t_tol* the tolerance in samples
    on "one frame period later", and *f_tol* the tolerance in hertz on "the
    same frequency".
    """

    def __init__(self, period: int, t_tol: int, f_tol: float,
                 max_frames: int = MAX_FRAMES) -> None:
        if period <= 0 or t_tol < 0 or t_tol * 2 >= period:
            raise ValueError("tolerance must be well under one frame period")
        self.period = period
        self.t_tol = t_tol
        self.f_tol = f_tol
        self.max_frames = max_frames
        self.frames: List[Payload] = []
        self._next: Optional[Tuple[int, float]] = None
        #: Slots, (start, f0), whose frame is known not to be a first frame.
        self.taints: List[Tuple[int, float]] = []
        self.stats: Dict[str, int] = {
            "frames": 0, "completed": 0, "abandoned": 0, "not_first": 0,
            "foreign": 0, "failed": 0, "ignored": 0,
        }

    # ---------------------------------------------------------------- state

    def expecting(self) -> Optional[Tuple[int, float]]:
        """(start, f0) where the transmission in progress must continue, or
        None when no transmission is in progress."""
        return self._next

    def _matches(self, slot: Tuple[int, float], start: int, f0: float) -> bool:
        return (abs(start - slot[0]) <= self.t_tol
                and abs(f0 - slot[1]) <= self.f_tol)

    def _taint(self, start: int, f0: float) -> None:
        self.taints.append((start, f0))

    def _take_taint(self, start: int, f0: float) -> bool:
        for i, slot in enumerate(self.taints):
            if self._matches(slot, start, f0):
                del self.taints[i]
                return True
        return False

    def expire(self, before: int) -> None:
        """Forget taints for slots that ended before *before*: nothing can
        arrive there any more."""
        self.taints = [s for s in self.taints if s[0] + self.t_tol >= before]

    def _abandon(self) -> None:
        self.frames = []
        self._next = None
        self.stats["abandoned"] += 1

    def _check_continuity(self, start: int, f0: float) -> Optional[bool]:
        """Is a frame at (start, f0) the awaited next frame?

        True if it is; False if no frame is awaited, or the awaited slot has
        passed with nothing in it (which abandons the transmission); None for
        a frame elsewhere in the passband before the slot is reached, which
        this single-transmission assembler ignores.
        """
        if self._next is None:
            return False
        if self._matches(self._next, start, f0):
            return True
        if start > self._next[0] + self.t_tol:
            self.absent()            # the slot passed with nothing in it
            return False
        self.stats["ignored"] += 1
        return None

    # --------------------------------------------------------------- events

    def frame(self, start: int, f0: float,
              payload: Sequence[int]) -> Optional[List[Payload]]:
        """A frame at *start* passed the CRC-12.  Returns the payloads of a
        completed transmission, or None."""
        payload = list(payload)
        self.stats["frames"] += 1
        cont = self._check_continuity(start, f0)
        if cont is None:
            return None
        if cont:
            try:
                _, eom = check_native(payload)
            except SourceError:
                # Sync detected, frame failed the T-NATIVE checks: abandon,
                # and the frame one period on is not a first frame.
                self._abandon()
                self._taint(start + self.period, f0)
                return None
            self.frames.append(payload)
            return self._advance(start, f0, eom)

        # Not a continuation: a candidate first frame.
        if self._take_taint(start, f0):
            self.stats["not_first"] += 1
            self._follow_discarded(start, f0, payload)
            return None
        try:
            _, eom = check_native(payload)
        except SourceError:
            self.stats["foreign"] += 1
            self._follow_discarded(start, f0, payload)
            return None
        self.frames = [payload]
        return self._advance(start, f0, eom)

    def failed(self, start: int, f0: float) -> None:
        """A sync vector was detected at *start* but its frame failed the
        CRC-12 (or did not decode at all)."""
        self.stats["failed"] += 1
        cont = self._check_continuity(start, f0)
        if cont is None:
            return
        if cont:
            self._abandon()
        else:
            self._take_taint(start, f0)
        self._taint(start + self.period, f0)

    def absent(self) -> None:
        """No frame was detected where the transmission in progress was due to
        continue: the interval to its next frame exceeds one frame period."""
        if self._next is not None:
            self._abandon()

    # -------------------------------------------------------------- helpers

    def _advance(self, start: int, f0: float,
                 eom: bool) -> Optional[List[Payload]]:
        if eom:
            done = self.frames
            self.frames = []
            self._next = None
            self.stats["completed"] += 1
            return done
        if len(self.frames) >= self.max_frames:
            # A seventeenth frame would be needed.
            self._abandon()
            self._taint(start + self.period, f0)
            return None
        self._next = (start + self.period, f0)
        return None

    def _follow_discarded(self, start: int, f0: float,
                          payload: Sequence[int]) -> None:
        """A decoded frame that is not an NDAS first frame: if its
        transmission continues, its next frame is not one either."""
        try:
            _, _, eom = parse_payload(payload)
        except SourceError:
            eom = False              # not a valid atom; assume the worst
        if not eom:
            self._taint(start + self.period, f0)
