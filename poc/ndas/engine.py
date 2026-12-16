"""The NDAS engine: the state machine that ties everything together.

draft-pesce-ndas-morse-00 Section 5.

    host datagram
      -> compress (Section 4.5)
      -> fragment (Section 4.4)
      -> PDU framing and FCS (Section 4.2, 5.5)
      -> optional authenticator (Section 9.3)
      -> channel access, duty cycle, identification (Section 4.11, 9.2)
      -> bearer

and the reverse.  The engine is deliberately synchronous and single-threaded:
on a link where one PDU takes tens of seconds, concurrency buys nothing and
costs the ability to reason about what the station is doing.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from . import pdu as P
from .access import ChannelAccess, ChannelBusy, DutyCycle, DutyExhausted, Identifier
from .auth import AuthError, Authenticator
from .bearer import Bearer, Received
from .compress import Compressor, Context
from .frag import MAX_FRAGMENTS, Reassembler, fragment
from .pdu import Cont, FcsMode, Pdu, PduError, Type

log = logging.getLogger("ndas.engine")

#: Section 5.11.
DEFAULT_MTU = 128


@dataclass
class Link:
    """Per-peer state.  Section 5.8.

    Section 4.10 requires this to survive bearer outages of arbitrary length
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
    """The allow-list traffic policy of Section 9.6.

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
        if not pkt:
            return None
        ver = pkt[0] >> 4
        if ver == 4 and len(pkt) >= 20:
            proto, off = pkt[9], (pkt[0] & 0x0F) * 4
        elif ver == 6 and len(pkt) >= 40:
            proto, off = pkt[6], 40
        else:
            return None
        if proto in (6, 17) and len(pkt) >= off + 4:
            return proto, int.from_bytes(pkt[off + 2:off + 4], "big")
        return proto, None

    def describe(self) -> str:
        if not self.enabled:
            return "DISABLED -- every datagram is forwarded (Section 8.6 " \
                   "requires an allow-list on a gateway)"
        return ", ".join(f"proto {p}" + (f" port {q}" if q else " any port")
                         for p, q in self.allow) or "nothing permitted"


class Engine:
    """One NDAS station over one bearer."""

    def __init__(self, callsign: str, bearer: Bearer,
                 context: Optional[Context] = None,
                 mtu: int = DEFAULT_MTU,
                 rules: Optional[List[int]] = None,
                 auth: Optional[Authenticator] = None,
                 policy: Optional[Policy] = None,
                 access: Optional[ChannelAccess] = None,
                 deliver: Optional[Callable[[bytes], None]] = None,
                 arq: bool = False,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.bearer = bearer
        self.mtu = mtu
        self.ident = Identifier(callsign, clock=clock)
        self.callsign = self.ident.callsign
        self.compressor = Compressor(context or Context(), rules)
        self.reasm = Reassembler(mtu=mtu, clock=clock)
        self.auth = auth
        self.policy = policy or Policy(enabled=False)
        self.arq = arq
        self.deliver = deliver or (lambda pkt: None)
        self._clock = clock
        self.links: Dict[int, Link] = {}
        self.access = access or ChannelAccess(
            bearer.is_busy, duty=DutyCycle(clock=clock), clock=clock)
        self.stats = {"tx_datagrams": 0, "tx_pdus": 0, "rx_pdus": 0,
                      "rx_datagrams": 0, "bad_fcs": 0, "bad_auth": 0,
                      "policy_refused": 0, "too_big": 0, "deferred": 0,
                      "identifications": 0, "airtime": 0.0,
                      "octets_saved": 0}

    # ---------------------------------------------------------------- links

    def add_link(self, lid: int, peer_call: str, mtu: int = DEFAULT_MTU,
                 profile: int = 0, arq: bool = False) -> Link:
        """Configure a link statically.

        Section 4.6 recommends this for a pre-arranged point-to-point link,
        because it removes a HELLO round trip that costs minutes.
        """
        if not 1 <= lid <= 3:
            raise ValueError("LID 0 is reserved; use 1 to 3")
        link = Link(lid, peer_call.upper(), mtu, profile, True, arq)
        self.links[lid] = link
        return link

    def hello(self, lid: int, peer_call: str, profile: int = 0) -> None:
        """Begin link establishment."""
        link = self.links.setdefault(lid, Link(lid, peer_call.upper()))
        link.profile = profile
        self._emit(P.hello(lid, self.callsign, self.mtu, profile))

    # ------------------------------------------------------------- transmit

    def send_datagram(self, pkt: bytes, lid: int = 1) -> bool:
        """Offer an IP datagram to the link.  Returns True if it was sent."""
        link = self.links.get(lid)
        if link is None or not link.established:
            log.warning("no established link %d; datagram discarded", lid)
            return False

        if not self.policy.permits(pkt):
            self.stats["policy_refused"] += 1
            log.warning("traffic policy refused a %d-octet datagram "
                        "(Section 8.6); permitted: %s",
                        len(pkt), self.policy.describe())
            return False

        if len(pkt) > link.mtu:
            self.stats["too_big"] += 1
            log.warning("%d octets exceeds the link MTU of %d",
                        len(pkt), link.mtu)
            return False

        rule_id, residue = self.compressor.compress(pkt)
        if rule_id is not None:
            self.stats["octets_saved"] += len(pkt) - len(residue)
        else:
            # Section Appendix C.3: baseline rule 3 from the uncompressed SYN.
            self.compressor.observe_uncompressed(pkt)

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
        return sent == len(pdus)

    def _emit(self, p: Pdu) -> bool:
        """Serialize, authenticate, acquire the channel, and transmit."""
        body = p.header() + p.payload
        if self.auth is not None:
            body = self.auth.sign(p.lid, body)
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

        actual = self.bearer.send(wire)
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

        # Order matters here.  Section 9.3 puts the authenticator between the
        # payload and the frame check sequence, so the FCS covers it: the FCS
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
                self.stats["bad_fcs"] += 1
                log.debug("discarding PDU: FCS mismatch")
                return
            wire = body

        if self.auth is not None:
            lid = (wire[0] & 0x03) if (wire[0] & 0x80) else ((wire[0] >> 3) & 3)
            try:
                wire = self.auth.verify(lid, wire)
            except AuthError as exc:
                self.stats["bad_auth"] += 1
                log.warning("authentication failed: %s", exc)
                return

        # The FCS is already verified (or absent), so parse without re-checking.
        try:
            p = Pdu.decode(wire, FcsMode.OMITTED)
        except PduError as exc:
            self.stats["bad_fcs"] += 1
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
        if assembled is None:
            return
        try:
            packet = self.compressor.decompress(p.rule_id, assembled)
        except ValueError as exc:
            log.warning("decompression failed, datagram discarded: %s", exc)
            return
        if p.rule_id is None:
            self.compressor.observe_uncompressed(packet)
        self.stats["rx_datagrams"] += 1
        if self.policy.permits(packet):
            self.deliver(packet)
        else:
            self.stats["policy_refused"] += 1
            log.warning("traffic policy refused an inbound %d-octet datagram",
                        len(packet))
        if link.arq or self.arq:
            self._emit(P.ack(p.lid, 0x80 if p.effective_cont is Cont.SOLE
                             else self.reasm.bitmap(p.lid) or 0xFF))

    def _handle_control(self, p: Pdu, link: Optional[Link]) -> None:
        t = p.type
        if t is Type.HELLO:
            proplid, call, mtu = P.parse_hello(p)
            lid = proplid if 1 <= proplid <= 3 else p.lid
            agreed = min(mtu, self.mtu)
            self.links[lid] = Link(lid, call, agreed, p.param, True)
            log.info("link %d established with %s, MTU %d, profile %d",
                     lid, call, agreed, p.param)
            self._emit(P.hello(lid, self.callsign, agreed, p.param, ack=True))
        elif t is Type.HELLO_ACK:
            proplid, call, mtu = P.parse_hello(p)
            lk = self.links.setdefault(p.lid, Link(p.lid, call))
            lk.peer_call, lk.mtu, lk.established = call, min(mtu, self.mtu), True
            log.info("link %d confirmed by %s, MTU %d", p.lid, call, lk.mtu)
        elif t is Type.BEACON:
            call, grid, cap = P.parse_beacon(p)
            log.info("beacon from %s at %s, capability 0b%04b", call, grid, cap)
        elif t is Type.ID:
            log.info("identification from %s",
                     p.payload.decode("ascii", "replace"))
        elif t is Type.ECHO:
            self._emit(P.echo_reply(p.lid, p.payload))
        elif t is Type.ECHO_REPLY:
            log.info("echo reply, %d octets", len(p.payload))
        elif t is Type.ABORT:
            log.warning("peer aborted link %d, reason %d", p.lid, p.param)
            self.links.pop(p.lid, None)
            self.reasm.reset(p.lid)
        elif t is Type.ACK:
            log.debug("ack bitmap 0b%08b",
                      p.payload[0] if p.payload else 0)
        elif t is Type.MAP:
            for af, plen, raw in P.parse_mapping(p):
                log.info("peer advertises IPv%d prefix /%d", af, plen)
        else:
            log.debug("unhandled control type %s", t.name)

    # ----------------------------------------------------------------- tick

    def tick(self) -> None:
        """Housekeeping: identification and reassembly timers.

        Call at least once per second in an operational loop.
        """
        self.reasm.expire()
        if self.ident.due():
            self.identify()

    def identify(self) -> bool:
        """Send station identification in the bearer's native form.

        Section 8.2: this bypasses the duty-cycle cap, and if the budget is
        exhausted the station identifies and then ceases transmitting.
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

    def report(self) -> str:
        s = self.stats
        return (f"{self.callsign} over {self.bearer.name}: "
                f"tx {s['tx_datagrams']} datagrams in {s['tx_pdus']} PDUs, "
                f"rx {s['rx_datagrams']} datagrams from {s['rx_pdus']} PDUs, "
                f"{s['airtime']:.0f} s airtime, "
                f"{s['octets_saved']} octets saved by compression, "
                f"{s['bad_fcs']} bad FCS, {s['bad_auth']} bad auth, "
                f"{s['identifications']} IDs")
