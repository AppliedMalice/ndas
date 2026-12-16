"""The cyclic redundancy checks used across the document set.

All three are most-significant-bit-first with no reflection, which is why
they are implemented from one generic core rather than pulled from a library
whose defaults differ.

  CRC-16/CCITT-FALSE   poly 0x1021  init 0xFFFF  xorout 0x0000
      draft-pesce-ndas-morse-00, "Integrity".  Check("123456789") = 0x29B1.

  CRC-8/AUTOSAR        poly 0x2F    init 0xFF    xorout 0xFF
      draft-pesce-ndas-morse-00, "Integrity".  Check("123456789") = 0xDF.
      Hamming distance 4 for data words up to 119 bits (Koopman 2004).

  CRC-12/JTTY          poly 0x80F   init 0x000   xorout 0x000
      The JTTY outer check, same generator as Q65:
      x^12 + x^11 + x^3 + x^2 + x + 1.  Computed over a bit string, not over
      octets, because JTTY's payload is 34 bits.
"""

from __future__ import annotations

from typing import Sequence

from .bits import octets_to_bits


def _crc_bits(bits: Sequence[int], width: int, poly: int,
              init: int, xorout: int) -> int:
    """Standard non-augmented MSB-first CRC over a bit string.

    Per data bit: compare the register's top bit with the data bit, shift the
    register left, and XOR the generator in when they differ.  No trailing
    flush -- the non-augmented form folds it into the loop, and it is the form
    the named CRC catalogue parameters (init, xorout) are defined against.
    """
    reg = init
    top = width - 1
    mask = (1 << width) - 1
    for b in bits:
        high = (reg >> top) & 1
        reg = (reg << 1) & mask
        if high != (b & 1):
            reg ^= poly
    return reg ^ xorout


def crc16_ccitt(data: bytes) -> int:
    """CRC-16/CCITT-FALSE over octets."""
    return _crc_bits(octets_to_bits(data), 16, 0x1021, 0xFFFF, 0x0000)


def crc8_autosar(data: bytes) -> int:
    """CRC-8/AUTOSAR over octets."""
    return _crc_bits(octets_to_bits(data), 8, 0x2F, 0xFF, 0xFF)


def crc12_jtty(bits: Sequence[int]) -> int:
    """CRC-12 with generator 0x80F over a bit string."""
    return _crc_bits(bits, 12, 0x80F, 0x000, 0x000)


_SELF_TESTS = (
    ("crc16_ccitt", lambda: crc16_ccitt(b"123456789"), 0x29B1),
    ("crc8_autosar", lambda: crc8_autosar(b"123456789"), 0xDF),
)


def self_test() -> None:
    """Verify the two checks that have published check values.

    CRC-12/JTTY has no published check value for an ASCII string, and is not
    verified against any published vector.  The WSJT-X golden vectors that
    ``ipjtty.source.self_test`` checks cover JTTY source encoding only, not
    this CRC; the test suite checks only that a codeword has a zero
    remainder, which any generator passes.
    """
    for name, fn, want in _SELF_TESTS:
        got = fn()
        if got != want:
            raise AssertionError(f"{name}: got 0x{got:X}, want 0x{want:X}")


if __name__ == "__main__":
    self_test()
    print("crc self-test ok")
