"""Fragmentation and reassembly.  draft-pesce-ndas-morse-00 Section 5.6.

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
            f"the limit is {MAX_FRAGMENTS} (Section 4.4)")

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
    """Per-link reassembly, with the timer of Section 5.12.

    *t_reasm* is the lifetime of a partial reassembly in seconds; the
    specification's default is max(900, 12 * T_pdu).
    """

    def __init__(self, t_reasm: float = 900.0, mtu: int = 128,
                 clock=time.monotonic) -> None:
        self.t_reasm = t_reasm
        self.mtu = mtu
        self._clock = clock
        self._state: Dict[int, Reassembly] = {}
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
            # Section 4.4: a SOLE datagram also terminates any reassembly.
            if self._state.pop(lid, None) is not None:
                self.stats["restarted"] += 1
            self.stats["delivered"] += 1
            return p.payload

        if cont is Cont.FIRST:
            if self._state.pop(lid, None) is not None:
                self.stats["restarted"] += 1
            st = Reassembly(rule_id=p.rule_id, is_short=p.is_short)
            self._state[lid] = st
        else:
            st = self._state.get(lid)
            if st is None:
                # Section 9.5: never allocate on a MORE or LAST with no FIRST.
                self.stats["orphans"] += 1
                return None
            # Section 4.4: every fragment must agree on header form and rule.
            if st.is_short != p.is_short or st.rule_id != p.rule_id:
                self.stats["mismatched"] += 1
                del self._state[lid]
                return None

        if p.seq >= MAX_FRAGMENTS:
            del self._state[lid]
            return None

        st.pieces[p.seq] = p.payload
        st.touched = self._clock()
        if cont is Cont.LAST:
            st.last_index = p.seq

        # Section 9.5: enforce the negotiated MTU rather than trusting
        # the sender's fragment indices.
        if sum(len(v) for v in st.pieces.values()) > self.mtu:
            self.stats["oversize"] += 1
            del self._state[lid]
            return None

        if st.complete():
            data = st.assemble()
            del self._state[lid]
            self.stats["delivered"] += 1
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

    def pending(self, lid: int) -> Optional[Reassembly]:
        return self._state.get(lid)

    def reset(self, lid: Optional[int] = None) -> None:
        if lid is None:
            self._state.clear()
        else:
            self._state.pop(lid, None)
