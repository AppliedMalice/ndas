"""Static-context header compression.

draft-pesce-ndas-morse-00, "Static Context Header Compression" and the
"Mandatory Compression Rules" appendix.

The context is provisioned out of band and is identical at both ends.  Rules
are directional: a context describes packets in the orientation of the
station that *sends* them, and a pair of stations provisions one in each
direction.  :class:`Compressor` therefore holds two, ``ctx`` for what this
station transmits and ``rx_ctx`` for what it receives, the latter defaulting
to the mirror image of the former.

No state is built from observed traffic, by any rule: compressing or
decompressing one packet never depends on another, so a lost packet cannot
desynchronize the two ends.

Each rule is a pair of functions, compress(packet) -> residue or None and
decompress(residue) -> packet.  A rule returns None rather than raising when
a packet does not match it, so that the caller can try the next rule and fall
back to an uncompressed PDU.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Dict, List, Optional, Tuple

from .bits import BitReader, BitWriter
from .inet import (ICMPEcho, IPv4, PROTO_ICMP, PROTO_TCP, PROTO_UDP, TCP, UDP,
                   checksum, ipv4_pseudo_header)

#: Rule 0 is reserved and MUST NOT appear on the air.
RESERVED_RULE = 0
#: Rules 1 to 3 are assigned by the specification and MUST be implemented.
MANDATORY_RULES = (1, 2, 3)
#: Rules 4 to 11 are assigned through the registry (Specification Required).
#: None is assigned yet.
REGISTRY_RULES = tuple(range(4, 12))
#: Rules 12 to 15 are Private Use: local provisioning, no interoperable meaning.
PRIVATE_RULES = tuple(range(12, 16))


@dataclass
class Context:
    """One direction of one link's compression context.

    Addresses are packed octets, in the orientation of the packets this
    context describes: ``v4_src`` is the sender's address.  Use
    :meth:`mirror` to obtain the context for the opposite direction.
    """
    v4_src: Optional[bytes] = None
    v4_dst: Optional[bytes] = None

    udp_sport: Optional[int] = None
    udp_dport: Optional[int] = None
    tcp_sport: Optional[int] = None
    tcp_dport: Optional[int] = None

    v4_dscp_ecn: int = 0
    v4_ttl: int = 64

    def mirror(self) -> "Context":
        """The context for packets travelling the other way: addresses and
        ports swapped."""
        return replace(self, v4_src=self.v4_dst, v4_dst=self.v4_src,
                       udp_sport=self.udp_dport, udp_dport=self.udp_sport,
                       tcp_sport=self.tcp_dport, tcp_dport=self.tcp_sport)


def _ipv4_matches(ip: IPv4, ctx: Context, proto: int, pkt: bytes) -> bool:
    """The IPv4 header elide-fixed checks shared by all three rules, plus the
    consistency of the elide-computed Total Length."""
    return (ip.proto == proto
            and ip.dscp_ecn == ctx.v4_dscp_ecn and ip.ident == 0
            and ip.flags_frag == 0 and ip.ttl == ctx.v4_ttl
            and ip.src == ctx.v4_src and ip.dst == ctx.v4_dst
            and ip.total_length == len(pkt))


def _ipv4_build(ctx: Context, proto: int, upper_len: int) -> bytes:
    return IPv4(ctx.v4_dscp_ecn, IPv4.HDR_LEN + upper_len, 0, 0, ctx.v4_ttl,
                proto, ctx.v4_src, ctx.v4_dst).build()


# -------------------------------------------------------------------------
# Rule 1: IPv4 + UDP, fully elided.  "Rule 1: IPv4 and UDP, Fully Elided".
# -------------------------------------------------------------------------

def _c_rule1(pkt: bytes, ctx: Context) -> Optional[bytes]:
    try:
        ip = IPv4.parse(pkt)
        udp = UDP.parse(pkt[IPv4.HDR_LEN:])
    except ValueError:
        return None
    if not _ipv4_matches(ip, ctx, PROTO_UDP, pkt):
        return None
    if udp.sport != ctx.udp_sport or udp.dport != ctx.udp_dport:
        return None
    if udp.length != len(pkt) - IPv4.HDR_LEN:
        return None
    return udp.payload                      # residue: zero header bits


def _d_rule1(residue: bytes, ctx: Context) -> bytes:
    ulen = UDP.HDR_LEN + len(residue)
    udp = UDP(ctx.udp_sport, ctx.udp_dport, ulen, residue)
    pseudo = ipv4_pseudo_header(ctx.v4_src, ctx.v4_dst, PROTO_UDP, ulen)
    return _ipv4_build(ctx, PROTO_UDP, ulen) + udp.build(pseudo)


# -------------------------------------------------------------------------
# Rule 2: IPv4 + ICMP Echo.  "Rule 2: IPv4 and ICMP Echo".
#
# Residue: 1-bit Type (the bit of value 8: 1 = Echo Request, 0 = Echo Reply),
# 16-bit Identifier, 16-bit Sequence Number, 7 zero padding bits = 5 octets,
# followed by the Echo data.
# -------------------------------------------------------------------------

RULE2_RESIDUE = 5


def _c_rule2(pkt: bytes, ctx: Context) -> Optional[bytes]:
    try:
        ip = IPv4.parse(pkt)
        echo = ICMPEcho.parse(pkt[IPv4.HDR_LEN:])
    except ValueError:
        return None
    if not _ipv4_matches(ip, ctx, PROTO_ICMP, pkt):
        return None
    # The checksum is elide-computed.  Decline a message whose checksum does
    # not verify, so that decompression never "repairs" a corrupted packet.
    if checksum(pkt[IPv4.HDR_LEN:]) != 0:
        return None
    w = (BitWriter().add(1 if echo.type == ICMPEcho.REQUEST else 0, 1)
         .add(echo.ident, 16).add(echo.seq, 16).add(0, 7))
    return w.octets() + echo.payload


def _d_rule2(residue: bytes, ctx: Context) -> bytes:
    if len(residue) < RULE2_RESIDUE:
        raise ValueError("rule 2 residue too short")
    r = BitReader(residue[:RULE2_RESIDUE])
    is_request, ident, seq = r.read(1), r.read(16), r.read(16)
    if r.read(7) != 0:
        raise ValueError("rule 2 padding bits must be zero")
    echo = ICMPEcho(ICMPEcho.REQUEST if is_request else ICMPEcho.REPLY,
                    ident, seq, residue[RULE2_RESIDUE:])
    msg = echo.build()
    return _ipv4_build(ctx, PROTO_ICMP, len(msg)) + msg


# -------------------------------------------------------------------------
# Rule 3: IPv4 + TCP.  "Rule 3: IPv4 and TCP".
# Residue: 32-bit sequence number, 32-bit acknowledgement number, 8-bit
# flags, 16-bit window = 88 bits = 11 octets, followed by the TCP payload.
# Stateless: every field is either elided against the static context or sent
# in full, so no segment depends on any other.  Any TCP option or a non-zero
# urgent pointer disqualifies the segment; in practice that excludes most SYN
# and SYN-ACK segments, which carry a Maximum Segment Size option.
# -------------------------------------------------------------------------

RULE3_RESIDUE = 11


def _c_rule3(pkt: bytes, ctx: Context) -> Optional[bytes]:
    try:
        ip = IPv4.parse(pkt)
        tcp = TCP.parse(pkt[IPv4.HDR_LEN:])     # refuses options, reserved
    except ValueError:
        return None
    if not _ipv4_matches(ip, ctx, PROTO_TCP, pkt):
        return None
    if tcp.sport != ctx.tcp_sport or tcp.dport != ctx.tcp_dport:
        return None
    if tcp.urgent != 0:
        return None
    # The checksum is elide-computed: decline a segment whose checksum does
    # not verify, so that decompression never "repairs" a corrupted one.
    tlen = len(pkt) - IPv4.HDR_LEN
    if checksum(ipv4_pseudo_header(ip.src, ip.dst, PROTO_TCP, tlen)
                + pkt[IPv4.HDR_LEN:]) != 0:
        return None
    w = (BitWriter().add(tcp.seq, 32).add(tcp.ack, 32).add(tcp.flags, 8)
         .add(tcp.window, 16))
    return w.octets() + tcp.payload


def _d_rule3(residue: bytes, ctx: Context) -> bytes:
    if len(residue) < RULE3_RESIDUE:
        raise ValueError("rule 3 residue too short")
    r = BitReader(residue[:RULE3_RESIDUE])
    seq, ackno, flags, window = r.read(32), r.read(32), r.read(8), r.read(16)
    payload = residue[RULE3_RESIDUE:]
    tcp = TCP(ctx.tcp_sport, ctx.tcp_dport, seq, ackno, flags, window, 0,
              payload)
    tlen = TCP.HDR_LEN + len(payload)
    pseudo = ipv4_pseudo_header(ctx.v4_src, ctx.v4_dst, PROTO_TCP, tlen)
    return _ipv4_build(ctx, PROTO_TCP, tlen) + tcp.build(pseudo)


# -------------------------------------------------------------------------

_RULES = {
    1: (_c_rule1, _d_rule1, "IPv4+UDP, fully elided"),
    2: (_c_rule2, _d_rule2, "IPv4+ICMP Echo"),
    3: (_c_rule3, _d_rule3, "IPv4+TCP, no options"),
}


class Compressor:
    """Applies the provisioned rules in order, falling back to no compression.

    *ctx* describes transmitted packets and *rx_ctx* received ones; if
    *rx_ctx* is omitted it is ``ctx.mirror()``.  *enabled* is the ordered
    list of rule identifiers to try; the first match wins, so a deployment
    that provisions overlapping rules controls the precedence.
    """

    def __init__(self, ctx: Context, enabled: Optional[List[int]] = None,
                 rx_ctx: Optional[Context] = None) -> None:
        self.ctx = ctx
        self.rx_ctx = rx_ctx if rx_ctx is not None else ctx.mirror()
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
                continue                     # private-use id, not provisioned
            residue = entry[0](pkt, self.ctx)
            if residue is not None:
                self.stats[f"rule{rid}"] = self.stats.get(f"rule{rid}", 0) + 1
                return rid, residue
        self.stats["uncompressed"] += 1
        return None, pkt

    def decompress(self, rule_id: Optional[int], residue: bytes) -> bytes:
        """Reconstruct a received packet.  Raises on an unknown rule or a
        residue the rule cannot parse; the caller discards the datagram."""
        if rule_id is None:
            return residue
        if rule_id == RESERVED_RULE:
            raise ValueError("rule 0 received; discard")
        entry = _RULES.get(rule_id) if rule_id in self.enabled else None
        if entry is None:
            raise ValueError(f"rule {rule_id} not provisioned; discard")
        return entry[1](residue, self.rx_ctx)

    def saving(self, pkt: bytes) -> int:
        """Octets a compressor would save on *pkt*, for reporting."""
        rid, residue = self.compress(pkt)
        return 0 if rid is None else len(pkt) - len(residue)


def describe(rule_id: int) -> str:
    entry = _RULES.get(rule_id)
    if entry:
        return entry[2]
    if rule_id in PRIVATE_RULES:
        return f"rule {rule_id} (private use)"
    return f"rule {rule_id} (unassigned)"
