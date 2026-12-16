"""NDAS Protocol Data Units.

draft-pesce-ndas-morse-00, "PDU Format", "PDU Types" and "Integrity".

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
    """Long-header PDU type.  draft-pesce-ndas-morse-00, "PDU Types"."""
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


#: The only IP version this document set carries ("Scope and Non-Goals").
IP_VERSION = 4

#: Types that use the 8-bit frame check sequence.  "Integrity".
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
    """Whether a mapping's profile carries the NDAS frame check sequence.

    Morse MUST carry it, having no check of its own.  JTTY also carries it,
    because JTTY does not mark the start of a transmission and the loss of a
    first frame is otherwise undetectable.  JS8's default profiles omit it,
    relying on the CRC-12 beneath each JS8 frame's forward error correction.
    """
    REQUIRED = "required"
    OMITTED = "omitted"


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
                raise PduError("SOLE requires SEQ = 0 (\"Short Header\")")
        else:
            if not 0 <= self.seq <= 15:
                raise PduError(f"long-header SEQ {self.seq} out of range")
            if not 0 <= self.param <= 15:
                raise PduError(f"PARAM {self.param} out of range")
            if self.type is Type.RESERVED:
                raise PduError("TYPE 0 MUST NOT be sent (\"PDU Types\")")
            if self.type in CONT_FOR_COMPRESSED and self.seq > 7:
                raise PduError("compressed-data SEQ 8-15 MUST NOT be used")

    @property
    def is_short(self) -> bool:
        return self.cont is not None

    @property
    def fcs_width(self) -> int:
        """Octets of frame check sequence this PDU carries when the profile
        requires one.  "Integrity"."""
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
        ("Integrity").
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
                # "PDU Types": discard unknown types silently, without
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
        # "Short Header": a SOLE or FIRST payload begins with the IP version,
        # and a receiver MUST discard one whose first nibble is not 4.
        if pdu.cont in (Cont.SOLE, Cont.FIRST):
            if not pdu.payload:
                raise PduError("SOLE/FIRST with no payload")
            version = pdu.payload[0] >> 4
            if version != IP_VERSION:
                raise PduError(f"first payload nibble {version} is not 4")
        return pdu

    def airtime_octets(self, fcs: FcsMode = FcsMode.REQUIRED) -> int:
        """Octets on the wire, for the timer calculations of "Timers"."""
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

#: "MTU": a station MUST NOT advertise an MTU below the 68 octets RFC 791
#: requires every link to carry.
MIN_MTU = 68


def lid_bitmap(lids) -> int:
    """The PROPLID bitmap of a HELLO offering *lids*: bit weight 0b0001 is
    LID 1, 0b0010 LID 2, 0b0100 LID 3; 0b1000 MUST be 0."""
    out = 0
    for lid in lids:
        if lid not in (1, 2, 3):
            raise PduError(f"LID {lid} cannot be offered")
        out |= 1 << (lid - 1)
    return out


def bitmap_lids(bitmap: int) -> frozenset:
    """The LIDs a HELLO's PROPLID bitmap offers."""
    return frozenset(lid for lid in (1, 2, 3) if bitmap & (1 << (lid - 1)))


def hello(proplid: int, callsign: str, mtu: int, profile: int,
          ack: bool = False, header_lid: Optional[int] = None) -> Pdu:
    """HELLO or HELLO-ACK.  "Link Establishment and Link Identifiers".

    Payload: PROPLID (4 bits) | CALLLEN (4 bits) | call sign | MTU (16 bits).

    In HELLO, *proplid* is the bitmap of the LIDs the initiator can use
    (:func:`lid_bitmap`), and the header carries LID 0.  In HELLO-ACK it is
    the LID the responder chose, 1 to 3, which the header also carries.
    *header_lid* overrides the header's LID; a receiver takes the link's LID
    from PROPLID, never from the header.
    """
    call = callsign.upper().encode("ascii")
    if not 1 <= len(call) <= 15:
        raise PduError("call sign must be 1 to 15 octets")
    if ack and not 1 <= proplid <= 3:
        raise PduError("HELLO-ACK PROPLID must be a LID, 1 to 3")
    if not ack and not 1 <= proplid <= 0b0111:
        raise PduError("HELLO PROPLID must be a non-empty bitmap of LIDs "
                       "1 to 3, with bit 0b1000 clear")
    if not MIN_MTU <= mtu <= 0xFFFF:
        raise PduError(f"MTU {mtu} out of range; at least {MIN_MTU}")
    body = bytes([(proplid << 4) | len(call)]) + call + mtu.to_bytes(2, "big")
    if header_lid is None:
        header_lid = proplid if ack else 0
    return Pdu(lid=header_lid,
               type=Type.HELLO_ACK if ack else Type.HELLO,
               param=profile, payload=body)


def parse_hello(pdu: Pdu) -> tuple[int, str, int]:
    """-> (PROPLID, call sign, MTU).  PROPLID is a bitmap in HELLO and a
    LID in HELLO-ACK."""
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
    """BEACON, always on LID 0.  "BEACON"."""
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
    """ID.  "Station Identification".  The Morse mapping sends it in
    profile 0 (M-HEX), and it does not by itself satisfy identification on
    a Morse link; see :meth:`ipmorse.bearer.MorseBearer.identify`."""
    return Pdu(lid=lid, type=Type.ID, payload=callsign.upper().encode("ascii"))


def ack(lid: int, received: int) -> Pdu:
    """ACK with a one-octet selective bitmap, bit 0 = fragment 0.
    "Optional ARQ Profile"."""
    if not 0 <= received <= 0xFF:
        raise PduError("bitmap must be one octet")
    return Pdu(lid=lid, type=Type.ACK, payload=bytes([received]))


def nak(lid: int, wanted: int) -> Pdu:
    """NAK requesting the fragments set in *wanted*.  "Optional ARQ Profile"."""
    if not 0 <= wanted <= 0xFF:
        raise PduError("bitmap must be one octet")
    return Pdu(lid=lid, type=Type.NAK, payload=bytes([wanted]))


class Abort(enum.IntEnum):
    """ABORT reason codes, carried in PARAM.  "ABORT"."""
    UNSPECIFIED = 0
    ADMINISTRATIVE = 1
    PROFILE_NOT_SUPPORTED = 2
    MTU_UNACCEPTABLE = 3
    LID_CONFLICT = 4
    TRAFFIC_POLICY = 5


def abort(lid: int, reason: int = 0) -> Pdu:
    """ABORT.  "ABORT".  See :class:`Abort` for the reasons."""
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
    """MAP.  "IP Addressing and the MAP PDU".  Entries are (AF, prefix
    length, prefix octets), each entry being AF (4 bits) | PLEN (8 bits) |
    ceil(PLEN/8) octets.  AF is always 4: the document set carries IPv4
    only."""
    from .bits import BitWriter
    if not 1 <= len(prefixes) <= 15:
        raise PduError("MAP carries 1 to 15 entries")
    w = BitWriter()
    for af, plen, raw in prefixes:
        if af != 4:
            raise PduError("AF must be 4")
        if plen > 32:
            raise PduError(f"prefix length {plen} invalid for IPv4")
        want = -(-plen // 8)
        if len(raw) != want:
            raise PduError(f"prefix /{plen} needs {want} octets, got {len(raw)}")
        w.add(af, 4).add(plen, 8).add_octets(raw)
    return Pdu(lid=lid, type=Type.MAP, param=len(prefixes), payload=w.octets())


def parse_mapping(pdu: Pdu) -> list[tuple[int, int, bytes]]:
    """The IPv4 entries of a MAP.  An entry whose AF is not 4 MUST be
    discarded; it is skipped using its PLEN, and the others are kept."""
    from .bits import BitReader
    if pdu.type is not Type.MAP:
        raise PduError("not a MAP")
    r = BitReader(pdu.payload)
    out = []
    for _ in range(pdu.param):
        af = r.read(4)
        plen = r.read(8)
        raw = r.read_octets(-(-plen // 8))
        if af != 4:
            continue
        if plen > 32:
            raise PduError(f"prefix length {plen} invalid for IPv4")
        out.append((af, plen, raw))
    if any(b for b in r.rest()):
        raise PduError("MAP padding must be zero")
    return out


# -------------------------------------------------------------------------
# PDU length from a zero-padded octet string
# -------------------------------------------------------------------------

def _structural_length(raw: bytes, w: int) -> Optional[int]:
    """The PDU length implied by the header and payload structure, or None
    where the payload is opaque and its end cannot be found that way."""
    if raw[0] & 0x80 == 0:
        cont = Cont((raw[0] >> 5) & 0x03)
        # Only a SOLE carries a whole datagram, whose Total Length is known.
        if cont is Cont.SOLE and len(raw) >= 5 and raw[1] >> 4 == IP_VERSION:
            return 1 + int.from_bytes(raw[3:5], "big") + w
        return None
    if len(raw) < 2:
        return None
    try:
        t = Type((raw[0] >> 2) & 0x1F)
    except ValueError:
        return None
    n_payload: Optional[int] = None
    if t in (Type.KEEPALIVE, Type.ABORT):
        n_payload = 0
    elif t in (Type.ACK, Type.NAK):
        n_payload = 1
    elif t in (Type.HELLO, Type.HELLO_ACK) and len(raw) >= 3:
        n_payload = 1 + (raw[2] & 0x0F) + 2
    elif t is Type.BEACON and len(raw) >= 3:
        if w:
            return None              # an FCS octet could pass for a locator
        # The locator is 4 or 6 characters, never NUL: 6 if both of the
        # last two candidate octets are non-zero.
        base = 2 + 1 + raw[2] + 4
        n_payload = 1 + raw[2] + (6 if raw[base:base + 2].count(0) == 0
                                  and len(raw) >= base + 2 else 4)
    elif t is Type.MAP:
        bits, pos = 0, 2 * 8
        for _ in range((raw[1] & 0x0F)):
            if pos + 12 > len(raw) * 8:
                return None
            byte, off = divmod(pos + 4, 8)
            plen = ((int.from_bytes(raw[byte:byte + 3].ljust(3, b"\0"), "big")
                     >> (24 - off - 8)) & 0xFF)
            step = 12 + 8 * (-(-plen // 8))
            bits += step
            pos += step
        n_payload = -(-bits // 8)
    if n_payload is None:
        return None                  # ID, ECHO, ECHO-REPLY, compressed data
    return 2 + n_payload + w
