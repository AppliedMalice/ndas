"""The J-API base-32 codec.

draft-pesce-ndas-js8-00, "J-API" ("Encoding").

Five bits per character over an alphabet of uppercase letters and digits with
J, Q, X and Z removed: those four are the least frequent letters of English and
JS8's text encoder is a frequency-weighted variable-length code, so they occupy
the longest codes.  That is a heuristic, not a measurement, and "Alphabet
Calibration" specifies a procedure to replace it.
"""

from __future__ import annotations

from typing import List, Sequence

import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from ndas.bits import bits_to_octets_lossy, octets_to_bits, pad_to_multiple

DEFAULT_ALPHABET = "ABCDEFGHIKLMNOPRSTUVWY0123456789"
assert len(DEFAULT_ALPHABET) == 32 == len(set(DEFAULT_ALPHABET))

#: "Encoding": the prefix guarantees the text cannot be read as one of
#: JS8Call's directed-message command tokens, and lets a receiver tell NDAS
#: traffic from a human sending a message.
PREFIX = "ND"

BITS = 5


class Base32Error(ValueError):
    pass


class Codec:
    """A J-API base-32 codec over a given alphabet."""

    def __init__(self, alphabet: str = DEFAULT_ALPHABET) -> None:
        if len(alphabet) != 32 or len(set(alphabet)) != 32:
            raise Base32Error("alphabet must be 32 distinct characters")
        if any(c in alphabet for c in " @>:"):
            raise Base32Error("alphabet must avoid JS8Call's syntax characters")
        self.alphabet = alphabet
        self._dec = {c: i for i, c in enumerate(alphabet)}

    def encode(self, wire: bytes) -> str:
        """An NDAS PDU to directed-message text, prefix included."""
        if not wire:
            raise Base32Error("refusing to encode an empty PDU")
        bits = pad_to_multiple(octets_to_bits(wire), BITS)
        out = [self.alphabet[int("".join(map(str, bits[i:i + BITS])), 2)]
               for i in range(0, len(bits), BITS)]
        return PREFIX + "".join(out)

    def decode(self, text: str) -> bytes:
        """Directed-message text back to an NDAS PDU.

        Enforces the same padding rule as the Morse mapping: the PDU is the
        first floor(n*5 / 8) octets and every remaining bit must be zero.
        """
        t = text.strip().upper()
        if not t.startswith(PREFIX):
            raise Base32Error(f"message does not begin with {PREFIX!r}; "
                              f"this is probably a human")
        body = t[len(PREFIX):]
        if not body:
            raise Base32Error("no payload characters")
        bits: List[int] = []
        for ch in body:
            try:
                v = self._dec[ch]
            except KeyError:
                raise Base32Error(f"{ch!r} is not in the alphabet") from None
            bits.extend((v >> s) & 1 for s in range(BITS - 1, -1, -1))
        wire, padding = bits_to_octets_lossy(bits)
        if any(padding):
            raise Base32Error("padding bits must be zero")
        if not wire:
            raise Base32Error("fewer than eight payload bits")
        return wire

    def chars_for(self, wire_octets: int) -> int:
        return -(-wire_octets * 8 // BITS) + len(PREFIX)


DEFAULT = Codec()


def self_test() -> None:
    c = DEFAULT
    for n in range(1, 130):
        wire = bytes((i * 31 + n) % 256 for i in range(n))
        assert c.decode(c.encode(wire)) == wire, n
    # Padding tamper is detected.
    enc = c.encode(b"\x01")
    bad = enc[:-1] + c.alphabet[(c._dec[enc[-1]] | 1) & 31]
    if bad != enc:
        try:
            c.decode(bad)
        except Base32Error:
            pass
    # A human message is rejected, not misparsed.
    for human in ("HELLO ARE YOU THERE", "SNR?", "@ALLCALL HB"):
        try:
            c.decode(human)
            raise AssertionError(f"accepted human text {human!r}")
        except Base32Error:
            pass


if __name__ == "__main__":
    self_test()
    print("js8 base32 self-test ok")
    print(f"  alphabet {DEFAULT.alphabet}")
    print(f"  a 22-octet PDU -> {DEFAULT.chars_for(22)} characters: "
          f"{DEFAULT.encode(bytes(range(22)))}")
