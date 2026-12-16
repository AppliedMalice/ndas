"""T-TEXT: NDAS PDUs as JTTY free text through an unmodified WSJT-X.

draft-pesce-ndas-jtty-00, "T-TEXT".

The bit string is the two-bit pad count of "Principle" followed by the PDU,
cut into five-bit values, each sent as one character of a 32-character
alphabet of the uppercase letters and six brackets, and zero-padded to a
whole number of five-character groups, one TEXT5 atom each.  At most sixteen
groups, eighty characters: a 49-octet PDU.

The alphabet excludes digits, the space and the characters of call signs and
signal reports so that WSJT-X's packer can build no structured atom from it
("What the Transmit Packer Does to the Text").  The draft makes transmitting
in T-TEXT conditional on the pre-flight verification of "Mandatory Pre-Flight
Verification"; :func:`verify` runs it against any packer that speaks the line
protocol documented there, and ``tools/jtty_ttext_verify.py`` drives it.
"""

from __future__ import annotations

import random
from typing import Callable, Iterable, List, Sequence, Tuple

from ndas.bits import bits_to_int, bits_to_octets_lossy, int_to_bits, octets_to_bits

ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ[]{}<>"
assert len(ALPHABET) == 32 == len(set(ALPHABET))
INDEX = {c: i for i, c in enumerate(ALPHABET)}

GROUP = 5                 # characters per TEXT5 atom
MAX_GROUPS = 16
PADOCT_BITS = 2
BITS_PER_GROUP = 5 * GROUP
MAX_PDU_OCTETS = (BITS_PER_GROUP * MAX_GROUPS - PADOCT_BITS) // 8   # 49


class TextError(ValueError):
    """Decoded text that is not valid T-TEXT traffic."""


def avail_octets(groups: int) -> int:
    return (BITS_PER_GROUP * groups - PADOCT_BITS) // 8


def encode(pdu: bytes) -> str:
    """An NDAS PDU to T-TEXT, the smallest whole number of groups."""
    if not 1 <= len(pdu) <= MAX_PDU_OCTETS:
        raise TextError(f"T-TEXT carries 1 to {MAX_PDU_OCTETS} octets")
    n = -(-(len(pdu) * 8 + PADOCT_BITS) // BITS_PER_GROUP)
    padoct = avail_octets(n) - len(pdu)
    assert 0 <= padoct <= 3
    bits = int_to_bits(padoct, PADOCT_BITS) + octets_to_bits(pdu)
    bits += [0] * (n * BITS_PER_GROUP - len(bits))
    return "".join(ALPHABET[bits_to_int(bits[i:i + 5])]
                   for i in range(0, len(bits), 5))


def decode(text: str) -> bytes:
    """T-TEXT back to an NDAS PDU; TextError if it is not T-TEXT traffic,
    which the caller then surfaces to the operator."""
    if not text or len(text) % GROUP or len(text) > GROUP * MAX_GROUPS:
        raise TextError("not a whole number of 1 to 16 five-character groups")
    try:
        bits = [b for ch in text for b in int_to_bits(INDEX[ch], 5)]
    except KeyError:
        raise TextError("character outside the T-TEXT alphabet") from None
    padoct = bits_to_int(bits[:PADOCT_BITS])
    length = avail_octets(len(text) // GROUP) - padoct
    if length < 1:
        raise TextError("pad count leaves no PDU")
    body = bits[PADOCT_BITS:]
    if any(body[length * 8:]):
        raise TextError("padding bits must be zero")
    return bits_to_octets_lossy(body[:length * 8])[0]


# ------------------------------------------------- pre-flight verification
#
# A packer is a function from a list of texts to a list of results, one per
# text: (frames, atom types, unpacked text).  A packer built against the
# WSJT-X release in use packs each text exactly as the JTTY transmit path
# does, and unpacks the frames as the receive path does.

PackResult = Tuple[int, str, str]
Packer = Callable[[Sequence[str]], List[PackResult]]


def verification_groups(tokens: Iterable[str], n_random: int = 10000,
                        seed: int = 0) -> List[str]:
    """The groups "Mandatory Pre-Flight Verification" submits: *n_random*
    distinct uniformly random groups, and every group derivable from the
    *tokens* (the control-phrase and short-message token lists of the release
    in use): each alphabet-only run of a token, cut to at most five
    characters, at every offset in a group filled with each alphabet
    character."""
    rng = random.Random(seed)
    groups = set()
    while len(groups) < n_random:
        groups.add("".join(rng.choice(ALPHABET) for _ in range(GROUP)))
    for tok in tokens:
        for run in "".join(c if c in INDEX else " " for c in tok).split():
            frags = {run[i:j][:GROUP] for i in range(len(run))
                     for j in range(i + 1, len(run) + 1)}
            for frag in frags:
                for off in range(GROUP - len(frag) + 1):
                    for fill in ALPHABET:
                        groups.add(fill * off + frag
                                   + fill * (GROUP - off - len(frag)))
    return sorted(groups)


def verify(packer: Packer, groups: Sequence[str], n_messages: int = 0,
           seed: int = 0) -> List[str]:
    """Run the verification; returns the groups (or messages) that failed.

    Each group must come back exactly, with no inserted separator, case change
    or substitution, in exactly one frame of atom type 3 (TEXT5).  With
    *n_messages*, that many random whole messages of 1 to 16 groups are also
    checked.  Any failure forbids T-TEXT."""
    rng = random.Random(seed)
    cases = list(groups)
    for _ in range(n_messages):
        cases.append("".join(rng.choice(groups)
                             for _ in range(rng.randint(1, MAX_GROUPS))))
    results = packer(cases)
    if len(results) != len(cases):
        raise RuntimeError("packer returned the wrong number of results")
    return [c for c, (frames, i2s, text) in zip(cases, results)
            if not (frames == len(c) // GROUP and set(i2s) == {"3"}
                    and text == c)]
