"""Static-context header compression.

draft-pesce-ndas-morse-00 Section 4.5 and Appendix C.

The context is provisioned out of band and is identical at both ends.  No
state is built from observed traffic except the TCP sequence-number baseline of
rule 3, which is the one exception the specification allows and which falls
back to no compression when lost.

Each rule is a pair of functions, compress(packet) -> residue or None and
decompress(residue) -> packet.  A rule returns None rather than raising when
a packet does not match it, so that the caller can try the next rule and fall
back to an uncompressed PDU.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .bits import BitReader, BitWriter
from . import inet
from .inet import (ICMPv6Echo, IPv4, IPv6, PROTO_ICMPV6, PROTO_TCP, PROTO_UDP,
                   TCP, UDP, ipv4_pseudo_header)

#: Rule 0 is reserved and MUST NOT appear on the air.
RESERVED_RULE = 0
#: Rules 1 to 4 are assigned by the specification and MUST be implemented.
MANDATORY_RULES = (1, 2, 3, 4)
#: Rules 5 to 15 are Private Use.
PRIVATE_RULES = tuple(range(5, 16))


@dataclass
class Context:
    """One direction of one link's compression context.

    Addresses are packed octets.  ``v4_src``/``v4_dst`` and ``v6_src``/
    ``v6_dst`` are the local and remote addresses in the orientation of
    *transmitted* packets; the peer's context is the mirror image.
    """
    v4_src: Optional[bytes] = None
    v4_dst: Optional[bytes] = None
    v6_src: Optional[bytes] = None
    v6_dst: Optional[bytes] = None

    udp_sport: Optional[int] = None
    udp_dport: Optional[int] = None
    tcp_sport: Optional[int] = None
    tcp_dport: Optional[int] = None
    tcp_window: int = 1024

    icmpv6_ident: int = 0

    v4_dscp_ecn: int = 0
    v4_ttl: int = 64
    v6_traffic_class: int = 0
    v6_hop_limit: int = 64

    # Rule 3's sole piece of dynamic state (Appendix C.3).
    _tcp_seq: Optional[int] = None
    _tcp_ack: Optional[int] = None

    def reset_tcp(self) -> None:
        self._tcp_seq = None
        self._tcp_ack = None


# -------------------------------------------------------------------------
# Rule 1: IPv4 + UDP, fully elided.  Appendix C.1.
# -------------------------------------------------------------------------

def _c_rule1(pkt: bytes, ctx: Context) -> Optional[bytes]:
    try:
        ip = IPv4.parse(pkt)
    except ValueError:
        return None
    if ip.proto != PROTO_UDP:
        return None
    if (ip.dscp_ecn != ctx.v4_dscp_ecn or ip.ident != 0 or ip.flags_frag != 0
            or ip.ttl != ctx.v4_ttl
            or ip.src != ctx.v4_src or ip.dst != ctx.v4_dst):
        return None
    try:
        udp = UDP.parse(pkt[IPv4.HDR_LEN:])
    except ValueError:
        return None
    if udp.sport != ctx.udp_sport or udp.dport != ctx.udp_dport:
        return None
    if ip.total_length != len(pkt):
        return None
    return udp.payload                      # residue: zero header bits


def _d_rule1(residue: bytes, ctx: Context) -> bytes:
    udp = UDP(ctx.udp_sport, ctx.udp_dport, UDP.HDR_LEN + len(residue), residue)
    total = IPv4.HDR_LEN + UDP.HDR_LEN + len(residue)
    ip = IPv4(ctx.v4_dscp_ecn, total, 0, 0, ctx.v4_ttl, PROTO_UDP,
              ctx.v4_src, ctx.v4_dst)
    pseudo = ipv4_pseudo_header(ctx.v4_src, ctx.v4_dst, PROTO_UDP,
                                UDP.HDR_LEN + len(residue))
    return ip.build() + udp.build(pseudo)


# -------------------------------------------------------------------------
# Rule 2: IPv6 + UDP, fully elided.  Appendix C.2.
# -------------------------------------------------------------------------

def _c_rule2(pkt: bytes, ctx: Context) -> Optional[bytes]:
    try:
        ip = IPv6.parse(pkt)
    except ValueError:
        return None
    if ip.next_header != PROTO_UDP:
        return None
    if (ip.traffic_class != ctx.v6_traffic_class or ip.flow_label != 0
            or ip.hop_limit != ctx.v6_hop_limit
            or ip.src != ctx.v6_src or ip.dst != ctx.v6_dst):
        return None
    try:
        udp = UDP.parse(pkt[IPv6.HDR_LEN:])
    except ValueError:
        return None
    if udp.sport != ctx.udp_sport or udp.dport != ctx.udp_dport:
        return None
    if ip.payload_length != len(pkt) - IPv6.HDR_LEN:
        return None
    return udp.payload


def _d_rule2(residue: bytes, ctx: Context) -> bytes:
    ulen = UDP.HDR_LEN + len(residue)
    udp = UDP(ctx.udp_sport, ctx.udp_dport, ulen, residue)
    ip = IPv6(ctx.v6_traffic_class, 0, ulen, PROTO_UDP, ctx.v6_hop_limit,
              ctx.v6_src, ctx.v6_dst)
    # RFC 8200 makes the UDP checksum mandatory over IPv6, so a computed
    # zero must be sent as 0xFFFF.
    return ip.build() + udp.build(ip.pseudo_header(ulen, PROTO_UDP),
                                  force_nonzero=True)


# -------------------------------------------------------------------------
# Rule 3: IPv4 + TCP, delta-coded.  Appendix C.3.
# Residue: 16-bit sequence delta, 16-bit acknowledgement delta, 8-bit flags.
# -------------------------------------------------------------------------

def _c_rule3(pkt: bytes, ctx: Context) -> Optional[bytes]:
    try:
        ip = IPv4.parse(pkt)
    except ValueError:
        return None
    if ip.proto != PROTO_TCP:
        return None
    if (ip.dscp_ecn != ctx.v4_dscp_ecn or ip.ident != 0 or ip.flags_frag != 0
            or ip.ttl != ctx.v4_ttl
            or ip.src != ctx.v4_src or ip.dst != ctx.v4_dst):
        return None
    try:
        tcp = TCP.parse(pkt[IPv4.HDR_LEN:])
    except ValueError:
        return None
    if tcp.sport != ctx.tcp_sport or tcp.dport != ctx.tcp_dport:
        return None
    if tcp.window != ctx.tcp_window or tcp.urgent != 0:
        return None

    # Appendix C.3: a SYN carries the absolute initial sequence number, which
    # a delta cannot convey, so a SYN is never compressed with this rule.  Both
    # ends take their baseline from the uncompressed SYN instead.
    if tcp.flags & 0x02:
        ctx._tcp_seq, ctx._tcp_ack = tcp.seq, tcp.ack
        return None
    if ctx._tcp_seq is None:
        return None                          # no baseline yet
    dseq = (tcp.seq - ctx._tcp_seq) & 0xFFFFFFFF
    dack = (tcp.ack - ctx._tcp_ack) & 0xFFFFFFFF
    if dseq > 0xFFFF or dack > 0xFFFF:
        return None                          # delta does not fit
    ctx._tcp_seq, ctx._tcp_ack = tcp.seq, tcp.ack

    w = BitWriter().add(dseq, 16).add(dack, 16).add(tcp.flags, 8)
    return w.octets() + tcp.payload


def _d_rule3(residue: bytes, ctx: Context) -> bytes:
    if len(residue) < 5:
        raise ValueError("rule 3 residue too short")
    r = BitReader(residue[:5])
    dseq, dack, flags = r.read(16), r.read(16), r.read(8)
    payload = residue[5:]

    if flags & 0x02:
        raise ValueError("rule 3 MUST NOT carry a SYN segment (Appendix C.3)")
    if ctx._tcp_seq is None:
        raise ValueError("rule 3: no sequence baseline; the SYN was lost")
    seq = (ctx._tcp_seq + dseq) & 0xFFFFFFFF
    ackno = (ctx._tcp_ack + dack) & 0xFFFFFFFF
    ctx._tcp_seq, ctx._tcp_ack = seq, ackno

    tcp = TCP(ctx.tcp_sport, ctx.tcp_dport, seq, ackno, flags,
              ctx.tcp_window, 0, payload)
    total = IPv4.HDR_LEN + TCP.HDR_LEN + len(payload)
    ip = IPv4(ctx.v4_dscp_ecn, total, 0, 0, ctx.v4_ttl, PROTO_TCP,
              ctx.v4_src, ctx.v4_dst)
    pseudo = ipv4_pseudo_header(ctx.v4_src, ctx.v4_dst, PROTO_TCP,
                                TCP.HDR_LEN + len(payload))
    return ip.build() + tcp.build(pseudo)


# -------------------------------------------------------------------------
# Rule 4: IPv6 + ICMPv6 Echo.  Appendix C.4.
# Residue: 1-bit type (0 = request, 1 = reply), 16-bit sequence = 17 bits.
# -------------------------------------------------------------------------

def _c_rule4(pkt: bytes, ctx: Context) -> Optional[bytes]:
    try:
        ip = IPv6.parse(pkt)
    except ValueError:
        return None
    if ip.next_header != PROTO_ICMPV6:
        return None
    if (ip.traffic_class != ctx.v6_traffic_class or ip.flow_label != 0
            or ip.hop_limit != ctx.v6_hop_limit
            or ip.src != ctx.v6_src or ip.dst != ctx.v6_dst):
        return None
    try:
        echo = ICMPv6Echo.parse(pkt[IPv6.HDR_LEN:])
    except ValueError:
        return None
    if echo.ident != ctx.icmpv6_ident:
        return None
    w = BitWriter().add(0 if echo.type == 128 else 1, 1).add(echo.seq, 16)
    return w.octets() + echo.payload


def _d_rule4(residue: bytes, ctx: Context) -> bytes:
    if len(residue) < 3:
        raise ValueError("rule 4 residue too short")
    r = BitReader(residue[:3])
    is_reply = r.read(1)
    seq = r.read(16)
    if r.read(7) != 0:
        raise ValueError("rule 4 padding must be zero")
    echo = ICMPv6Echo(129 if is_reply else 128, ctx.icmpv6_ident, seq,
                      residue[3:])
    mlen = ICMPv6Echo.HDR_LEN + len(residue) - 3
    ip = IPv6(ctx.v6_traffic_class, 0, mlen, PROTO_ICMPV6, ctx.v6_hop_limit,
              ctx.v6_src, ctx.v6_dst)
    return ip.build() + echo.build(ip.pseudo_header(mlen, PROTO_ICMPV6))


# -------------------------------------------------------------------------

_RULES = {
    1: (_c_rule1, _d_rule1, "IPv4+UDP, fully elided"),
    2: (_c_rule2, _d_rule2, "IPv6+UDP, fully elided"),
    3: (_c_rule3, _d_rule3, "IPv4+TCP, delta-coded"),
    4: (_c_rule4, _d_rule4, "IPv6+ICMPv6 Echo"),
}


class Compressor:
    """Applies the provisioned rules in order, falling back to no compression.

    *enabled* is the ordered list of rule identifiers to try.  Rules are tried
    in the given order and the first match wins, so a deployment that
    provisions overlapping rules controls the precedence.
    """

    def __init__(self, ctx: Context, enabled: Optional[List[int]] = None) -> None:
        self.ctx = ctx
        self.enabled = list(enabled if enabled is not None else MANDATORY_RULES)
        for r in self.enabled:
            if r == RESERVED_RULE:
                raise ValueError("rule 0 is reserved and MUST NOT be used")
            if r not in _RULES and r not in PRIVATE_RULES:
                raise ValueError(f"rule {r} is not implemented")
        self.stats: Dict[str, int] = {"uncompressed": 0}

    def compress(self, pkt: bytes) -> Tuple[Optional[int], bytes]:
        """-> (rule id or None, residue or the original packet)."""
        for rid in self.enabled:
            entry = _RULES.get(rid)
            if entry is None:
                continue
            residue = entry[0](pkt, self.ctx)
            if residue is not None:
                self.stats[f"rule{rid}"] = self.stats.get(f"rule{rid}", 0) + 1
                return rid, residue
        self.stats["uncompressed"] += 1
        return None, pkt

    def decompress(self, rule_id: Optional[int], residue: bytes) -> bytes:
        """Reconstruct a packet.  Raises on an unknown rule or a residue the
        rule cannot parse; the caller discards the datagram."""
        if rule_id is None:
            return residue
        if rule_id == RESERVED_RULE:
            raise ValueError("rule 0 received; discard (Section 4.5)")
        entry = _RULES.get(rule_id)
        if entry is None:
            raise ValueError(f"rule {rule_id} not provisioned")
        return entry[1](residue, self.ctx)

    def observe_uncompressed(self, pkt: bytes) -> None:
        """Update rule 3's baseline from an uncompressed packet.

        A receiver MUST call this for every uncompressed datagram it accepts,
        so that the TCP baseline of Appendix C.3 is established from the SYN
        that the compressor declined to compress.
        """
        try:
            ip = IPv4.parse(pkt)
            if ip.proto != PROTO_TCP:
                return
            tcp = TCP.parse(pkt[IPv4.HDR_LEN:])
        except ValueError:
            return
        self.ctx._tcp_seq, self.ctx._tcp_ack = tcp.seq, tcp.ack

    def saving(self, pkt: bytes) -> int:
        """Octets a compressor would save on *pkt*, for reporting."""
        rid, residue = self.compress(pkt)
        return 0 if rid is None else len(pkt) - len(residue)


def describe(rule_id: int) -> str:
    entry = _RULES.get(rule_id)
    return entry[2] if entry else f"rule {rule_id} (private use)"
