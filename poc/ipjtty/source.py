"""JTTY source encoding: the 34-bit frame payload.

draft-pesce-ndas-jtty-00, sections "Principle" and "T-NATIVE".

Layout, with bits numbered 1 to 34 most significant bit first:

    bit  1 ....................... 30 | 31 32 | 33   | 34
        +----------------------------+-------+------+-----+
        |  TEXT5 character field      |  i2   | rsvd | EOM |
        +----------------------------+-------+------+-----+

Note that i2, the atom type selector, sits at bits 31 and 32 -- the two LEAST
significant bits of the 32-bit source word -- not at the front.  This is
verified against the two golden vectors WSJT-X publishes in
``lib/jtty/jtty_source_encoding.txt``:

    CQ K1ABC CQ  = 0x026F78D41   (i2 = 0, a call28 action)
    TEXT5 HELLO  = 0x11395558D   (i2 = 3, five 6-bit characters)

Only the TEXT5 atom (i2 = 3) is used by this mapping.  The others are decoded
far enough to be recognized and discarded, since they are ordinary JTTY
traffic from other stations.
"""

from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from ndas.bits import bits_to_int, bits_to_octets_lossy, int_to_bits, octets_to_bits, pad_to_multiple

#: JTTY's TEXT5 alphabet.  Exactly 64 entries, so every 6-bit value is legal
#: and 30 bits per frame are carried with no escaping -- the property that
#: makes this mapping efficient (draft-pesce-ndas-jtty-00, "T-NATIVE").
TEXT5_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ +-./?!\"#$%,&*()_'=[]{}<>|:;"
assert len(TEXT5_ALPHABET) == 64 == len(set(TEXT5_ALPHABET))

TEXT5_INDEX = {c: i for i, c in enumerate(TEXT5_ALPHABET)}

#: Atom type selector values.
I2_CALL_ACTION, I2_CALL_ACTION_2, I2_STRUCT30, I2_TEXT5 = 0, 1, 2, 3

#: Payload bits carried per frame by the native profile.
NATIVE_BITS_PER_FRAME = 30
#: Maximum frames per JTTY transmission (upstream MAX_FRAMES).
MAX_FRAMES = 16
#: Width of the pad count that prefixes the PDU in the first frame.
PADOCT_BITS = 2
#: Therefore the largest NDAS PDU one transmission can carry, NDAS header and
#: frame check sequence included ("Principle").
MAX_PDU_OCTETS = (NATIVE_BITS_PER_FRAME * MAX_FRAMES - PADOCT_BITS) // 8  # 59


class SourceError(ValueError):
    """A 34-bit payload is not a valid JTTY source word."""


# ---------------------------------------------------------------- payload

def build_payload(char_field: Sequence[int], eom: bool,
                  i2: int = I2_TEXT5) -> List[int]:
    """Assemble the 34-bit payload from a 30-bit character field.

    >>> w = build_payload(text5_bits("HELLO"), eom=True)
    >>> hex(bits_to_int(w))
    '0x11395558d'
    """
    if len(char_field) != 30:
        raise SourceError(f"character field is {len(char_field)} bits, not 30")
    if not 0 <= i2 <= 3:
        raise SourceError("i2 out of range")
    return list(char_field) + int_to_bits(i2, 2) + [0] + [1 if eom else 0]


def parse_payload(payload: Sequence[int]) -> Tuple[int, List[int], bool]:
    """-> (i2, 30-bit character field, EOM).

    Applies the parts of JTTY's validity check that this mapping depends on
    (draft-pesce-ndas-jtty-00, "Interaction with JTTY's Validity Check"): the
    reserved bit must be zero and
    the payload must not be all zero.  Raises SourceError otherwise, which the
    caller treats as a frame to discard.
    """
    if len(payload) != 34:
        raise SourceError(f"payload is {len(payload)} bits, not 34")
    if payload[32] != 0:
        raise SourceError("reserved bit 33 is not zero")
    if not any(payload):
        raise SourceError("all-zero payload is the decoder's list sentinel")
    i2 = bits_to_int(payload[30:32])
    return i2, list(payload[:30]), bool(payload[33])


def check_native(payload: Sequence[int]) -> Tuple[List[int], bool]:
    """-> (30-bit character field, EOM) of a T-NATIVE frame.

    The receiver checks of draft-pesce-ndas-jtty-00, "T-NATIVE": i2 must be 3,
    the reserved bit zero, and the atom must pass JTTY's validity check.
    Raises SourceError otherwise; "Frame Contiguity" makes a frame that fails
    these checks end the transmission it would have continued.
    """
    i2, field, eom = parse_payload(payload)
    if i2 != I2_TEXT5:
        raise SourceError(f"atom type {i2}, not TEXT5; this is ordinary "
                          f"JTTY traffic")
    return field, eom


# ------------------------------------------------------------------ TEXT5

def text5_bits(text: str) -> List[int]:
    """Five characters to a 30-bit field.  Shorter input is space-padded, as
    JTTY's own decoder does."""
    if len(text) > 5:
        raise SourceError("TEXT5 carries exactly five characters")
    text = text.ljust(5)
    out: List[int] = []
    for ch in text:
        try:
            out.extend(int_to_bits(TEXT5_INDEX[ch], 6))
        except KeyError:
            raise SourceError(f"{ch!r} is not in the TEXT5 alphabet") from None
    return out


def text5_text(char_field: Sequence[int]) -> str:
    """A 30-bit field back to five characters."""
    if len(char_field) != 30:
        raise SourceError("character field must be 30 bits")
    return "".join(TEXT5_ALPHABET[bits_to_int(char_field[i:i + 6])]
                   for i in range(0, 30, 6))


# ----------------------------------------------- the native profile mapping

def avail_octets(frames: int) -> int:
    """Largest PDU carriable in *frames* frames.

    30 bits per frame less the two-bit pad count of the first frame:
    floor((30n - 2) / 8).
    """
    return (NATIVE_BITS_PER_FRAME * frames - PADOCT_BITS) // 8


def frames_for_octets(n: int) -> int:
    """Smallest frame count that carries an *n*-octet PDU."""
    if n < 1:
        raise SourceError("PDU must be at least one octet")
    return -(-(n * 8 + PADOCT_BITS) // NATIVE_BITS_PER_FRAME)


def pdu_to_frames(pdu: bytes) -> List[List[int]]:
    """Split an NDAS PDU into 34-bit frame payloads (T-NATIVE).

    draft-pesce-ndas-jtty-00, "Principle".  The bit string sent is a two-bit
    pad count followed by the PDU, zero-padded on the right to a whole number
    of 30-bit frames, with end-of-message set on the last frame only.

    The pad count is needed because 30 is larger than 8: the padding can run to
    three whole octets plus five bits, so unlike the Morse mapping the PDU
    length is not recoverable from the frame count alone.
    """
    if not pdu:
        raise SourceError("refusing to send an empty PDU")
    if len(pdu) > MAX_PDU_OCTETS:
        raise SourceError(
            f"{len(pdu)} octets exceeds the {MAX_PDU_OCTETS}-octet maximum "
            f"for one JTTY transmission")
    n = frames_for_octets(len(pdu))
    padoct = avail_octets(n) - len(pdu)
    if not 0 <= padoct <= 3:
        raise SourceError(f"internal: pad count {padoct} out of range")

    bits = int_to_bits(padoct, PADOCT_BITS) + octets_to_bits(pdu)
    bits = pad_to_multiple(bits, NATIVE_BITS_PER_FRAME)
    assert len(bits) == n * NATIVE_BITS_PER_FRAME
    groups = [bits[i:i + NATIVE_BITS_PER_FRAME]
              for i in range(0, len(bits), NATIVE_BITS_PER_FRAME)]
    return [build_payload(g, eom=(i == len(groups) - 1))
            for i, g in enumerate(groups)]


def frames_to_pdu(payloads: Sequence[Sequence[int]]) -> bytes:
    """Reassemble an NDAS PDU from consecutive 34-bit frame payloads.

    Requires the final payload to carry EOM and every earlier one not to, and
    enforces the zero-padding rule, which is what detects a frame count the
    sender did not intend.
    """
    if not payloads:
        raise SourceError("no frames")
    if len(payloads) > MAX_FRAMES:
        raise SourceError(f"{len(payloads)} frames exceeds the limit of {MAX_FRAMES}")
    bits: List[int] = []
    for i, p in enumerate(payloads):
        try:
            field, eom = check_native(p)
        except SourceError as exc:
            raise SourceError(f"frame {i}: {exc}") from None
        last = (i == len(payloads) - 1)
        if eom != last:
            raise SourceError(
                f"frame {i}: EOM is {int(eom)} but {'is' if last else 'is not'} "
                f"the final frame")
        bits.extend(field)

    padoct = bits_to_int(bits[:PADOCT_BITS])
    length = avail_octets(len(payloads)) - padoct
    if length < 1:
        raise SourceError(f"pad count {padoct} leaves no PDU")
    body = bits[PADOCT_BITS:]
    if any(body[length * 8:]):
        raise SourceError("padding bits must be zero (\"Principle\")")
    return bits_to_octets_lossy(body[:length * 8])[0]


# ------------------------------------------------------------- self-tests

GOLDEN = {
    "CQ K1ABC CQ": 0x026F78D41,
    "TEXT5 HELLO": 0x11395558D,
}


def self_test() -> None:
    # The TEXT5 golden vector, built from scratch.
    w = build_payload(text5_bits("HELLO"), eom=True, i2=I2_TEXT5)
    got = bits_to_int(w)
    if got != GOLDEN["TEXT5 HELLO"]:
        raise AssertionError(
            f"TEXT5 HELLO: got 0x{got:09X}, want 0x{GOLDEN['TEXT5 HELLO']:09X}")

    # And decoded back.
    i2, field, eom = parse_payload(w)
    assert (i2, text5_text(field), eom) == (I2_TEXT5, "HELLO", True)

    # The call-action golden vector confirms i2 sits at bits 31-32 and that
    # we correctly recognize a non-TEXT5 atom as foreign traffic.
    cq = int_to_bits(GOLDEN["CQ K1ABC CQ"], 34)
    i2, _, eom = parse_payload(cq)
    assert i2 == I2_CALL_ACTION and eom is True, (i2, eom)

    # Round trip every PDU length, including the all-zero PDU that a naive
    # mapping could not send ("Interaction with JTTY's Validity Check").
    for n in range(1, MAX_PDU_OCTETS + 1):
        for pdu in (bytes(n), bytes(range(n)), b"\xff" * n):
            frames = pdu_to_frames(pdu)
            assert len(frames) == frames_for_octets(n), (n, len(frames))
            assert frames_to_pdu(frames) == pdu, (n, pdu.hex())

    # An oversize PDU must be refused rather than truncated.
    try:
        pdu_to_frames(bytes(MAX_PDU_OCTETS + 1))
        raise AssertionError("oversize PDU was not refused")
    except SourceError:
        pass

    # Non-zero padding must be rejected.
    frames = pdu_to_frames(b"\x01")          # 2 + 8 bits + 20 pad bits
    frames[0][29] = 1
    try:
        frames_to_pdu(frames)
        raise AssertionError("non-zero padding was not rejected")
    except SourceError:
        pass


if __name__ == "__main__":
    self_test()
    print("jtty source self-test ok")
    print(f"TEXT5 alphabet: {len(TEXT5_ALPHABET)} entries, "
          f"{NATIVE_BITS_PER_FRAME} bits/frame, "
          f"max PDU {MAX_PDU_OCTETS} octets in {MAX_FRAMES} frames")
