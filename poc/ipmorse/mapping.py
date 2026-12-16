"""The Morse Symbol Encoding (MSE).

draft-pesce-ndas-morse-00, "The Morse Mapping".

A transmission is

    <CT>  P  <payload symbols>  <AR>

where <CT> marks the start, P is one hexadecimal character naming the profile,
the payload symbols carry the NDAS PDU in the profile's alphabet, and <AR>
marks the end.  No length is transmitted: the receiver infers it from the
symbol count, and the trailing padding bits must be zero.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from ndas.bits import bits_to_octets_lossy, octets_to_bits, pad_to_multiple
from ndas.pdu import FcsMode

from . import codec
from .codec import M_HEX, M_OPT16, M_OPT32, Alphabet

START = "<CT>"
END = "<AR>"
ERROR = "<HH>"


@dataclass(frozen=True)
class Profile:
    """One MSE profile.  "Framing", Table 8 (MSE profiles)."""
    id: int
    alphabet: Alphabet
    fcs: FcsMode
    note: str

    @property
    def char(self) -> str:
        """The profile character P, always drawn from M-HEX so that a receiver
        can read it without prior agreement."""
        return "0123456789ABCDEF"[self.id]


#: Profiles 0 to 2.  Values 3 to 15 are unassigned, and every MSE profile
#: carries the NDAS FCS: Morse has no integrity check of its own.
PROFILES = {
    0: Profile(0, M_HEX, FcsMode.REQUIRED, "mandatory baseline, human-copyable"),
    1: Profile(1, M_OPT16, FcsMode.REQUIRED, "default, RECOMMENDED"),
    2: Profile(2, M_OPT32, FcsMode.REQUIRED, "5 bits/symbol; see \"M-OPT32\""),
}
PROFILE_BY_CHAR = {p.char: p for p in PROFILES.values()}
DEFAULT_PROFILE = 1
#: "Station Identification": an ID PDU, if sent at all, MUST use M-HEX.
ID_PROFILE = 0


class MappingError(ValueError):
    """A transmission could not be framed or parsed."""


def encode(wire: bytes, profile_id: int = DEFAULT_PROFILE) -> str:
    """An already-serialized NDAS PDU to a transmission string.

    *wire* is the output of ``Pdu.encode(profile.fcs)``.  The return value uses
    the ``<XX>`` prosign escapes that :func:`ipmorse.codec.keying` understands.
    """
    try:
        p = PROFILES[profile_id]
    except KeyError:
        raise MappingError(f"profile {profile_id} is unassigned") from None
    if not wire:
        raise MappingError("refusing to send an empty PDU")
    return START + p.char + p.alphabet.encode_octets(wire) + END


def decode(text: str) -> Tuple[Profile, bytes]:
    """A received transmission string to (profile, wire octets).

    Enforces the padding rule of "Bit Packing, Length, and Padding": the PDU
    is the first
    floor(n*b / 8) octets and every remaining bit MUST be zero.
    """
    s = text.strip()
    if not s.startswith(START):
        raise MappingError(f"transmission does not begin with {START}")
    if not s.endswith(END):
        raise MappingError(f"transmission does not end with {END}")
    body = s[len(START):-len(END)]
    if ERROR in body:
        raise MappingError("sender aborted the transmission with <HH>")
    if not body:
        raise MappingError("empty transmission")

    pchar, payload = body[0], body[1:]
    p = PROFILE_BY_CHAR.get(pchar)
    if p is None:
        raise MappingError(f"profile character {pchar!r} is unassigned")
    if not payload:
        raise MappingError("transmission carries no payload symbols")

    bits = p.alphabet.decode_bits(payload)
    wire, padding = bits_to_octets_lossy(bits)
    if any(padding):
        raise MappingError("padding bits must be zero")
    if not wire:
        raise MappingError("fewer than eight payload bits")
    return p, wire


# --------------------------------------------------------------- estimates

def symbols_for(wire_octets: int, profile_id: int = DEFAULT_PROFILE) -> int:
    return PROFILES[profile_id].alphabet.symbols_for_octets(wire_octets)


def framing_units(profile_id: int = DEFAULT_PROFILE) -> int:
    """Dot units spent on framing: <CT>, the profile character, <AR>, and the
    two inter-character gaps between them."""
    p = PROFILES[profile_id]
    return (codec.char_units(codec.PROSIGNS["<CT>"]) + codec.CHAR_GAP
            + codec.COSTS[p.char]
            + codec.char_units(codec.PROSIGNS["<AR>"]) + codec.CHAR_GAP)


def units(text: str) -> int:
    """Dot units a transmission string occupies, counting the
    inter-character gap after its last character as the specification's
    cost model does: the sum of the costs of its characters."""
    return codec.text_units(text) + codec.CHAR_GAP


def airtime(wire_octets: int, wpm: float,
            profile_id: int = DEFAULT_PROFILE) -> float:
    """Seconds to send a PDU of *wire_octets*, including framing."""
    p = PROFILES[profile_id]
    n = symbols_for(wire_octets, profile_id)
    units = n * codec.alphabet_cost(p.alphabet.symbols) + framing_units(profile_id)
    return units * codec.unit_seconds(wpm)


def goodput(wpm: float, profile_id: int = DEFAULT_PROFILE,
            wire_octets: int = 128) -> float:
    """Payload bit/s including framing overhead, for a PDU of the given size."""
    return wire_octets * 8 / airtime(wire_octets, wpm, profile_id)


def self_test() -> None:
    from ndas.pdu import Cont, Pdu

    pdu = Pdu(lid=1, cont=Cont.SOLE, payload=bytes([0x45, 0x00, 0x00, 0x1C]))
    for pid, p in PROFILES.items():
        wire = pdu.encode(p.fcs)
        text = encode(wire, pid)
        got_p, got_wire = decode(text)
        assert got_p.id == pid and got_wire == wire, (pid, text)
        back = Pdu.decode(got_wire, p.fcs)
        assert back.payload == pdu.payload and back.lid == pdu.lid

    # A single deleted symbol must be caught, by the padding rule or the FCS.
    wire = pdu.encode(FcsMode.REQUIRED)
    text = encode(wire, 1)
    caught = 0
    for cut in range(len(START) + 1, len(text) - len(END)):
        broken = text[:cut] + text[cut + 1:]
        try:
            _, w = decode(broken)
            Pdu.decode(w, FcsMode.REQUIRED)
        except Exception:
            caught += 1
    total = len(text) - len(END) - len(START) - 1
    assert caught == total, f"only {caught}/{total} single deletions caught"

    # Every profile character must be unambiguous and in M-HEX.
    assert len(PROFILE_BY_CHAR) == len(PROFILES)
    for p in PROFILES.values():
        assert p.char in M_HEX.symbols


if __name__ == "__main__":
    self_test()
    print("morse mapping self-test ok")
    for pid, p in PROFILES.items():
        print(f"  profile {pid} (P={p.char}) {p.alphabet.name:<8s} "
              f"fcs={p.fcs.value:<8s} framing={framing_units(pid)} u  "
              f"{p.note}")
    print()
    print("  128-octet PDU, goodput including framing:")
    for wpm in (12, 20, 30):
        cells = "  ".join(f"p{pid}={goodput(wpm, pid):5.2f}" for pid in PROFILES)
        print(f"    {wpm:2d} WPM: {cells} bit/s")
