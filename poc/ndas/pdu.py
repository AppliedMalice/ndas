"""NDAS Protocol Data Units.

draft-pesce-ndas-morse-00 Section 4.2 (format), 5.3 (types), 5.5 (integrity).

    Short header, one octet, carries user data:

         0   1   2   3   4   5   6   7
       +---+---+---+---+---+---+---+---+
       | 0 |  C    |  LID  |    SEQ    |
       +---+---+---+---+---+---+---+---+

    Long header, two octets, carries control and compressed data:

         0   1   2   3   4   5   6   7     8 ...............  15
       +---+---+---+---+---+---+---+---+ +---+---+---+---+---+---+---+---+
       | 1 |        TYPE       |  LID  | |     SEQ       |     PARAM     |
       +---+---+---+---+---+---+---+---+ +---+---+---+---+---+---+---+---+
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Optional

from .crc import crc8_autosar, crc16_ccitt


class Cont(enum.IntEnum):
    """Short-header continuation code."""
    SOLE = 0b00
    FIRST = 0b01
    MORE = 0b10
    LAST = 0b11


class Type(enum.IntEnum):
    """Long-header PDU type.  draft-pesce-ndas-morse-00 Table 3."""
    RESERVED = 0
    BEACON = 1
    HELLO = 2
    HELLO_ACK = 3
    ACK = 4
    NAK = 5
    KEEPALIVE = 6
    CSOLE = 7
    CFIRST = 8
    CMORE = 9
    CLAST = 10
    ABORT = 11
    ID = 12
    ECHO = 13
    ECHO_REPLY = 14
    MAP = 15
    ESCAPE = 31


#: Types that use the 8-bit frame check sequence.  Section 5.5.
NARROW_FCS_TYPES = frozenset({
    Type.ACK, Type.NAK, Type.KEEPALIVE, Type.ID, Type.ECHO, Type.ECHO_REPLY,
})

#: The compressed-data types, in continuation order, and the reverse map.
COMPRESSED_FOR_CONT = {
    Cont.SOLE: Type.CSOLE,
    Cont.FIRST: Type.CFIRST,
    Cont.MORE: Type.CMORE,
    Cont.LAST: Type.CLAST,
}
CONT_FOR_COMPRESSED = {v: k for k, v in COMPRESSED_FOR_CONT.items()}


class FcsMode(enum.Enum):
    """Whether a mapping's profile carries the NDAS frame check sequence."""
    REQUIRED = "required"   # Morse: the bearer has no check of its own.
    OMITTED = "omitted"     # JS8, JTTY: the bearer's CRC and FEC suffice.


class PduError(ValueError):
    """A PDU could not be parsed, or violates the specification."""


@dataclass
class Pdu:
    """One NDAS PDU.

    Exactly one of ``cont`` (short header) or ``type`` (long header) is set.
    """
    lid: int = 0
    cont: Optional[Cont] = None
    type: Optional[Type] = None
    seq: int = 0
    param: int = 0
    payload: bytes = b""

    # ---------------------------------------------------------------- checks

    def __post_init__(self) -> None:
        if (self.cont is None) == (self.type is None):
            raise PduError("set exactly one of cont (short) or type (long)")
        if not 0 <= self.lid <= 3:
            raise PduError(f"LID {self.lid} out of range")
        if self.cont is not None:
            if not 0 <= self.seq <= 7:
                raise PduError(f"short-header SEQ {self.seq} out of range")
            if self.cont is Cont.SOLE and self.seq != 0:
                raise PduError("SOLE requires SEQ = 0 (Section 4.2.1)")
        else:
            if not 0 <= self.seq <= 15:
                raise PduError(f"long-header SEQ {self.seq} out of range")
            if not 0 <= self.param <= 15:
                raise PduError(f"PARAM {self.param} out of range")
            if self.type is Type.RESERVED:
                raise PduError("TYPE 0 MUST NOT be sent (Section 4.2.3)")
            if self.type in CONT_FOR_COMPRESSED and self.seq > 7:
                raise PduError("compressed-data SEQ 8-15 MUST NOT be used")

    @property
    def is_short(self) -> bool:
        return self.cont is not None

    @property
    def fcs_width(self) -> int:
        """Octets of frame check sequence this PDU carries when the profile
        requires one.  Section 5.5."""
        return 1 if (self.type in NARROW_FCS_TYPES) else 2

    @property
    def effective_cont(self) -> Cont:
        """The continuation code, whether carried in a short or long header."""
        if self.cont is not None:
            return self.cont
        return CONT_FOR_COMPRESSED.get(self.type, Cont.SOLE)

    @property
    def is_data(self) -> bool:
        return self.is_short or self.type in CONT_FOR_COMPRESSED

    @property
    def rule_id(self) -> Optional[int]:
        """The compression rule identifier, or None if uncompressed."""
        return self.param if self.type in CONT_FOR_COMPRESSED else None

    # ----------------------------------------------------------------- codec

    def header(self) -> bytes:
        if self.is_short:
            return bytes([(int(self.cont) << 5) | (self.lid << 3) | self.seq])
        return bytes([
            0x80 | (int(self.type) << 2) | self.lid,
            (self.seq << 4) | self.param,
        ])

    def encode(self, fcs: FcsMode = FcsMode.REQUIRED) -> bytes:
        """Serialize to the octet string a mapping transmits."""
        body = self.header() + self.payload
        if fcs is FcsMode.OMITTED:
            return body
        if self.fcs_width == 1:
            return body + bytes([crc8_autosar(body)])
        return body + crc16_ccitt(body).to_bytes(2, "big")

    @classmethod
    def decode(cls, data: bytes, fcs: FcsMode = FcsMode.REQUIRED) -> "Pdu":
        """Parse an octet string, verifying the frame check sequence.

        Raises PduError on a malformed PDU or a failed check.  A caller MUST
        discard the PDU on any exception and MUST NOT respond to it
        (Section 4.3).
        """
        if not data:
            raise PduError("empty PDU")
        long_header = bool(data[0] & 0x80)
        hlen = 2 if long_header else 1
        if len(data) < hlen:
            raise PduError("truncated header")

        if long_header:
            t = (data[0] >> 2) & 0x1F
            try:
                ptype = Type(t)
            except ValueError:
                # Section 4.2.3: discard unknown types silently, without
                # treating them as an error for link maintenance.
                raise PduError(f"unassigned TYPE {t}") from None
            narrow = ptype in NARROW_FCS_TYPES
        else:
            ptype = None
            narrow = False

        if fcs is FcsMode.OMITTED:
            body, trailer = data, b""
        else:
            w = 1 if narrow else 2
            if len(data) < hlen + w:
                raise PduError("truncated frame check sequence")
            body, trailer = data[:-w], data[-w:]
            if w == 1:
                if crc8_autosar(body) != trailer[0]:
                    raise PduError("CRC-8 mismatch")
            else:
                if crc16_ccitt(body) != int.from_bytes(trailer, "big"):
                    raise PduError("CRC-16 mismatch")

        if long_header:
            return cls(lid=data[0] & 0x03, type=ptype,
                       seq=(data[1] >> 4) & 0x0F, param=data[1] & 0x0F,
                       payload=body[2:])
        pdu = cls(lid=(data[0] >> 3) & 0x03, cont=Cont((data[0] >> 5) & 0x03),
                  seq=data[0] & 0x07, payload=body[1:])
        # Section 4.2.1: a SOLE or FIRST payload must announce its IP version.
        if pdu.cont in (Cont.SOLE, Cont.FIRST):
            if not pdu.payload:
                raise PduError("SOLE/FIRST with no payload")
            version = pdu.payload[0] >> 4
            if version not in (4, 6):
                raise PduError(f"first payload nibble {version} is not 4 or 6")
        return pdu

    def airtime_octets(self, fcs: FcsMode = FcsMode.REQUIRED) -> int:
        """Octets on the wire, for the timer calculations of Section 5.12."""
        return len(self.encode(fcs))

    def __repr__(self) -> str:
        if self.is_short:
            tag = f"{self.cont.name} seq={self.seq}"
        else:
            tag = f"{self.type.name} seq={self.seq} param={self.param}"
        return f"<Pdu lid={self.lid} {tag} payload={len(self.payload)}o>"


# -------------------------------------------------------------------------
# Constructors for the control PDUs
# -------------------------------------------------------------------------

def hello(lid: int, callsign: str, mtu: int, profile: int,
          ack: bool = False) -> Pdu:
    """HELLO or HELLO-ACK.  Section 5.8.

    Payload: PROPLID (4 bits) | CALLLEN (4 bits) | call sign | MTU (16 bits).
    """
    call = callsign.upper().encode("ascii")
    if not 1 <= len(call) <= 15:
        raise PduError("call sign must be 1 to 15 octets")
    if not 0 <= mtu <= 0xFFFF:
        raise PduError("MTU out of range")
    body = bytes([(lid << 4) | len(call)]) + call + mtu.to_bytes(2, "big")
    return Pdu(lid=lid, type=Type.HELLO_ACK if ack else Type.HELLO,
               param=profile, payload=body)


def parse_hello(pdu: Pdu) -> tuple[int, str, int]:
    """-> (proposed LID, call sign, MTU)."""
    if pdu.type not in (Type.HELLO, Type.HELLO_ACK):
        raise PduError("not a HELLO")
    if len(pdu.payload) < 4:
        raise PduError("HELLO too short")
    proplid = pdu.payload[0] >> 4
    calllen = pdu.payload[0] & 0x0F
    if calllen == 0 or len(pdu.payload) != 1 + calllen + 2:
        raise PduError("HELLO length inconsistent with CALLLEN")
    call = pdu.payload[1:1 + calllen].decode("ascii", "replace")
    mtu = int.from_bytes(pdu.payload[1 + calllen:], "big")
    return proplid, call, mtu


def beacon(callsign: str, grid: str, capability: int = 0) -> Pdu:
    """BEACON, always on LID 0.  Section 5.7."""
    call = callsign.upper().encode("ascii")
    g = grid.upper().encode("ascii")
    if len(g) not in (4, 6):
        raise PduError("Maidenhead locator must be 4 or 6 characters")
    if not 1 <= len(call) <= 15:
        raise PduError("call sign must be 1 to 15 octets")
    return Pdu(lid=0, type=Type.BEACON, param=capability,
               payload=bytes([len(call)]) + call + g)


def parse_beacon(pdu: Pdu) -> tuple[str, str, int]:
    """-> (call sign, grid, capability bitmap)."""
    if pdu.type is not Type.BEACON:
        raise PduError("not a BEACON")
    if len(pdu.payload) < 6:
        raise PduError("BEACON too short")
    calllen = pdu.payload[0]
    g = pdu.payload[1 + calllen:]
    if calllen == 0 or len(g) not in (4, 6):
        raise PduError("BEACON length inconsistent")
    return (pdu.payload[1:1 + calllen].decode("ascii", "replace"),
            g.decode("ascii", "replace"), pdu.param)


def station_id(callsign: str, lid: int = 0) -> Pdu:
    """ID.  Section 9.2."""
    return Pdu(lid=lid, type=Type.ID, payload=callsign.upper().encode("ascii"))


def ack(lid: int, received: int) -> Pdu:
    """ACK with a one-octet selective bitmap, bit 0 = fragment 0.  Section 5.13."""
    if not 0 <= received <= 0xFF:
        raise PduError("bitmap must be one octet")
    return Pdu(lid=lid, type=Type.ACK, payload=bytes([received]))


def nak(lid: int, wanted: int) -> Pdu:
    """NAK requesting the fragments set in *wanted*.  Section 5.13."""
    if not 0 <= wanted <= 0xFF:
        raise PduError("bitmap must be one octet")
    return Pdu(lid=lid, type=Type.NAK, payload=bytes([wanted]))


def abort(lid: int, reason: int = 0) -> Pdu:
    """ABORT.  Section 5.15.  Reasons: 1 admin, 2 profile, 3 MTU, 4 LID
    conflict, 5 traffic policy."""
    return Pdu(lid=lid, type=Type.ABORT, param=reason)


def echo(lid: int, data: bytes = b"") -> Pdu:
    if len(data) > 8:
        raise PduError("ECHO payload is at most 8 octets")
    return Pdu(lid=lid, type=Type.ECHO, payload=data)


def echo_reply(lid: int, data: bytes = b"") -> Pdu:
    if len(data) > 8:
        raise PduError("ECHO-REPLY payload is at most 8 octets")
    return Pdu(lid=lid, type=Type.ECHO_REPLY, payload=data)


def mapping(lid: int, prefixes: list[tuple[int, int, bytes]]) -> Pdu:
    """MAP.  Section 5.10.  Entries are (AF, prefix length, prefix octets),
    each entry being AF (4 bits) | PLEN (8 bits) | ceil(PLEN/8) octets."""
    from .bits import BitWriter
    if not 1 <= len(prefixes) <= 15:
        raise PduError("MAP carries 1 to 15 entries")
    w = BitWriter()
    for af, plen, raw in prefixes:
        if af not in (4, 6):
            raise PduError("AF must be 4 or 6")
        want = -(-plen // 8)
        if len(raw) != want:
            raise PduError(f"prefix /{plen} needs {want} octets, got {len(raw)}")
        w.add(af, 4).add(plen, 8).add_octets(raw)
    return Pdu(lid=lid, type=Type.MAP, param=len(prefixes), payload=w.octets())


def parse_mapping(pdu: Pdu) -> list[tuple[int, int, bytes]]:
    from .bits import BitReader
    if pdu.type is not Type.MAP:
        raise PduError("not a MAP")
    r = BitReader(pdu.payload)
    out = []
    for _ in range(pdu.param):
        af = r.read(4)
        plen = r.read(8)
        if af not in (4, 6):
            raise PduError("AF must be 4 or 6")
        if plen > (32 if af == 4 else 128):
            raise PduError(f"prefix length {plen} invalid for AF {af}")
        out.append((af, plen, r.read_octets(-(-plen // 8))))
    if any(b for b in r.rest()):
        raise PduError("MAP padding must be zero")
    return out
