"""Fragmentation and reassembly.

draft-pesce-ndas-morse-00, "Fragmentation and Reassembly" and "Timers".

At most eight fragments per datagram, so SEQ is the absolute fragment index
rather than a wrapping counter.  At most one datagram in flight per link per
direction, so no datagram identifier is carried: a FIRST terminates any
reassembly already in progress.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .pdu import COMPRESSED_FOR_CONT, Cont, Pdu, PduError, Type

MAX_FRAGMENTS = 8

#: "Timers": the floor of T_reasm, and the multiple of T_pdu above it.
T_REASM_FLOOR = 900.0
T_REASM_PDUS = 24


def t_reasm_for(t_pdu: float) -> float:
    """Default T_reasm = max(900 s, 24 * T_pdu), T_pdu being the airtime of
    the largest fragment.  Eight fragments at the default 50 percent duty
    cycle occupy at least 16 * T_pdu; 24 leaves half as much again."""
    return max(T_REASM_FLOOR, T_REASM_PDUS * t_pdu)


def fragment(data: bytes, max_payload: int, lid: int,
             rule_id: Optional[int] = None) -> List[Pdu]:
    """Split *data* into at most MAX_FRAGMENTS PDUs of at most *max_payload*
    payload octets each.

    *rule_id* selects the compressed long-header types; None uses the
    one-octet short header.  Raises PduError if the datagram cannot be carried
    in eight fragments, which the caller must surface as a datagram too large
    for the link rather than silently truncating.
    """
    if max_payload < 1:
        raise PduError("max_payload must be positive")
    if not data:
        raise PduError("refusing to fragment an empty datagram")

    pieces = [data[i:i + max_payload] for i in range(0, len(data), max_payload)]
    if len(pieces) > MAX_FRAGMENTS:
        raise PduError(
            f"{len(data)} octets needs {len(pieces)} fragments, "
            f"the limit is {MAX_FRAGMENTS}")

    def make(cont: Cont, seq: int, chunk: bytes) -> Pdu:
        if rule_id is None:
            return Pdu(lid=lid, cont=cont, seq=seq, payload=chunk)
        return Pdu(lid=lid, type=COMPRESSED_FOR_CONT[cont], seq=seq,
                   param=rule_id, payload=chunk)

    if len(pieces) == 1:
        return [make(Cont.SOLE, 0, pieces[0])]

    out = [make(Cont.FIRST, 0, pieces[0])]
    for i, chunk in enumerate(pieces[1:-1], start=1):
        out.append(make(Cont.MORE, i, chunk))
    out.append(make(Cont.LAST, len(pieces) - 1, pieces[-1]))
    return out


@dataclass
class Reassembly:
    """One in-progress datagram on one link."""
    rule_id: Optional[int]
    is_short: bool
    pieces: Dict[int, bytes] = field(default_factory=dict)
    last_index: Optional[int] = None
    started: float = field(default_factory=time.monotonic)
    touched: float = field(default_factory=time.monotonic)
    #: ARQ: whether the current gap (T_frag) has already been reported.
    gap_reported: bool = False

    def bitmap(self) -> int:
        """Selective-acknowledgement bitmap, bit 0 (0x80) = fragment 0."""
        return sum(0x80 >> i for i in self.pieces)

    def missing(self) -> List[int]:
        if self.last_index is None:
            return []
        return [i for i in range(self.last_index + 1) if i not in self.pieces]

    def complete(self) -> bool:
        return self.last_index is not None and not self.missing() \
            and 0 in self.pieces

    def assemble(self) -> bytes:
        if not self.complete():
            raise PduError("refusing to assemble an incomplete datagram")
        return b"".join(self.pieces[i] for i in range(self.last_index + 1))


class Reassembler:
    """Per-link reassembly, with the T_reasm timer of "Timers".

    *t_reasm* is the lifetime of a partial reassembly in seconds.  The
    specification's default is :func:`t_reasm_for` of the largest fragment's
    airtime, which only the bearer knows; the engine computes it.  900 s, the
    floor, is used when nothing better is known.
    """

    def __init__(self, t_reasm: float = T_REASM_FLOOR, mtu: int = 128,
                 clock=time.monotonic) -> None:
        self.t_reasm = t_reasm
        self.mtu = mtu
        self._clock = clock
        self._state: Dict[int, Reassembly] = {}
        #: Per link, the ACK bitmap of the datagram most recently completed.
        self._completed: Dict[int, int] = {}
        self.stats = {"delivered": 0, "timed_out": 0, "orphans": 0,
                      "restarted": 0, "oversize": 0, "mismatched": 0}

    # ------------------------------------------------------------------ feed

    def feed(self, p: Pdu) -> Optional[bytes]:
        """Offer a received data PDU.  Returns a complete datagram or None.

        A PDU that is not a data PDU raises PduError; the caller routes
        control PDUs elsewhere.
        """
        if not p.is_data:
            raise PduError(f"{p!r} is not a data PDU")
        self.expire()
        cont = p.effective_cont
        lid = p.lid

        if cont is Cont.SOLE:
            # A SOLE datagram also terminates any reassembly in progress.
            if self._state.pop(lid, None) is not None:
                self.stats["restarted"] += 1
            self.stats["delivered"] += 1
            self._completed[lid] = 0x80
            return p.payload

        if cont is Cont.FIRST:
            if self._state.pop(lid, None) is not None:
                self.stats["restarted"] += 1
            now = self._clock()
            st = Reassembly(rule_id=p.rule_id, is_short=p.is_short,
                            started=now, touched=now)
            self._state[lid] = st
        else:
            st = self._state.get(lid)
            if st is None:
                # "Resource Exhaustion": never allocate on a MORE or LAST
                # with no FIRST.
                self.stats["orphans"] += 1
                return None
            # Every fragment must agree on header form and rule.
            if st.is_short != p.is_short or st.rule_id != p.rule_id:
                self.stats["mismatched"] += 1
                del self._state[lid]
                return None

        if p.seq >= MAX_FRAGMENTS:
            del self._state[lid]
            return None

        st.pieces[p.seq] = p.payload
        st.touched = self._clock()
        st.gap_reported = False
        if cont is Cont.LAST:
            st.last_index = p.seq

        # "Resource Exhaustion": enforce the advertised MTU rather than trusting
        # the sender's fragment indices.
        if sum(len(v) for v in st.pieces.values()) > self.mtu:
            self.stats["oversize"] += 1
            del self._state[lid]
            return None

        if st.complete():
            data = st.assemble()
            del self._state[lid]
            self.stats["delivered"] += 1
            self._completed[lid] = st.bitmap()
            return data
        return None

    # --------------------------------------------------------------- timers

    def expire(self) -> List[int]:
        """Discard reassemblies past T_reasm.  Returns the LIDs discarded."""
        now = self._clock()
        dead = [lid for lid, st in self._state.items()
                if now - st.started > self.t_reasm]
        for lid in dead:
            del self._state[lid]
            self.stats["timed_out"] += 1
        return dead

    def bitmap(self, lid: int) -> int:
        st = self._state.get(lid)
        return st.bitmap() if st else 0

    def completed_bitmap(self, lid: int) -> int:
        """The ACK bitmap of the datagram most recently completed on *lid*:
        bits 0 to n set for a datagram of n + 1 fragments, 0x80 for a SOLE."""
        return self._completed.get(lid, 0)

    def in_progress(self) -> List[tuple]:
        """(LID, reassembly) for every reassembly in progress."""
        return list(self._state.items())

    def pending(self, lid: int) -> Optional[Reassembly]:
        return self._state.get(lid)

    def reset(self, lid: Optional[int] = None) -> None:
        if lid is None:
            self._state.clear()
        else:
            self._state.pop(lid, None)
