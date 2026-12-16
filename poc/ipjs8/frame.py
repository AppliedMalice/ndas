"""The J-NATIVE frame and its check.

draft-pesce-ndas-js8-00, "Frame Types and the Payload Available to NDAS" and
"J-NATIVE".

A JS8 frame carries 75 information bits -- a 72-bit message field and a
three-bit transmission-type field -- followed by a 12-bit check, 87 bits in
all, which the LDPC(174,87) code then protects.  This module is the layer
between the burst frames of ``ipjs8.burst`` and that code: it builds and
checks the 87-bit codeword, and leaves the LDPC code and the waveform to a
modem.

The check is an augmented CRC with generator polynomial 0xC06, computed over
the 75 information bits followed by zero bits to eleven octets, and
exclusive-ORed with a constant (function CRC12 in the JS8Call source,
JS8.cpp).  JS8Call uses 42.  A J-NATIVE frame uses JS8-NDAS-MASK, 0x5A5
(1445), so an unmodified JS8Call finds the check fails and discards the
frame silently; a J-NATIVE receiver tests both constants.  The value is fixed
by the draft; it stays configurable here for experiments, but never 42.

In a J-NATIVE frame the 72 bits of the message field are the burst frame.
The three transmission-type bits are information bits 72, 73 and 74, where
JS8Call puts the low three bits of its frame type, most significant first
(JS8::encode in JS8.cpp).  In the frame bearing E they carry the length of
the final segment minus one; in every other frame they are zero (see
``ipjs8.burst``).
"""

from __future__ import annotations

from typing import Optional, Tuple

from .burst import FRAME_PAYLOAD_OCTETS

INFO_BITS = 75
MESSAGE_BITS = 72
TTYPE_BITS = 3
CHECK_BITS = 12
CODEWORD_BITS = INFO_BITS + CHECK_BITS       # 87
CRC_POLY = 0xC06
CRC_OCTETS = 11
#: The constant JS8Call exclusive-ORs its check with.
JS8_CONSTANT = 42
#: JS8-NDAS-MASK, "Frame Types and the Payload Available to NDAS".
JS8_NDAS_MASK = 0x5A5

#: Results of :func:`classify`.
JS8 = "js8"          # an ordinary JS8 frame
NDAS = "ndas"        # a J-NATIVE NDAS frame


class FrameError(ValueError):
    pass


def check_mask(mask: Optional[int] = JS8_NDAS_MASK) -> int:
    """Validate a configured JS8-NDAS-MASK and return it; None means the
    value the draft assigns."""
    if mask is None:
        mask = JS8_NDAS_MASK
    if not isinstance(mask, int) or not 0 <= mask < (1 << CHECK_BITS):
        raise FrameError(f"JS8-NDAS-MASK {mask!r} is not a 12-bit value")
    if mask == JS8_CONSTANT:
        raise FrameError("JS8-NDAS-MASK MUST NOT be 42, the constant ordinary "
                         "JS8 frames use")
    return mask


def crc12(info: int) -> int:
    """The augmented CRC-12 (polynomial 0xC06) of 75 information bits padded
    with zero bits to eleven octets, before the exclusive-OR."""
    if not 0 <= info < (1 << INFO_BITS):
        raise FrameError("information field is 75 bits")
    data = info << (CRC_OCTETS * 8 - INFO_BITS)
    rem = 0
    for i in range(CRC_OCTETS * 8 - 1, -1, -1):
        top = rem & 0x800
        rem = ((rem << 1) | ((data >> i) & 1)) & 0xFFF
        if top:
            rem ^= CRC_POLY
    return rem


def check(info: int, constant: int) -> int:
    """The 12-bit check as transmitted."""
    return crc12(info) ^ constant


def encode_info(info: int, constant: int = JS8_CONSTANT) -> int:
    """75 information bits to the 87-bit codeword, check appended."""
    return (info << CHECK_BITS) | check(info, constant)


def encode(payload: bytes, mask: int = JS8_NDAS_MASK, ttype: int = 0) -> int:
    """A nine-octet burst frame and its three transmission-type bits to an
    87-bit J-NATIVE codeword."""
    mask = check_mask(mask)
    if len(payload) != FRAME_PAYLOAD_OCTETS:
        raise FrameError(f"frame payload is {len(payload)} octets, expected "
                         f"{FRAME_PAYLOAD_OCTETS}")
    if not 0 <= ttype < (1 << TTYPE_BITS):
        raise FrameError("transmission-type field is three bits")
    info = (int.from_bytes(payload, "big") << TTYPE_BITS) | ttype
    return encode_info(info, mask)


def classify(codeword: int, mask: int = JS8_NDAS_MASK
             ) -> Tuple[Optional[str], int]:
    """Test a decoded codeword against both constants.

    Returns (JS8, info) for an ordinary JS8 frame, (NDAS, info) for a J-NATIVE
    frame, and (None, info) if neither check matches.
    """
    mask = check_mask(mask)
    if not 0 <= codeword < (1 << CODEWORD_BITS):
        raise FrameError("codeword is 87 bits")
    info, chk = codeword >> CHECK_BITS, codeword & 0xFFF
    c = crc12(info)
    if chk == c ^ JS8_CONSTANT:
        return JS8, info
    if chk == c ^ mask:
        return NDAS, info
    return None, info


def payload_of(info: int) -> bytes:
    """The nine-octet burst frame in a J-NATIVE information field."""
    return (info >> TTYPE_BITS).to_bytes(FRAME_PAYLOAD_OCTETS, "big")


def ttype_of(info: int) -> int:
    """The three transmission-type bits of an information field, as an
    integer whose most significant bit is information bit 72."""
    return info & ((1 << TTYPE_BITS) - 1)


def decode(codeword: int, mask: int = JS8_NDAS_MASK
           ) -> Optional[Tuple[bytes, int]]:
    """(burst frame, transmission-type bits) of a J-NATIVE codeword, or None
    if it is not one."""
    kind, info = classify(codeword, mask)
    return (payload_of(info), ttype_of(info)) if kind == NDAS else None
