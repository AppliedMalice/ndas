"""Minimal IPv4, IPv6, UDP, TCP and ICMPv6 header handling.

Only what the compression rules of draft-pesce-ndas-morse-00 Appendix C need.
Deliberately not a general-purpose packet library: it parses the fixed headers,
rejects anything with options or extension headers, and computes the three
checksums the decompressor must restore.
"""

from __future__ import annotations

import ipaddress
import struct
from dataclasses import dataclass
from typing import Optional

PROTO_TCP, PROTO_UDP, PROTO_ICMPV6 = 6, 17, 58


def ones_complement_sum(data: bytes) -> int:
    """The 16-bit one's complement checksum of RFC 1071, un-inverted."""
    if len(data) & 1:
        data += b"\x00"
    total = 0
    for i in range(0, len(data), 2):
        total += (data[i] << 8) | data[i + 1]
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return total


def checksum(data: bytes) -> int:
    return (~ones_complement_sum(data)) & 0xFFFF


# -------------------------------------------------------------------------


@dataclass
class IPv4:
    dscp_ecn: int
    total_length: int
    ident: int
    flags_frag: int
    ttl: int
    proto: int
    src: bytes
    dst: bytes

    HDR_LEN = 20

    @classmethod
    def parse(cls, pkt: bytes) -> "IPv4":
        if len(pkt) < cls.HDR_LEN:
            raise ValueError("IPv4 packet shorter than its header")
        ver_ihl = pkt[0]
        if ver_ihl >> 4 != 4:
            raise ValueError("not IPv4")
        if (ver_ihl & 0x0F) != 5:
            raise ValueError("IPv4 options present; not compressible")
        (dscp_ecn, total, ident, flags_frag, ttl, proto, _csum) = \
            struct.unpack("!BHHHBBH", pkt[1:12])
        return cls(dscp_ecn, total, ident, flags_frag, ttl, proto,
                   pkt[12:16], pkt[16:20])

    def build(self) -> bytes:
        h = struct.pack("!BBHHHBBH", 0x45, self.dscp_ecn, self.total_length,
                        self.ident, self.flags_frag, self.ttl, self.proto, 0)
        h += self.src + self.dst
        return h[:10] + checksum(h).to_bytes(2, "big") + h[12:]


@dataclass
class IPv6:
    traffic_class: int
    flow_label: int
    payload_length: int
    next_header: int
    hop_limit: int
    src: bytes
    dst: bytes

    HDR_LEN = 40

    @classmethod
    def parse(cls, pkt: bytes) -> "IPv6":
        if len(pkt) < cls.HDR_LEN:
            raise ValueError("IPv6 packet shorter than its header")
        w0 = int.from_bytes(pkt[0:4], "big")
        if (w0 >> 28) != 6:
            raise ValueError("not IPv6")
        tc = (w0 >> 20) & 0xFF
        flow = w0 & 0xFFFFF
        plen, nh, hlim = struct.unpack("!HBB", pkt[4:8])
        return cls(tc, flow, plen, nh, hlim, pkt[8:24], pkt[24:40])

    def build(self) -> bytes:
        w0 = (6 << 28) | (self.traffic_class << 20) | self.flow_label
        return (w0.to_bytes(4, "big")
                + struct.pack("!HBB", self.payload_length,
                              self.next_header, self.hop_limit)
                + self.src + self.dst)

    def pseudo_header(self, upper_len: int, proto: int) -> bytes:
        return (self.src + self.dst
                + upper_len.to_bytes(4, "big")
                + b"\x00\x00\x00" + bytes([proto]))


def ipv4_pseudo_header(src: bytes, dst: bytes, proto: int,
                       upper_len: int) -> bytes:
    return src + dst + bytes([0, proto]) + upper_len.to_bytes(2, "big")


@dataclass
class UDP:
    sport: int
    dport: int
    length: int
    payload: bytes

    HDR_LEN = 8

    @classmethod
    def parse(cls, seg: bytes) -> "UDP":
        if len(seg) < cls.HDR_LEN:
            raise ValueError("UDP segment shorter than its header")
        sport, dport, length, _csum = struct.unpack("!HHHH", seg[:8])
        return cls(sport, dport, length, seg[8:])

    def build(self, pseudo: bytes, force_nonzero: bool = False) -> bytes:
        h = struct.pack("!HHHH", self.sport, self.dport,
                        self.HDR_LEN + len(self.payload), 0)
        c = checksum(pseudo + h + self.payload)
        if c == 0 and force_nonzero:
            # RFC 768 / RFC 8200: a computed zero is transmitted as 0xFFFF.
            c = 0xFFFF
        return h[:6] + c.to_bytes(2, "big") + self.payload


@dataclass
class TCP:
    sport: int
    dport: int
    seq: int
    ack: int
    flags: int
    window: int
    urgent: int
    payload: bytes

    HDR_LEN = 20

    @classmethod
    def parse(cls, seg: bytes) -> "TCP":
        if len(seg) < cls.HDR_LEN:
            raise ValueError("TCP segment shorter than its header")
        sport, dport, seq, ack, off_rsv, flags, win, _csum, urg = \
            struct.unpack("!HHIIBBHHH", seg[:20])
        if (off_rsv >> 4) != 5:
            raise ValueError("TCP options present; not compressible")
        if (off_rsv & 0x0F) != 0:
            raise ValueError("TCP reserved bits set")
        return cls(sport, dport, seq, ack, flags, win, urg, seg[20:])

    def build(self, pseudo: bytes) -> bytes:
        h = struct.pack("!HHIIBBHHH", self.sport, self.dport, self.seq,
                        self.ack, 0x50, self.flags, self.window, 0,
                        self.urgent)
        c = checksum(pseudo + h + self.payload)
        return h[:16] + c.to_bytes(2, "big") + h[18:] + self.payload


@dataclass
class ICMPv6Echo:
    type: int           # 128 request, 129 reply
    ident: int
    seq: int
    payload: bytes

    HDR_LEN = 8

    @classmethod
    def parse(cls, msg: bytes) -> "ICMPv6Echo":
        if len(msg) < cls.HDR_LEN:
            raise ValueError("ICMPv6 message shorter than its header")
        t, code, _csum, ident, seq = struct.unpack("!BBHHH", msg[:8])
        if t not in (128, 129):
            raise ValueError(f"ICMPv6 type {t} is not Echo")
        if code != 0:
            raise ValueError("ICMPv6 Echo code must be 0")
        return cls(t, ident, seq, msg[8:])

    def build(self, pseudo: bytes) -> bytes:
        h = struct.pack("!BBHHH", self.type, 0, 0, self.ident, self.seq)
        c = checksum(pseudo + h + self.payload)
        return h[:2] + c.to_bytes(2, "big") + h[4:] + self.payload


def addr(text: str) -> bytes:
    """Textual address to packed octets."""
    return ipaddress.ip_address(text).packed


def addr_text(raw: bytes) -> str:
    return str(ipaddress.ip_address(raw))
