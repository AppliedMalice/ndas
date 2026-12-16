"""Big-endian bit-string helpers.

The specification numbers bit 0 as the most significant bit of an octet and
packs short fields most significant bit first, padding on the right.  Every
conversion in this module follows that convention; nothing here reverses or
reflects.
"""

from __future__ import annotations

from typing import Iterable, List, Sequence


def octets_to_bits(data: bytes) -> List[int]:
    """>>> octets_to_bits(b'\\x81')
    [1, 0, 0, 0, 0, 0, 0, 1]
    """
    return [(b >> s) & 1 for b in data for s in range(7, -1, -1)]


def bits_to_octets(bits: Sequence[int]) -> bytes:
    """Pack bits into octets.  The length MUST be a multiple of eight; use
    :func:`bits_to_octets_lossy` where padding is expected."""
    if len(bits) % 8:
        raise ValueError(f"{len(bits)} bits is not a whole number of octets")
    out = bytearray()
    for i in range(0, len(bits), 8):
        v = 0
        for b in bits[i:i + 8]:
            v = (v << 1) | (b & 1)
        out.append(v)
    return bytes(out)


def bits_to_octets_lossy(bits: Sequence[int]) -> tuple[bytes, List[int]]:
    """Split a bit string into whole octets and the trailing padding bits.

    This implements the length-inference rule shared by the Morse mapping
    (draft-pesce-ndas-morse-00, "Bit Packing, Length, and Padding") and the
    JTTY mapping (draft-pesce-ndas-jtty-00, "Principle"): the PDU is the first
    floor(n/8) octets and the remainder is padding that must be zero.
    """
    whole = (len(bits) // 8) * 8
    return bits_to_octets(bits[:whole]), list(bits[whole:])


def int_to_bits(value: int, width: int) -> List[int]:
    """Most significant bit first.  Raises if *value* does not fit."""
    if value < 0 or value >= (1 << width):
        raise ValueError(f"{value} does not fit in {width} bits")
    return [(value >> s) & 1 for s in range(width - 1, -1, -1)]


def bits_to_int(bits: Sequence[int]) -> int:
    v = 0
    for b in bits:
        v = (v << 1) | (b & 1)
    return v


def pad_to_multiple(bits: Sequence[int], multiple: int) -> List[int]:
    """Zero-pad on the right to a whole multiple of *multiple* bits."""
    bits = list(bits)
    bits += [0] * ((-len(bits)) % multiple)
    return bits


def chunk(bits: Sequence[int], width: int) -> List[List[int]]:
    """Split into fixed-width groups.  The length must divide evenly."""
    if len(bits) % width:
        raise ValueError(f"{len(bits)} bits is not a multiple of {width}")
    return [list(bits[i:i + width]) for i in range(0, len(bits), width)]


class BitWriter:
    """Accumulates fields of arbitrary width, most significant bit first.

    Used by the compression rules, where residues of odd widths are
    concatenated with no inter-field padding.
    """

    __slots__ = ("bits",)

    def __init__(self) -> None:
        self.bits: List[int] = []

    def add(self, value: int, width: int) -> "BitWriter":
        self.bits.extend(int_to_bits(value, width))
        return self

    def add_bits(self, bits: Iterable[int]) -> "BitWriter":
        self.bits.extend(int(b) & 1 for b in bits)
        return self

    def add_octets(self, data: bytes) -> "BitWriter":
        self.bits.extend(octets_to_bits(data))
        return self

    def octets(self) -> bytes:
        """Zero-pad on the right and return octets."""
        return bits_to_octets(pad_to_multiple(self.bits, 8))

    def __len__(self) -> int:
        return len(self.bits)


class BitReader:
    """Reads fields of arbitrary width, most significant bit first."""

    __slots__ = ("bits", "pos")

    def __init__(self, source) -> None:
        self.bits = octets_to_bits(source) if isinstance(source, (bytes, bytearray)) \
            else list(source)
        self.pos = 0

    def read(self, width: int) -> int:
        if self.pos + width > len(self.bits):
            raise ValueError("bit reader underrun")
        v = bits_to_int(self.bits[self.pos:self.pos + width])
        self.pos += width
        return v

    def read_bits(self, width: int) -> List[int]:
        if self.pos + width > len(self.bits):
            raise ValueError("bit reader underrun")
        out = self.bits[self.pos:self.pos + width]
        self.pos += width
        return out

    def read_octets(self, n: int) -> bytes:
        return bits_to_octets(self.read_bits(n * 8))

    @property
    def remaining(self) -> int:
        return len(self.bits) - self.pos

    def rest(self) -> List[int]:
        out = self.bits[self.pos:]
        self.pos = len(self.bits)
        return out
