"""Minimal IPv4, UDP, TCP and ICMP Echo header handling.

Only what the compression rules of draft-pesce-ndas-morse-00 ("Mandatory
Compression Rules" appendix) need.  The document set carries IPv4 only (its
"Scope and Non-Goals" section), so there is no IPv6 here.  Deliberately not a
general-purpose packet library: it parses the fixed headers, rejects anything
with options, and computes the checksums the decompressor must restore.
"""

from __future__ import annotations

import ipaddress
import struct
from dataclasses import dataclass

PROTO_ICMP, PROTO_TCP, PROTO_UDP = 1, 6, 17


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

    def build(self, pseudo: bytes) -> bytes:
        h = struct.pack("!HHHH", self.sport, self.dport,
                        self.HDR_LEN + len(self.payload), 0)
        c = checksum(pseudo + h + self.payload)
        if c == 0:
            # RFC 768: a computed zero is transmitted as all ones, because an
            # all-zero field means "no checksum".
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
class ICMPEcho:
    """ICMP Echo (type 8) or Echo Reply (type 0), RFC 792.

    The ICMP checksum covers the ICMP message alone; there is no
    pseudo-header.
    """
    type: int           # 8 request, 0 reply
    ident: int
    seq: int
    payload: bytes

    HDR_LEN = 8
    REQUEST, REPLY = 8, 0

    @classmethod
    def parse(cls, msg: bytes) -> "ICMPEcho":
        if len(msg) < cls.HDR_LEN:
            raise ValueError("ICMP message shorter than its header")
        t, code, _csum, ident, seq = struct.unpack("!BBHHH", msg[:8])
        if t not in (cls.REQUEST, cls.REPLY):
            raise ValueError(f"ICMP type {t} is not Echo or Echo Reply")
        if code != 0:
            raise ValueError("ICMP Echo code must be 0")
        return cls(t, ident, seq, msg[8:])

    def build(self) -> bytes:
        h = struct.pack("!BBHHH", self.type, 0, 0, self.ident, self.seq)
        c = checksum(h + self.payload)
        return h[:2] + c.to_bytes(2, "big") + h[4:] + self.payload


def addr(text: str) -> bytes:
    """Textual IPv4 address to packed octets."""
    return ipaddress.IPv4Address(text).packed


def addr_text(raw: bytes) -> str:
    return str(ipaddress.IPv4Address(raw))
