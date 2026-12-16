"""JTTY channel coding: CRC-12, the tail-biting convolutional code, and the
Gray symbol map.

draft-pesce-ndas-jtty-00, "Waveform and Frame" (Table 1 and the encoder
register convention that follows it).

    34 payload bits
      -> + CRC-12 (generator 0x80F)            = 46 bits
      -> tail-biting convolutional, R=1/2 K=10 = 92 bits
      -> Gray map, 2 bits per tone             = 46 tones
      -> prepend the 13-symbol sync vector     = 59 symbols

The bit conventions are those the draft states in full, and are WSJT-X's
(lib/jtty/tbcc.f90 at the tag the draft cites): the CRC-12 has initial value
0, no final XOR and no reflection, is computed most significant bit first over
payload bits 1 to 34 and is appended after them most significant bit first;
the encoder register holds the nine previous information bits with the most
recent in register bit 0, the current input forms the least significant bit
of the ten-bit word (register shifted left by one) that is ANDed with each
generator, so the generators' least significant bit taps the current input
and their most significant bit the oldest; generator 1167 produces the first
coded bit of each pair; and coded bits 2i-1 and 2i are b0 and b1 of data
symbol i.  These were confirmed by comparing the tones of 2,000 payloads with
those WSJT-X's own tbcc_encode produces (tests/tests_jtty.py carries vectors).

"Tail-biting" means the encoder's initial state is the message's own last nine
bits, so there is no terminating tail to transmit and no rate loss.  The
decoder must find a path that starts and ends in the same state.  This
implementation runs one unconstrained Viterbi pass to rank the 512 candidate
start states, then a constrained pass for each of the best MAX_STARTS (32) in
turn, keeping the first closed path whose CRC verifies.  It is therefore NOT a
full tail-biting maximum-likelihood search over all 512 start states; the
bound keeps the work on noise-only input tolerable, and the draft's appendix
"Reference Implementation Notes" describes it, and states that its measured
threshold was obtained with this bounded decoder.  WSJT-X bounds the same work
differently, with a list decoder.
"""

from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from ndas.bits import bits_to_int, int_to_bits
from ndas.crc import crc12_jtty

#: Generator polynomials, octal 1167 and 1545, as 10-bit integers.
G0 = 0o1167      # 0b1001110111 = 631
G1 = 0o1545      # 0b1101100101 = 869
K = 10           # constraint length
NSTATES = 1 << (K - 1)   # 512

#: The 13-symbol synchronization vector.  Peak autocorrelation sidelobe 2/13.
SYNC = (0, 2, 2, 3, 0, 0, 3, 2, 1, 3, 1, 2, 0)

PAYLOAD_BITS = 34
CRC_BITS = 12
INFO_BITS = PAYLOAD_BITS + CRC_BITS      # 46
CODED_BITS = INFO_BITS * 2               # 92
DATA_SYMBOLS = INFO_BITS                 # 46, two coded bits per tone
FRAME_SYMBOLS = len(SYNC) + DATA_SYMBOLS # 59


def _parity(x: int) -> int:
    return bin(x).count("1") & 1


def gray_tone(b0: int, b1: int) -> int:
    """Two coded bits to a tone: tone = 2*b0 + (b0 XOR b1).

    00, 01, 11, 10 -> tones 0, 1, 2, 3, so adjacent tones differ in one bit.
    """
    return 2 * b0 + (b0 ^ b1)


#: tone -> (b0, b1), the inverse of :func:`gray_tone`.
TONE_BITS = {gray_tone(b0, b1): (b0, b1)
             for b0 in (0, 1) for b1 in (0, 1)}


STATE_MASK = NSTATES - 1                 # 0x1FF
WORD_MASK = (1 << K) - 1                 # 0x3FF


def init_state(info: Sequence[int]) -> int:
    """The tail-biting initial state: the message's last K-1 bits, arranged as
    the shift register would hold them, so that the encoder closes.

    In this register convention the most recent input is bit 0, so the state
    is info[-9] at bit 8 down to info[-1] at bit 0.  Because the register
    flushes completely after K-1 steps, that is identical to the state the
    encoder reaches after running the whole message from any start state --
    which is both the cheapest way to compute it and a proof that it closes.
    """
    if len(info) < K - 1:
        raise ValueError("message shorter than the constraint length")
    st = 0
    for b in info[len(info) - (K - 1):]:
        st = ((st << 1) | (b & 1)) & STATE_MASK
    return st


def encode_bits(info: Sequence[int], state: Optional[int] = None) -> List[int]:
    """Convolutionally encode *info*, tail-biting unless *state* is given."""
    if state is None:
        state = init_state(info)
    out: List[int] = []
    for b in info:
        reg = ((state << 1) | (b & 1)) & WORD_MASK
        out.append(_parity(reg & G0))
        out.append(_parity(reg & G1))
        state = reg & STATE_MASK
    return out


def final_state(info: Sequence[int], state: int) -> int:
    for b in info:
        state = ((state << 1) | (b & 1)) & STATE_MASK
    return state


def is_tailbiting(info: Sequence[int]) -> bool:
    """Self-check: a tail-biting encoding closes on its start state."""
    s0 = init_state(info)
    return final_state(info, s0) == s0


# ------------------------------------------------------------------ frame

def encode_frame(payload: Sequence[int]) -> List[int]:
    """34 payload bits -> 59 tones."""
    if len(payload) != PAYLOAD_BITS:
        raise ValueError(f"payload is {len(payload)} bits, not {PAYLOAD_BITS}")
    info = list(payload) + int_to_bits(crc12_jtty(payload), CRC_BITS)
    assert len(info) == INFO_BITS
    coded = encode_bits(info)
    assert len(coded) == CODED_BITS
    tones = [gray_tone(coded[2 * i], coded[2 * i + 1])
             for i in range(DATA_SYMBOLS)]
    return list(SYNC) + tones


def decode_frame_hard(tones: Sequence[int]) -> Optional[List[int]]:
    """59 tones -> 34 payload bits, or None if the CRC fails.

    Hard-decision convenience wrapper; the soft-decision path used by the
    demodulator is :func:`decode_soft`.
    """
    if len(tones) != FRAME_SYMBOLS:
        raise ValueError(f"{len(tones)} tones, expected {FRAME_SYMBOLS}")
    # Treat a hard tone decision as a perfect metric for that tone.
    metrics = [[0.0] * 4 for _ in range(DATA_SYMBOLS)]
    for i, t in enumerate(tones[len(SYNC):]):
        metrics[i][t & 3] = 1.0
    return decode_soft(metrics)


# ---------------------------------------------------------------- decoder
#
# Trellis structure.  With reg = (prev << 1) | b and next = reg & 0x1FF, a
# destination state determines its input bit and both predecessors directly:
#
#     b    = next & 1
#     prev in { next >> 1,  (next >> 1) | 2^(K-2) }
#     reg  = (w << K-1) | next, w being the bit that left the register
#
# so no search is needed to enumerate predecessors, and the whole step
# vectorizes into two gathers and a maximum.

_TRELLIS = None

#: Start states to try before giving up.  A correct frame is almost always
#: decoded from the first or second ranked candidate; trying all 512 costs 512
#: Viterbi passes on every noise-only input, which dominates the run time at
#: low signal-to-noise ratio.  Upstream bounds the same work with a
#: list decoder keeping four paths per state over two circular passes.
MAX_STARTS = 32


def _build_trellis():
    """-> (prev[2, NSTATES], bit[NSTATES], g0[2, NSTATES], g1[2, NSTATES])."""
    global _TRELLIS
    if _TRELLIS is not None:
        return _TRELLIS
    import numpy as _np
    half = 1 << (K - 2)
    nxt = _np.arange(NSTATES)
    bit = nxt & 1
    base = nxt >> 1
    prev = _np.stack([base, base | half])
    g0 = _np.empty((2, NSTATES), dtype=_np.int8)
    g1 = _np.empty((2, NSTATES), dtype=_np.int8)
    for w in (0, 1):
        for st in range(NSTATES):
            reg = ((int(prev[w, st]) << 1) | int(bit[st])) & WORD_MASK
            g0[w, st] = _parity(reg & G0)
            g1[w, st] = _parity(reg & G1)
    _TRELLIS = (prev, bit, g0, g1)
    return _TRELLIS


def decode_soft(tone_metrics, max_starts: int = MAX_STARTS
                ) -> Optional[List[int]]:
    """Tail-biting Viterbi decode with a bounded start-state search.

    *tone_metrics*[i][t] is a score, higher being better, for symbol i having
    been tone t.  Returns the 34 payload bits if the CRC-12 verifies, else
    None.

    One Viterbi pass is run per candidate start state, and the surviving path
    must end in the state it started from -- the tail-biting condition.
    Candidates are ranked first by a single unconstrained pass, then tried in
    order, stopping at the first hypothesis whose CRC verifies.
    """
    import numpy as np

    m = np.asarray(tone_metrics, dtype=np.float64)
    if m.shape != (DATA_SYMBOLS, 4):
        raise ValueError(f"expected ({DATA_SYMBOLS}, 4) metrics, got {m.shape}")
    prev, bit, g0, g1 = _build_trellis()

    # Branch score per symbol for each of the two predecessors of each state.
    branch = np.empty((DATA_SYMBOLS, 2, NSTATES))
    tone_of = np.empty((2, NSTATES), dtype=np.int64)
    for w in (0, 1):
        tone_of[w] = 2 * g0[w] + (g0[w] ^ g1[w])
    for i in range(DATA_SYMBOLS):
        for w in (0, 1):
            branch[i, w] = m[i][tone_of[w]]

    NEG = -1e18

    def forward(cost):
        """One Viterbi pass; returns (final cost, backpointer array)."""
        back = np.empty((DATA_SYMBOLS, NSTATES), dtype=np.int32)
        for i in range(DATA_SYMBOLS):
            cand = cost[prev] + branch[i]           # (2, NSTATES)
            w = np.argmax(cand, axis=0)
            cost = cand[w, np.arange(NSTATES)]
            back[i] = prev[w, np.arange(NSTATES)]
        return cost, back

    # Rank candidate start states with every state alive at zero cost.
    ranked = np.argsort(-forward(np.zeros(NSTATES))[0])[:max_starts]

    for start in (int(v) for v in ranked):
        cost = np.full(NSTATES, NEG)
        cost[start] = 0.0
        final, back = forward(cost)
        if final[start] <= NEG / 2:
            continue
        # Trace back, recovering the input bit from each state transition.
        bits = np.empty(DATA_SYMBOLS, dtype=np.int8)
        st = start
        for i in range(DATA_SYMBOLS - 1, -1, -1):
            bits[i] = bit[st]
            st = int(back[i, st])
        if st != start:
            continue                                # path did not close
        out = [int(b) for b in bits]
        payload, crc = out[:PAYLOAD_BITS], out[PAYLOAD_BITS:]
        if bits_to_int(crc) == crc12_jtty(payload):
            return payload
    return None


# ------------------------------------------------------------- self-tests

def self_test() -> None:
    import random
    from .source import build_payload, text5_bits

    # Sync vector shape.
    assert len(SYNC) == 13 and set(SYNC) <= {0, 1, 2, 3}
    assert FRAME_SYMBOLS == 59

    # Generator values.
    assert G0 == 631 and G1 == 869, (G0, G1)

    # Gray map is a bijection.
    assert sorted(TONE_BITS) == [0, 1, 2, 3]

    # The published golden payload encodes and closes as a tail-biting code.
    p = build_payload(text5_bits("HELLO"), eom=True)
    info = p + int_to_bits(crc12_jtty(p), CRC_BITS)
    assert is_tailbiting(info), "encoder does not close on its start state"
    tones = encode_frame(p)
    assert len(tones) == FRAME_SYMBOLS
    assert tuple(tones[:13]) == SYNC

    # Noiseless round trip, many random payloads.
    rng = random.Random(20261007)
    for _ in range(40):
        field = [rng.randrange(2) for _ in range(30)]
        payload = build_payload(field, eom=bool(rng.randrange(2)))
        t = encode_frame(payload)
        got = decode_frame_hard(t)
        assert got == payload, "noiseless decode mismatch"

    # A single corrupted tone must still decode: R=1/2 K=10 is strong.
    payload = build_payload([rng.randrange(2) for _ in range(30)], eom=True)
    t = encode_frame(payload)
    for pos in (13, 30, 58):
        bad = list(t)
        bad[pos] = (bad[pos] + 1) & 3
        assert decode_frame_hard(bad) == payload, f"single error at {pos} not corrected"

    # Enough corruption must be *detected*, not silently accepted.
    bad = list(t)
    for pos in range(13, 59, 2):
        bad[pos] = (bad[pos] + 1) & 3
    out = decode_frame_hard(bad)
    assert out != payload, "heavy corruption silently accepted"


if __name__ == "__main__":
    self_test()
    print("jtty tbcc self-test ok")
    print(f"  G0 = 0o{G0:o} = 0b{G0:010b}   G1 = 0o{G1:o} = 0b{G1:010b}")
    print(f"  {NSTATES} states, {INFO_BITS} info bits -> {CODED_BITS} coded "
          f"bits -> {DATA_SYMBOLS} tones + {len(SYNC)} sync = {FRAME_SYMBOLS}")
