"""The NDAS engine: the state machine that ties everything together.

draft-pesce-ndas-morse-00, "The Narrowband Datagram Adaptation Sublayer".

    host datagram
      -> compress ("Static Context Header Compression")
      -> fragment ("Fragmentation and Reassembly")
      -> PDU framing and FCS ("PDU Format", "Integrity")
      -> optional authenticator ("Authentication")
      -> optional ARQ ("Optional ARQ Profile")
      -> channel access, duty cycle, identification ("Channel Access",
         "Station Identification")
      -> bearer

and the reverse.  The engine is deliberately synchronous and single-threaded:
on a link where one PDU takes tens of seconds, concurrency buys nothing and
costs the ability to reason about what the station is doing.
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Set

from . import pdu as P
from .access import ChannelAccess, ChannelBusy, DutyCycle, DutyExhausted, Identifier
from .auth import TAG_OCTETS, AuthError, Authenticator
from .bearer import Bearer, Received
from .compress import Compressor, Context
from .frag import MAX_FRAGMENTS, Reassembler, fragment, t_reasm_for
from .pdu import MIN_MTU, Abort, Cont, FcsMode, Pdu, PduError, Type

log = logging.getLogger("ndas.engine")

#: "MTU": the default MUST be 128 octets, and no station may advertise less
#: than MIN_MTU (68).
DEFAULT_MTU = 128
#: "MTU": implementations SHOULD refuse an MTU above this without an explicit
#: operator override, because one such datagram monopolizes a Morse link for
#: longer than the identification interval.
MTU_OVERRIDE_ABOVE = 576
#: The usable Link Identifiers.  LID 0 is reserved for unassociated traffic.
LIDS = (1, 2, 3)
#: Types that may be sent with LID 0 ("Link Establishment and Link
#: Identifiers"): BEACON, HELLO, ID and MAP, plus a HELLO-ACK or ABORT
#: answering a HELLO.
LID0_TYPES = frozenset({Type.BEACON, Type.HELLO, Type.ID, Type.MAP,
                        Type.HELLO_ACK, Type.ABORT})

#: "Timers" defaults for the ARQ profile.
T_ACK_FLOOR = 30.0
N_RETRY = 3
T_FRAG_FLOOR = 120.0
#: Datagrams held behind the one in flight on a link while ARQ is enabled.
ARQ_QUEUE = 8


def t_ack_for(t_pdu: float, t_turn: float) -> float:
    """T_ack = max(30 s, 2 * T_pdu + 2 * T_turn)."""
    return max(T_ACK_FLOOR, 2 * t_pdu + 2 * t_turn)


def t_frag_for(t_pdu: float) -> float:
    """T_frag = max(120 s, 4 * T_pdu)."""
    return max(T_FRAG_FLOOR, 4 * t_pdu)


@dataclass
class Outgoing:
    """The datagram in flight on one link under ARQ ("Optional ARQ
    Profile"): its PDUs by fragment index, which of them the peer has
    acknowledged, how many retransmission rounds have been made, and when the
    current wait expires."""
    pdus: List[Pdu]
    acked: Set[int] = field(default_factory=set)
    rounds: int = 0
    deadline: float = 0.0
    t_ack: float = T_ACK_FLOOR
    # Fragments sent since the last ACK, whose outcome the bearer has not
    # yet been told (adaptive PDU sizing, e.g. JTTY's "Frame Contiguity").
    unreported: Set[int] = field(default_factory=set)

    def missing(self) -> List[int]:
        return [i for i in range(len(self.pdus)) if i not in self.acked]


class MtuError(ValueError):
    """An MTU outside the bounds of the "MTU" section."""


def check_mtu(mtu: int, max_fragment_payload: int,
              override: bool = False) -> None:
    """Enforce the "MTU" section: at least 68, at most eight fragments of the
    mapping's largest fragment payload, and above 576 only on override."""
    if mtu < MIN_MTU:
        raise MtuError(f"MTU {mtu} is below the {MIN_MTU} octets RFC 791 "
                       f"requires every link to carry")
    upper = MAX_FRAGMENTS * max_fragment_payload
    if mtu > upper:
        raise MtuError(f"MTU {mtu} exceeds {MAX_FRAGMENTS} fragments of "
                       f"{max_fragment_payload} octets, {upper}")
    if mtu > MTU_OVERRIDE_ABOVE and not override:
        raise MtuError(f"MTU {mtu} is above {MTU_OVERRIDE_ABOVE}; one such "
                       f"datagram occupies a Morse link for longer than the "
                       f"identification interval.  Override explicitly if "
                       f"you mean it")


@dataclass
class Link:
    """Per-peer state.  "Link Establishment and Link Identifiers".

    "Timers" requires this to survive bearer outages of arbitrary length
    and process restarts: an HF path is unavailable for twelve hours and then
    available for four, and a station that tears down state on inactivity
    spends its propagation window re-establishing links instead of moving data.
    """
    lid: int
    peer_call: str
    mtu: int = DEFAULT_MTU
    profile: int = 0
    established: bool = False
    arq: bool = False
    created: float = field(default_factory=time.time)
    last_rx: Optional[float] = None
    last_tx: Optional[float] = None


class Policy:
    """The allow-list traffic policy of "Permitted Traffic and the Gateway
    Problem".

    A deny-list is insufficient, because the set of traffic a modern host
    generates unbidden is not enumerable.  Rules are (protocol, port) pairs;
    a port of None matches any.
    """

    def __init__(self, allow: Optional[List[tuple]] = None,
                 enabled: bool = True) -> None:
        self.allow = list(allow or [])
        self.enabled = enabled
        self.stats = {"permitted": 0, "refused": 0}

    def permits(self, pkt: bytes) -> bool:
        if not self.enabled:
            self.stats["permitted"] += 1
            return True
        info = self._classify(pkt)
        if info is None:
            self.stats["refused"] += 1
            return False
        proto, dport = info
        for want_proto, want_port in self.allow:
            if proto == want_proto and want_port in (None, dport):
                self.stats["permitted"] += 1
                return True
        self.stats["refused"] += 1
        return False

    @staticmethod
    def _classify(pkt: bytes) -> Optional[tuple]:
        if len(pkt) < 20 or pkt[0] >> 4 != 4:
            return None                      # IPv4 only
        proto, off = pkt[9], (pkt[0] & 0x0F) * 4
        if proto in (6, 17) and len(pkt) >= off + 4:
            return proto, int.from_bytes(pkt[off + 2:off + 4], "big")
        return proto, None

    def describe(self) -> str:
        if not self.enabled:
            return "DISABLED -- every datagram is forwarded (the drafts " \
                   "require an allow-list on a gateway)"
        return ", ".join(f"proto {p}" + (f" port {q}" if q else " any port")
                         for p, q in self.allow) or "nothing permitted"


class Engine:
    """One NDAS station over one bearer.

    *context* is the compression context for transmitted packets and
    *rx_context* that for received ones, by default the mirror image.
    *mtu* is the largest datagram this station will reassemble, and is
    checked against the "MTU" bounds; *allow_large_mtu* is the operator
    override above 576 octets.  *t_reasm* overrides the default
    max(900 s, 24 * T_pdu of the largest fragment).

    *arq* enables the ARQ profile on every link (it can also be enabled per
    link).  *t_turn* is this station's transmit-to-receive turnaround, used
    in T_ack; *t_ack* and *t_frag* override the computed defaults; *rng*
    draws the T_retry randomization.  The ARQ timers run on *clock* and are
    driven by :meth:`tick`.
    """

    def __init__(self, callsign: str, bearer: Bearer,
                 context: Optional[Context] = None,
                 mtu: int = DEFAULT_MTU,
                 rules: Optional[List[int]] = None,
                 auth: Optional[Authenticator] = None,
                 policy: Optional[Policy] = None,
                 access: Optional[ChannelAccess] = None,
                 deliver: Optional[Callable[[bytes], None]] = None,
                 arq: bool = False,
                 clock: Callable[[], float] = time.monotonic,
                 rx_context: Optional[Context] = None,
                 t_reasm: Optional[float] = None,
                 allow_large_mtu: bool = False,
                 t_turn: float = 0.1,
                 t_ack: Optional[float] = None,
                 t_frag: Optional[float] = None,
                 n_retry: int = N_RETRY,
                 rng: Optional[random.Random] = None) -> None:
        self.bearer = bearer
        self.auth = auth
        fcs = 0 if bearer.fcs is FcsMode.OMITTED else 2
        tag = TAG_OCTETS if auth else 0
        #: Largest fragment payload: a short header, the FCS, the authenticator.
        self.max_fragment_payload = bearer.max_pdu - 1 - fcs - tag
        check_mtu(mtu, self.max_fragment_payload, allow_large_mtu)
        self.mtu = mtu
        self.ident = Identifier(callsign, clock=clock)
        self.callsign = self.ident.callsign
        self.compressor = Compressor(context or Context(), rules, rx_context)
        if t_reasm is None:
            largest = min(bearer.max_pdu, mtu + 2 + tag + fcs)
            t_reasm = t_reasm_for(bearer.wallclock(largest))
        self.reasm = Reassembler(t_reasm=t_reasm, mtu=mtu, clock=clock)
        self.policy = policy or Policy(enabled=False)
        self.arq = arq
        self.deliver = deliver or (lambda pkt: None)
        self._clock = clock
        self.links: Dict[int, Link] = {}
        #: HELLOs sent and not yet answered: peer call sign -> PROPLID bitmap.
        self.pending: Dict[str, int] = {}
        self.t_turn = t_turn
        self._t_ack = t_ack
        self._t_frag = t_frag
        self.n_retry = n_retry
        self._rng = rng or random.Random()
        #: ARQ sender state: the datagram in flight, and those held behind it.
        self._out: Dict[int, Outgoing] = {}
        self._queue: Dict[int, List[bytes]] = {}
        self.access = access or ChannelAccess(
            bearer.is_busy, duty=DutyCycle(clock=clock), clock=clock)
        self.stats = {"tx_datagrams": 0, "tx_pdus": 0, "rx_pdus": 0,
                      "rx_datagrams": 0, "bad_fcs": 0, "bad_auth": 0,
                      "malformed": 0, "lid_conflicts": 0, "refused": 0,
                      "policy_refused": 0, "too_big": 0, "deferred": 0,
                      "identifications": 0, "airtime": 0.0,
                      "octets_saved": 0, "arq_acked": 0,
                      "arq_retransmitted": 0, "arq_abandoned": 0,
                      "acks_sent": 0}

    # ---------------------------------------------------------------- links

    def add_link(self, lid: int, peer_call: str, mtu: int = DEFAULT_MTU,
                 profile: int = 0, arq: bool = False) -> Link:
        """Configure a link statically.

        The specification recommends this for a pre-arranged point-to-point
        link, because it removes a HELLO round trip that costs minutes.
        """
        if lid not in LIDS:
            raise ValueError("LID 0 is reserved; use 1 to 3")
        peer = peer_call.upper()
        other = self.links.get(lid)
        if other is not None and other.peer_call != peer:
            raise ValueError(f"LID {lid} is already the link to "
                             f"{other.peer_call}")
        if mtu < MIN_MTU:
            raise MtuError(f"peer MTU {mtu} is below {MIN_MTU}")
        link = Link(lid, peer, mtu, profile, True, arq)
        self.links[lid] = link
        return link

    def usable_lids(self, peer_call: str) -> List[int]:
        """The LIDs this station can use for a link with *peer_call*: those
        not bound to a link with another station, and not offered in a HELLO
        still pending to another station.  A LID already bound to a link with
        *peer_call* counts as usable, because a new HELLO replaces that link.
        """
        peer = peer_call.upper()
        reserved = 0
        for other, bitmap in self.pending.items():
            if other != peer:
                reserved |= bitmap
        return [lid for lid in LIDS
                if (lid not in self.links or self.links[lid].peer_call == peer)
                and not reserved & (1 << (lid - 1))]

    def free_lid(self) -> Optional[int]:
        """The lowest LID not bound to any link, or None."""
        for lid in LIDS:
            if lid not in self.links:
                return lid
        return None

    def _forget_peer(self, call: str) -> None:
        """Discard any link with *call*: a HELLO replaces link state."""
        for lid, lk in list(self.links.items()):
            if lk.peer_call == call:
                del self.links[lid]
                self.reasm.reset(lid)
                self._drop_arq(lid)

    def _my_profile(self, default: int = 0) -> int:
        return self.bearer.profile if self.bearer.profile is not None \
            else default

    def hello(self, peer_call: str, profile: Optional[int] = None,
              lids: Optional[List[int]] = None) -> int:
        """Begin link establishment with *peer_call*.  Returns the PROPLID
        bitmap offered; the responder chooses one of those LIDs.

        The offer is every LID usable for this peer (:meth:`usable_lids`),
        or the subset *lids*.  Until the HELLO is answered, aborted or
        replaced, the LIDs offered are not offered or assigned to any other
        station.  The existing link with the same peer, if any, stays in use
        until the HELLO-ACK replaces it.
        """
        peer = peer_call.upper()
        usable = self.usable_lids(peer)
        offer = usable if lids is None else [x for x in lids if x in usable]
        if not offer:
            raise ValueError("no usable LID: three links are in use or "
                             "offered to other stations")
        if profile is None:
            profile = self._my_profile()
        bitmap = P.lid_bitmap(offer)
        self.pending[peer] = bitmap
        self._emit(P.hello(bitmap, self.callsign, self.mtu, profile),
                   peer=peer)
        return bitmap

    # ------------------------------------------------------------- transmit

    def send_datagram(self, pkt: bytes, lid: int = 1) -> bool:
        """Offer an IP datagram to the link.  Returns True if it was sent,
        or, with ARQ enabled on the link, accepted: held behind the datagram
        already in flight there ("Fragmentation and Reassembly": at most one
        datagram in flight per link per direction)."""
        link = self.links.get(lid)
        if link is None or not link.established:
            log.warning("no established link %d; datagram discarded", lid)
            return False

        if not self.policy.permits(pkt):
            self.stats["policy_refused"] += 1
            log.warning("traffic policy refused a %d-octet datagram "
                        "(gateway allow-list); permitted: %s",
                        len(pkt), self.policy.describe())
            return False

        if len(pkt) > link.mtu:
            self.stats["too_big"] += 1
            log.warning("%d octets exceeds the link MTU of %d",
                        len(pkt), link.mtu)
            return False

        if self._arq_on(link) and lid in self._out:
            q = self._queue.setdefault(lid, [])
            if len(q) >= ARQ_QUEUE:
                log.warning("ARQ queue on link %d full; datagram discarded",
                            lid)
                return False
            q.append(pkt)
            return True
        return self._transmit_datagram(pkt, link)

    def _transmit_datagram(self, pkt: bytes, link: Link) -> bool:
        lid = link.lid
        rule_id, residue = self.compressor.compress(pkt)
        if rule_id is not None:
            self.stats["octets_saved"] += len(pkt) - len(residue)

        per_pdu = max(1, self.bearer.max_pdu - (2 if rule_id is not None else 1)
                      - (4 if self.auth else 0)
                      - (0 if self.bearer.fcs is FcsMode.OMITTED else 2))
        try:
            pdus = fragment(residue, per_pdu, lid, rule_id)
        except PduError as exc:
            self.stats["too_big"] += 1
            log.warning("cannot fragment: %s", exc)
            return False

        sent = 0
        for p in pdus:
            if self._emit(p):
                sent += 1
        if sent:
            self.stats["tx_datagrams"] += 1
            link.last_tx = self._clock()
        if self._arq_on(link):
            # The datagram is in flight until completely acknowledged or
            # abandoned, whether or not every fragment went out this time.
            out = Outgoing(pdus, t_ack=self.t_ack(pdus),
                           unreported=set(range(len(pdus))))
            self._out[lid] = out
            self._arm(out)
            return True
        return sent == len(pdus)

    # ------------------------------------------------------------------ ARQ

    def _arq_on(self, link: Optional[Link]) -> bool:
        return link is not None and (link.arq or self.arq)

    def _wire_len(self, p: Pdu) -> int:
        fcs = 0 if self.bearer.fcs is FcsMode.OMITTED else p.fcs_width
        return len(p.header()) + len(p.payload) + fcs + \
            (TAG_OCTETS if self.auth else 0)

    def t_ack(self, pdus: List[Pdu]) -> float:
        """T_ack for a datagram, T_pdu being its largest PDU's elapsed time."""
        if self._t_ack is not None:
            return self._t_ack
        t_pdu = max(self.bearer.wallclock(self._wire_len(p)) for p in pdus)
        return t_ack_for(t_pdu, self.t_turn)

    def t_frag(self) -> float:
        """T_frag, T_pdu being the largest PDU the peer may send."""
        if self._t_frag is not None:
            return self._t_frag
        return t_frag_for(self.bearer.wallclock(self.bearer.max_pdu))

    def _arm(self, out: Outgoing) -> None:
        """Start the wait after the original transmission (T_ack) or after
        the k-th retransmission (2^k * T_ack), randomized by a factor drawn
        uniformly from [1.0, 1.5] ("Timers")."""
        wait = out.t_ack * (2 ** out.rounds) * self._rng.uniform(1.0, 1.5)
        out.deadline = self._clock() + wait

    def _retransmit(self, lid: int, which: List[int]) -> None:
        """One retransmission round of the fragments *which*, or abandonment
        if N_retry rounds have already been made."""
        out = self._out.get(lid)
        if out is None:
            return
        if out.rounds >= self.n_retry:
            self._abandon(lid)
            return
        out.rounds += 1
        for i in which:
            self._emit(out.pdus[i])
            out.unreported.add(i)
            self.stats["arq_retransmitted"] += 1
        self._arm(out)

    def _abandon(self, lid: int) -> None:
        """"Optional ARQ Profile": abandon and discard, signalling nothing
        upward, since IP is permitted to lose packets."""
        self.stats["arq_abandoned"] += 1
        log.warning("link %d: datagram abandoned after %d retransmissions",
                    lid, self.n_retry)
        self._finish(lid)

    def _finish(self, lid: int) -> None:
        """The datagram in flight is done with; send the next one held."""
        self._out.pop(lid, None)
        q = self._queue.get(lid)
        link = self.links.get(lid)
        while q and link is not None and lid not in self._out:
            self._transmit_datagram(q.pop(0), link)

    def _drop_arq(self, lid: int) -> None:
        self._out.pop(lid, None)
        self._queue.pop(lid, None)

    def _on_ack(self, p: Pdu, nak: bool = False) -> None:
        """Sender side.  An ACK's bitmap marks the fragments received; any
        still missing are retransmitted at once, as one round.  A NAK is a
        hint naming fragments to resend, and acknowledges nothing."""
        out = self._out.get(p.lid)
        if out is None or len(p.payload) != 1:
            return
        bits = {i for i in range(len(out.pdus))
                if p.payload[0] & (0x80 >> i)}
        if nak:
            wanted = [i for i in out.missing() if i in bits]
            if wanted:
                self._retransmit(p.lid, wanted)
            return
        out.acked |= bits
        self._report_outcomes(out, bits)
        missing = out.missing()
        if not missing:
            self.stats["arq_acked"] += 1
            self._finish(p.lid)
            return
        self._retransmit(p.lid, missing)

    def _report_outcomes(self, out: Outgoing, bits: Set[int]) -> None:
        """Tell a bearer that adapts its PDU size which of the fragments
        sent since the last ACK this ACK covers."""
        hook = getattr(self.bearer, "report_pdu", None)
        if hook is not None:
            for i in sorted(out.unreported):
                hook(self._wire_len(out.pdus[i]), i in bits)
        out.unreported.clear()

    def _send_ack(self, lid: int, bitmap: int) -> None:
        if self._emit(P.ack(lid, bitmap)):
            self.stats["acks_sent"] += 1

    def _arq_tick(self) -> None:
        now = self._clock()
        # Sender: T_ack or T_retry expired with fragments unacknowledged.
        for lid, out in list(self._out.items()):
            if now >= out.deadline:
                self._retransmit(lid, out.missing())
        # Receiver: T_frag expired with a reassembly in progress; report what
        # has arrived, once per gap.
        for lid, st in self.reasm.in_progress():
            link = self.links.get(lid)
            if self._arq_on(link) and not st.gap_reported \
                    and now - st.touched > self.t_frag():
                st.gap_reported = True
                self._send_ack(lid, st.bitmap())

    def _emit(self, p: Pdu, peer: Optional[str] = None) -> bool:
        """Serialize, authenticate, acquire the channel, and transmit.

        *peer* names the station a PDU on LID 0 is addressed to (a HELLO or
        HELLO-ACK), whose key and send counter authenticate it; on LID 1 to 3
        it is the peer bound to the LID.  A BEACON or ID on LID 0 is a
        broadcast.  An ABORT on LID 0 is never authenticated ("Authentication").
        """
        body = p.header() + p.payload
        if self.auth is not None and not (p.lid == 0 and p.type is Type.ABORT):
            if p.lid == 0 and p.type is Type.MAP:
                log.warning("MAP on LID 0 is not accepted where "
                            "authentication is configured; not sent")
                return False
            if p.type in (Type.HELLO, Type.HELLO_ACK):
                pass                     # addressed to *peer*, any LID
            elif p.lid != 0:
                link = self.links.get(p.lid)
                peer = link.peer_call if link is not None else peer
            elif p.type in (Type.BEACON, Type.ID):
                peer = None
            elif peer is None:
                log.warning("no addressee for an authenticated %r", p)
                return False
            body = self.auth.sign(body, self.callsign, peer)
        if self.bearer.fcs is FcsMode.OMITTED:
            wire = body
        elif p.fcs_width == 1:
            from .crc import crc8_autosar
            wire = body + bytes([crc8_autosar(body)])
        else:
            from .crc import crc16_ccitt
            wire = body + crc16_ccitt(body).to_bytes(2, "big")

        seconds = self.bearer.airtime(len(wire))
        is_id = p.type is Type.ID
        try:
            self.access.acquire(seconds, is_identification=is_id)
        except (ChannelBusy, DutyExhausted) as exc:
            self.stats["deferred"] += 1
            log.warning("not transmitting %r: %s", p, exc)
            return False

        try:
            actual = self.bearer.send(wire)
        except RuntimeError as exc:
            # The bearer refused (JS8 turn-taking, an unusable time
            # reference, no modem): nothing went out, so nothing is charged.
            self.stats["refused"] += 1
            log.warning("bearer refused %r: %s", p, exc)
            return False
        self.access.charge(actual)
        self.ident.note_transmission()
        self.stats["tx_pdus"] += 1
        self.stats["airtime"] += actual
        log.debug("sent %r in %.1f s (%d octets)", p, actual, len(wire))
        return True

    # -------------------------------------------------------------- receive

    def poll(self, timeout: float = 0.0) -> int:
        """Process whatever the bearer has.  Returns the number of PDUs
        handled."""
        n = 0
        while True:
            got = self.bearer.recv(timeout if n == 0 else 0.0)
            if got is None:
                return n
            n += 1
            self._handle(got)

    def _handle(self, got: Received) -> None:
        if not got.ok:
            self.stats["bad_fcs"] += 1
            return
        wire = got.wire
        if not wire:
            return

        # Order matters here.  The authenticator sits between the payload and
        # the frame check sequence, so the FCS covers it: the FCS
        # must be verified over header + payload + authenticator FIRST, and
        # only then may the authenticator be stripped.  Verifying in the other
        # order makes every authenticated PDU fail its FCS check.
        fcs_ok = True
        trailer = b""
        if self.bearer.fcs is not FcsMode.OMITTED:
            w = 1 if self._narrow(wire) else 2
            if len(wire) <= w:
                self.stats["bad_fcs"] += 1
                return
            body, trailer = wire[:-w], wire[-w:]
            if w == 1:
                from .crc import crc8_autosar
                fcs_ok = crc8_autosar(body) == trailer[0]
            else:
                from .crc import crc16_ccitt
                fcs_ok = crc16_ccitt(body) == int.from_bytes(trailer, "big")
            if not fcs_ok:
                # "Integrity": discard silently, and send nothing in response
                # -- not even a NAK -- because the LID and TYPE of a corrupted
                # PDU cannot be trusted.
                self.stats["bad_fcs"] += 1
                log.debug("discarding PDU: FCS mismatch")
                return
            wire = body

        if self.auth is not None:
            lid = (wire[0] & 0x03) if (wire[0] & 0x80) else ((wire[0] >> 3) & 3)
            if lid == 0 and wire == bytes([0x80 | (Type.ABORT << 2), wire[1]]):
                # "Authentication": an ABORT on LID 0 answers a HELLO and is
                # not authenticated.  It can cancel only a pending HELLO.
                pass
            else:
                claim = self._claimed_sender(wire, lid)
                if claim is None:
                    self.stats["bad_auth"] += 1
                    log.warning("authenticated PDU on LID %d from no known "
                                "station; discarded", lid)
                    return
                sender, broadcast = claim
                try:
                    wire = self.auth.verify(wire, sender, broadcast)
                except AuthError as exc:
                    self.stats["bad_auth"] += 1
                    log.warning("authentication failed: %s", exc)
                    return

        # The FCS is already verified (or absent), so parse without re-checking.
        try:
            p = Pdu.decode(wire, FcsMode.OMITTED)
        except PduError as exc:
            self.stats["malformed"] += 1
            log.debug("discarding PDU: %s", exc)
            return

        self.stats["rx_pdus"] += 1
        link = self.links.get(p.lid)
        if link is not None:
            link.last_rx = self._clock()

        if p.is_data:
            self._handle_data(p, link)
        else:
            self._handle_control(p, link)

    def _claimed_sender(self, signed: bytes,
                        lid: int) -> Optional[tuple]:
        """-> (call sign, broadcast?) whose key and counters an
        authenticated PDU is checked against, or None to discard it.

        HELLO and HELLO-ACK, whatever LID their header carries, and BEACON
        and ID on LID 0, name their sender in their own payload, and that
        call sign is used; BEACON and ID are broadcasts with a counter of
        their own.  Any other PDU on LID 1 to 3 is attributed to the peer
        bound to the LID.  Any other PDU on LID 0 (a MAP) names no sender and
        is not accepted.  *signed* still carries the authenticator.
        """
        body = signed[:-TAG_OCTETS]
        t = (body[0] >> 2) & 0x1F if body and body[0] & 0x80 else None
        raw = None
        if t in (Type.HELLO, Type.HELLO_ACK) and len(body) >= 3:
            raw, broadcast = body[3:3 + (body[2] & 0x0F)], False
        elif lid == 0 and t == Type.BEACON and len(body) >= 3:
            raw, broadcast = body[3:3 + body[2]], True
        elif lid == 0 and t == Type.ID:
            raw, broadcast = body[2:], True
        elif lid != 0:
            link = self.links.get(lid)
            return (link.peer_call, False) if link is not None else None
        if raw is None:
            return None
        try:
            call = raw.decode("ascii").upper()
        except UnicodeDecodeError:
            return None
        return (call, broadcast) if call else None

    @staticmethod
    def _narrow(wire: bytes) -> bool:
        if not (wire[0] & 0x80):
            return False
        try:
            return Type((wire[0] >> 2) & 0x1F) in P.NARROW_FCS_TYPES
        except ValueError:
            return False

    def _handle_data(self, p: Pdu, link: Optional[Link]) -> None:
        if link is None or not link.established:
            log.debug("data on unestablished link %d; discarded", p.lid)
            return
        try:
            assembled = self.reasm.feed(p)
        except PduError as exc:
            log.debug("reassembly refused the PDU: %s", exc)
            return
        if self._arq_on(link):
            # "Optional ARQ Profile": ACK a completed datagram, and ACK after
            # a LAST or CLAST whatever has arrived.  A fragment with no
            # reassembly behind it (its FIRST was lost) draws nothing: the
            # receiver holds no state for it, and the sender recovers on
            # T_ack expiry.
            if assembled is not None:
                self._send_ack(p.lid, self.reasm.completed_bitmap(p.lid))
            elif p.effective_cont is Cont.LAST and \
                    self.reasm.pending(p.lid) is not None:
                self._send_ack(p.lid, self.reasm.bitmap(p.lid))
        if assembled is None:
            return
        try:
            packet = self.compressor.decompress(p.rule_id, assembled)
        except ValueError as exc:
            log.warning("decompression failed, datagram discarded: %s", exc)
            return
        self.stats["rx_datagrams"] += 1
        if self.policy.permits(packet):
            self.deliver(packet)
        else:
            self.stats["policy_refused"] += 1
            log.warning("traffic policy refused an inbound %d-octet datagram",
                        len(packet))

    def _handle_control(self, p: Pdu, link: Optional[Link]) -> None:
        t = p.type
        if p.lid == 0 and t not in LID0_TYPES:
            log.debug("%s on LID 0 is not permitted; discarded", t.name)
            return
        if t is Type.HELLO:
            try:
                self._on_hello(p)
            except PduError as exc:
                self.stats["malformed"] += 1
                log.debug("discarding HELLO: %s", exc)
            return
        if t is Type.HELLO_ACK:
            try:
                self._on_hello_ack(p)
            except PduError as exc:
                self.stats["malformed"] += 1
                log.debug("discarding HELLO-ACK: %s", exc)
            return
        if t is Type.ABORT:
            self._on_abort(p)
            return
        if p.lid != 0 and (link is None or not link.established) \
                and t not in LID0_TYPES:
            log.debug("%s on unestablished link %d; discarded", t.name, p.lid)
            return
        if t is Type.BEACON:
            call, grid, cap = P.parse_beacon(p)
            log.info("beacon from %s at %s, capability 0b%04b", call, grid, cap)
        elif t is Type.ID:
            log.info("identification from %s",
                     p.payload.decode("ascii", "replace"))
        elif t is Type.ECHO:
            self._emit(P.echo_reply(p.lid, p.payload))
        elif t is Type.ECHO_REPLY:
            log.info("echo reply, %d octets", len(p.payload))
        elif t is Type.ACK:
            log.debug("ack bitmap 0b%08b",
                      p.payload[0] if p.payload else 0)
            self._on_ack(p)
        elif t is Type.NAK:
            self._on_ack(p, nak=True)
        elif t is Type.MAP:
            if p.lid == 0 and self.auth is not None:
                # "Authentication": MAP must be sent on an established link.
                log.warning("MAP on LID 0 refused: authentication is "
                            "configured")
                return
            for af, plen, raw in P.parse_mapping(p):
                log.info("peer advertises IPv%d prefix /%d", af, plen)
        else:
            log.debug("unhandled control type %s", t.name)

    # ------------------------------------------------- link establishment

    def _on_hello(self, p: Pdu) -> None:
        """Responder side.  Choose a LID offered in the PROPLID bitmap that
        is not this station's link to another station, and return it in
        HELLO-ACK; if none qualifies, ABORT with reason 4.  ABORTs answering
        a HELLO are sent with LID 0."""
        bitmap, call, mtu = P.parse_hello(p)
        call = call.upper()
        if bitmap & 0b1000 or not bitmap:
            raise PduError(f"HELLO PROPLID 0b{bitmap:04b} is not a bitmap "
                           f"of LIDs 1 to 3")
        supported = self.bearer.supported_profiles
        if supported is not None and p.param not in supported:
            log.warning("HELLO from %s proposes profile %d, unsupported",
                        call, p.param)
            self._emit(P.abort(0, Abort.PROFILE_NOT_SUPPORTED))
            return
        if mtu < MIN_MTU:
            log.warning("HELLO from %s advertises MTU %d", call, mtu)
            self._emit(P.abort(0, Abort.MTU_UNACCEPTABLE))
            return
        offered = P.bitmap_lids(bitmap)
        # A LID this station uses for this same peer counts as free.
        choice = [lid for lid in self.usable_lids(call) if lid in offered]
        if not choice:
            self.stats["lid_conflicts"] += 1
            log.warning("HELLO from %s offers LIDs %s, none free here",
                        call, sorted(offered))
            self._emit(P.abort(0, Abort.LID_CONFLICT))
            return
        lid = choice[0]
        # A HELLO from the same peer replaces its link state, and any HELLO
        # of ours still pending to it.
        self._forget_peer(call)
        self.pending.pop(call, None)
        agreed = min(mtu, self.mtu)
        self.links[lid] = Link(lid, call, agreed, p.param, True)
        log.info("link %d established with %s, MTU %d, profile %d",
                 lid, call, agreed, p.param)
        self._emit(P.hello(lid, self.callsign, self.mtu,
                           self._my_profile(p.param), ack=True), peer=call)

    def _on_hello_ack(self, p: Pdu) -> None:
        """Initiator side.  Adopt the LID in PROPLID if it is one the HELLO
        offered; discard the HELLO-ACK otherwise."""
        lid, call, mtu = P.parse_hello(p)
        call = call.upper()
        bitmap = self.pending.get(call)
        if bitmap is None:
            log.debug("unsolicited HELLO-ACK from %s; ignored", call)
            return
        if lid not in P.bitmap_lids(bitmap):
            raise PduError(f"HELLO-ACK PROPLID {lid} was not offered "
                           f"(0b{bitmap:04b})")
        del self.pending[call]
        if mtu < MIN_MTU:
            self._emit(P.abort(lid, Abort.MTU_UNACCEPTABLE), peer=call)
            return
        self._forget_peer(call)
        lk = Link(lid, call, min(mtu, self.mtu), p.param, True)
        self.links[lid] = lk
        log.info("link %d confirmed by %s, MTU %d", lid, call, lk.mtu)

    def _on_abort(self, p: Pdu) -> None:
        log.warning("ABORT on LID %d, reason %d", p.lid, p.param)
        if p.lid == 0:
            # An ABORT answering a HELLO: it discards the pending HELLO, and
            # never an established link.
            self.pending.clear()
            return
        self.links.pop(p.lid, None)
        self.reasm.reset(p.lid)
        self._drop_arq(p.lid)

    # ----------------------------------------------------------------- tick

    def tick(self) -> None:
        """Housekeeping: identification, reassembly and ARQ timers.

        Call at least once per second in an operational loop.
        """
        self._arq_tick()
        self.reasm.expire()
        if self.ident.due():
            self.identify()

    def identify(self) -> bool:
        """Send station identification in the bearer's native form.

        "Station Identification": this bypasses the duty-cycle cap, and if
        the budget is exhausted the station identifies and then ceases
        transmitting.  On Morse the bearer keys the call sign as plain
        Morse; a bearer with no native form falls back to an ID PDU.
        """
        try:
            self.access.acquire(4.0, is_identification=True)
        except ChannelBusy as exc:
            log.error("cannot identify: %s", exc)
            return False
        try:
            seconds = self.bearer.identify(self.callsign)
        except NotImplementedError:
            if not self._emit(P.station_id(self.callsign)):
                return False
            seconds = 0.0
        else:
            self.access.charge(seconds)
            self.stats["airtime"] += seconds
        self.ident.note_identification()
        self.stats["identifications"] += 1
        log.info("identified as %s", self.callsign)
        return True

    def end_communication(self) -> bool:
        """Identify at the end of a communication, as "Station
        Identification" requires.  Call when a communication ends and on
        shutdown.

        A bearer with its own end-of-communication handling (J-NATIVE queues
        the identification behind frames still waiting for their slots) is
        asked to do it; otherwise the engine identifies if it has transmitted
        since the last identification.  Returns True if an identification was
        sent or queued.
        """
        hook = getattr(self.bearer, "end_communication", None)
        if callable(hook):
            done = bool(hook())
            if done:
                self.ident.note_identification()
                self.stats["identifications"] += 1
            return done
        if self.ident.end_of_communication():
            return self.identify()
        return False

    def report(self) -> str:
        s = self.stats
        return (f"{self.callsign} over {self.bearer.name}: "
                f"tx {s['tx_datagrams']} datagrams in {s['tx_pdus']} PDUs, "
                f"rx {s['rx_datagrams']} datagrams from {s['rx_pdus']} PDUs, "
                f"{s['airtime']:.0f} s airtime, "
                f"{s['octets_saved']} octets saved by compression, "
                f"{s['bad_fcs']} bad FCS, {s['bad_auth']} bad auth, "
                f"{s['identifications']} IDs")
