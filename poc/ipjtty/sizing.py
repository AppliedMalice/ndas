"""Adaptive data PDU sizing for JTTY.

draft-pesce-ndas-jtty-00, "Frame Contiguity".

A JTTY transmission is lost if any one of its frames is, so on a lossy path a
shorter PDU, with NDAS fragmentation carrying the rest, moves more data.  The
draft's algorithm, used where the ARQ profile supplies the feedback:

  * Keep the outcomes of the last W = 32 data PDUs sent: delivered if the
    first ACK covering the PDU acknowledged it, lost otherwise.

  * Once at least 8 outcomes are held, estimate the per-frame success
    probability as p = (D / N) ** (1 / n), where N outcomes include D
    deliveries and n is their mean frame count.

  * Choose the frame count F, from the smallest that still lets eight
    fragments carry the MTU up to the configured maximum, that maximizes

        g(F) = (A(F) - H) * p**F / F

    the expected datagram octets per frame time, where A(F) = floor((30F -
    2) / 8) is the largest PDU F frames carry and H the octets of header,
    FCS and authenticator.  Ties go to the larger F.  The PDU size is then
    min(A(F), configured maximum); if nothing was delivered, the floor.

The sizer starts at the configured maximum and is re-evaluated after each
outcome.  It is pure arithmetic, tested without a modem.
"""

from __future__ import annotations

from collections import deque
from typing import Deque, Tuple

from .source import MAX_PDU_OCTETS, avail_octets, frames_for_octets

#: Outcomes remembered.
WINDOW = 32
#: Outcomes needed before the size moves off the configured maximum.
MIN_OBSERVATIONS = 8


class PduSizer:
    def __init__(self, max_pdu: int = MAX_PDU_OCTETS, min_pdu: int = 12,
                 overhead: int = 3, window: int = WINDOW,
                 min_observations: int = MIN_OBSERVATIONS) -> None:
        if not overhead < min_pdu <= max_pdu <= MAX_PDU_OCTETS:
            raise ValueError("need overhead < min_pdu <= max_pdu <= 59")
        self.max_pdu = max_pdu
        self.min_pdu = min_pdu
        self.overhead = overhead
        self.f_min = frames_for_octets(min_pdu)
        self.f_max = frames_for_octets(max_pdu)
        self.min_observations = min_observations
        self.outcomes: Deque[Tuple[int, bool]] = deque(maxlen=window)
        self.pdu_octets = max_pdu

    def p_hat(self) -> float:
        """Estimated per-frame success probability; 1.0 with no data."""
        if not self.outcomes:
            return 1.0
        n = len(self.outcomes)
        delivered = sum(1 for _, ok in self.outcomes if ok)
        mean_frames = sum(f for f, _ in self.outcomes) / n
        return (delivered / n) ** (1.0 / mean_frames)

    def goodput(self, frames: int, p: float) -> float:
        """g(F): expected datagram octets per frame time."""
        size = min(avail_octets(frames), self.max_pdu)
        return (size - self.overhead) * p ** frames / frames

    def choose(self) -> int:
        """The PDU size in octets the current estimate calls for."""
        if len(self.outcomes) < self.min_observations:
            return self.pdu_octets
        p = self.p_hat()
        if p <= 0.0:                       # nothing delivered: the floor
            return self.min_pdu
        best = max(range(self.f_min, self.f_max + 1),
                   key=lambda f: (self.goodput(f, p), f))
        return max(self.min_pdu, min(avail_octets(best), self.max_pdu))

    def record(self, frames: int, delivered: bool) -> int:
        """Record one data PDU's outcome; returns the PDU size now in force."""
        self.outcomes.append((frames, bool(delivered)))
        self.pdu_octets = self.choose()
        return self.pdu_octets
