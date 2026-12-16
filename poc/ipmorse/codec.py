"""International Morse code tables, timing, and cost-optimal data alphabets.

Reference: ITU-R Recommendation M.1677-1 (10/2009), "International Morse code".

Timing model (all durations in *dot units*, abbreviated "u"):

    dot (dit)                   1 u
    dash (dah)                  3 u
    gap between elements        1 u   (inside a character)
    gap between characters      3 u
    gap between words           7 u

One dot unit lasts 1200 / WPM milliseconds, where WPM is calibrated on the
reference word "PARIS" plus its trailing word gap, which is exactly 50 u.

This module is intentionally free of third-party dependencies so that the
protocol layers of the Proof of Concept remain testable on a bare Python
install.  Only the modem (``ipmorse.modem``) needs numpy.
"""

from __future__ import annotations

# --------------------------------------------------------------------------
# ITU-R M.1677-1 code tables
# --------------------------------------------------------------------------

#: Letters, section 1.1.1 of ITU-R M.1677-1.
LETTERS = {
    "A": ".-",    "B": "-...",  "C": "-.-.",  "D": "-..",   "E": ".",
    "F": "..-.",  "G": "--.",   "H": "....",  "I": "..",    "J": ".---",
    "K": "-.-",   "L": ".-..",  "M": "--",    "N": "-.",    "O": "---",
    "P": ".--.",  "Q": "--.-",  "R": ".-.",   "S": "...",   "T": "-",
    "U": "..-",   "V": "...-",  "W": ".--",   "X": "-..-",  "Y": "-.--",
    "Z": "--..",
}

#: Figures, section 1.1.2.
DIGITS = {
    "0": "-----", "1": ".----", "2": "..---", "3": "...--", "4": "....-",
    "5": ".....", "6": "-....", "7": "--...", "8": "---..", "9": "----.",
}

#: Punctuation and miscellaneous signs, section 1.1.3.
PUNCT = {
    ".": ".-.-.-",  ",": "--..--",  ":": "---...",  "?": "..--..",
    "'": ".----.",  "-": "-....-",  "/": "-..-.",   "(": "-.--.",
    ")": "-.--.-",  '"': ".-..-.",  "=": "-...-",   "+": ".-.-.",
    "@": ".--.-.",  "×": "-..-",
}

#: Procedure signals (prosigns) sent as one unbroken character.  Spelled here
#: with the conventional overbar notation written as ``<AB>``.
PROSIGNS = {
    "<AA>": ".-.-",     # new line
    "<AR>": ".-.-.",    # end of transmission / message
    "<AS>": ".-...",    # wait
    "<BK>": "-...-.-",  # break
    "<BT>": "-...-",    # new paragraph / separator (same as "=")
    "<CT>": "-.-.-",    # attention / start of transmission (a.k.a. <KA>)
    "<KN>": "-.--.",    # named station only (same as "(")
    "<SK>": "...-.-",   # end of contact
    "<SN>": "...-.",    # understood (a.k.a. <VE>)
    "<SOS>": "...---...",
    "<HH>": "........",  # error (eight dots)
}

#: Everything a conforming receiver is expected to be able to decode.
FULL_TABLE = {**LETTERS, **DIGITS, **PUNCT, **PROSIGNS}

_REVERSE = {v: k for k, v in FULL_TABLE.items()}
# Prefer the single-character spellings where a pattern is ambiguous
# (e.g. "-...-" is both "=" and <BT>; ".-.-." is both "+" and <AR>).
for _k, _v in {**LETTERS, **DIGITS, **PUNCT}.items():
    _REVERSE[_v] = _k


# --------------------------------------------------------------------------
# Timing
# --------------------------------------------------------------------------

DOT, DASH = 1, 3
ELEMENT_GAP, CHAR_GAP, WORD_GAP = 1, 3, 7

#: "PARIS" plus its trailing word gap, in dot units.  Fixes the WPM scale.
PARIS_UNITS = 50


def unit_seconds(wpm: float) -> float:
    """Duration of one dot unit, in seconds, at *wpm* words per minute."""
    if wpm <= 0:
        raise ValueError("wpm must be positive")
    return 1.2 / wpm


def char_units(pattern: str) -> int:
    """Dot units occupied by one Morse character, excluding the gap after it.

    >>> char_units(".")        # E
    1
    >>> char_units("-----")    # 0
    19
    """
    if not pattern:
        return 0
    total = 0
    for element in pattern:
        if element == ".":
            total += DOT
        elif element == "-":
            total += DASH
        else:
            raise ValueError(f"bad Morse element {element!r}")
    return total + (len(pattern) - 1) * ELEMENT_GAP


def symbol_cost(ch: str) -> int:
    """Total dot units to send *ch* in a stream: the character plus one
    inter-character gap.  This is the figure that matters for throughput."""
    return char_units(FULL_TABLE[ch]) + CHAR_GAP


#: Cost of every transmissible character, in dot units including the
#: trailing inter-character gap.
COSTS = {ch: symbol_cost(ch) for ch in FULL_TABLE}


# --------------------------------------------------------------------------
# Cost-optimal fixed-length data alphabets
# --------------------------------------------------------------------------

#: Characters eligible for use as data symbols.  Restricted to the letters and
#: figures: punctuation is comparatively expensive, several punctuation
#: patterns collide with prosigns, and prosigns themselves are reserved for
#: framing.
DATA_POOL = {**LETTERS, **DIGITS}


def ranked_pool() -> list[tuple[str, int]]:
    """Letters and figures ordered by ascending cost, ties broken
    alphabetically so that the ordering is reproducible across
    implementations."""
    return sorted(((ch, symbol_cost(ch)) for ch in DATA_POOL),
                  key=lambda kv: (kv[1], kv[0]))


def optimal_alphabet(size: int) -> list[str]:
    """The *size* cheapest letters/figures, in canonical (ascending-cost,
    then alphabetical) order.  Symbol value *i* is ``optimal_alphabet(n)[i]``.
    """
    pool = ranked_pool()
    if size > len(pool):
        raise ValueError(f"only {len(pool)} data symbols available")
    return [ch for ch, _ in pool[:size]]


def alphabet_cost(alphabet: list[str]) -> float:
    """Mean dot units per symbol for a uniformly distributed payload."""
    return sum(COSTS[ch] for ch in alphabet) / len(alphabet)


def bits_per_second(alphabet: list[str], wpm: float) -> float:
    """Payload throughput of *alphabet* at *wpm*, ignoring framing."""
    bits = (len(alphabet).bit_length() - 1)
    if 1 << bits != len(alphabet):
        raise ValueError("alphabet size must be a power of two")
    return bits / (alphabet_cost(alphabet) * unit_seconds(wpm))


# The three profiles specified by the IP-over-Morse document.
#: Profile M-HEX: canonical hexadecimal.  Mandatory baseline; human-readable.
ALPHABET_HEX = list("0123456789ABCDEF")
#: Profile M-OPT16: the sixteen cheapest letters/figures.  4 bits per symbol.
ALPHABET_OPT16 = optimal_alphabet(16)
#: Profile M-OPT32: the thirty-two cheapest letters/figures.  5 bits per symbol.
ALPHABET_OPT32 = optimal_alphabet(32)


class Alphabet:
    """A fixed-length binary-to-Morse mapping."""

    __slots__ = ("name", "symbols", "bits", "_encode", "_decode")

    def __init__(self, name: str, symbols: list[str]):
        n = len(symbols)
        bits = n.bit_length() - 1
        if 1 << bits != n:
            raise ValueError("alphabet size must be a power of two")
        if len(set(symbols)) != n:
            raise ValueError("alphabet contains duplicates")
        self.name = name
        self.symbols = list(symbols)
        self.bits = bits
        self._encode = {i: s for i, s in enumerate(symbols)}
        self._decode = {s: i for i, s in enumerate(symbols)}

    # -- bit packing --------------------------------------------------------

    def encode_bits(self, bits: list[int]) -> str:
        """Pack a big-endian bit list into alphabet characters.

        The bit list is zero-padded on the right to a whole number of symbols;
        the caller is responsible for carrying an explicit length so that the
        padding can be stripped.
        """
        pad = (-len(bits)) % self.bits
        bits = list(bits) + [0] * pad
        out = []
        for i in range(0, len(bits), self.bits):
            value = 0
            for b in bits[i:i + self.bits]:
                value = (value << 1) | (b & 1)
            out.append(self._encode[value])
        return "".join(out)

    def decode_bits(self, text: str) -> list[int]:
        """Unpack alphabet characters back into a big-endian bit list."""
        bits: list[int] = []
        for ch in text:
            try:
                value = self._decode[ch]
            except KeyError as exc:
                raise ValueError(f"{ch!r} is not in alphabet {self.name}") from exc
            for shift in range(self.bits - 1, -1, -1):
                bits.append((value >> shift) & 1)
        return bits

    def encode_octets(self, data: bytes) -> str:
        bits = [(byte >> shift) & 1 for byte in data for shift in range(7, -1, -1)]
        return self.encode_bits(bits)

    def decode_octets(self, text: str, length: int) -> bytes:
        bits = self.decode_bits(text)
        if len(bits) < length * 8:
            raise ValueError("not enough symbols for the stated length")
        out = bytearray()
        for i in range(length):
            byte = 0
            for b in bits[i * 8:(i + 1) * 8]:
                byte = (byte << 1) | b
            out.append(byte)
        return bytes(out)

    def symbols_for_octets(self, n: int) -> int:
        """Number of alphabet symbols needed to carry *n* octets."""
        return -(-n * 8 // self.bits)

    def __repr__(self) -> str:  # pragma: no cover
        return (f"<Alphabet {self.name} bits={self.bits} "
                f"mean={alphabet_cost(self.symbols):.4f}u>")


M_HEX = Alphabet("M-HEX", ALPHABET_HEX)
M_OPT16 = Alphabet("M-OPT16", ALPHABET_OPT16)
M_OPT32 = Alphabet("M-OPT32", ALPHABET_OPT32)

PROFILES = {a.name: a for a in (M_HEX, M_OPT16, M_OPT32)}


# --------------------------------------------------------------------------
# Character stream <-> element stream
# --------------------------------------------------------------------------

def to_pattern(text: str) -> list[str]:
    """Translate a string (with ``<XX>`` prosign escapes) to Morse patterns."""
    out: list[str] = []
    i = 0
    while i < len(text):
        if text[i] == "<":
            end = text.find(">", i)
            if end < 0:
                raise ValueError("unterminated prosign escape")
            token = text[i:end + 1].upper()
            if token not in PROSIGNS:
                raise ValueError(f"unknown prosign {token}")
            out.append(PROSIGNS[token])
            i = end + 1
            continue
        ch = text[i].upper()
        if ch == " ":
            out.append(" ")
        elif ch in FULL_TABLE:
            out.append(FULL_TABLE[ch])
        else:
            raise ValueError(f"{text[i]!r} has no Morse representation")
        i += 1
    return out


def from_pattern(patterns: list[str]) -> str:
    """Inverse of :func:`to_pattern`; unknown patterns become ``?``."""
    out = []
    for p in patterns:
        if p == " ":
            out.append(" ")
        else:
            out.append(_REVERSE.get(p, "?"))
    return "".join(out)


def keying(text: str) -> list[tuple[bool, int]]:
    """Expand *text* into a (key_down, duration_in_dot_units) schedule.

    Adjacent gaps are merged, so the result is strictly alternating and
    begins with a key-down run.
    """
    schedule: list[tuple[bool, int]] = []

    def push(on: bool, units: int) -> None:
        if units <= 0:
            return
        if schedule and schedule[-1][0] == on:
            schedule[-1] = (on, schedule[-1][1] + units)
        else:
            schedule.append((on, units))

    patterns = to_pattern(text)
    for idx, pattern in enumerate(patterns):
        if pattern == " ":
            # A word gap replaces the inter-character gap that precedes it.
            push(False, WORD_GAP - CHAR_GAP)
            continue
        if idx:
            push(False, CHAR_GAP)
        for j, element in enumerate(pattern):
            if j:
                push(False, ELEMENT_GAP)
            push(True, DOT if element == "." else DASH)
    while schedule and not schedule[0][0]:
        schedule.pop(0)
    while schedule and not schedule[-1][0]:
        schedule.pop()
    return schedule


def text_units(text: str) -> int:
    """Total dot units for *text*, including internal gaps, excluding any
    trailing gap."""
    return sum(units for _, units in keying(text))


def text_seconds(text: str, wpm: float) -> float:
    return text_units(text) * unit_seconds(wpm)
