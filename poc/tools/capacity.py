#!/usr/bin/env python3
"""Capacity of the Morse channel under unequal symbol costs, and a
near-optimal variable-length code (a Varn code).

For a noiseless channel whose symbol *i* costs c_i time units, the capacity in
bits per unit time is log2(r), where r > 1 is the unique root of

    sum_i r ** (-c_i) = 1

(Shannon 1948, section on "discrete noiseless systems").  A fixed-length
alphabet of the n cheapest symbols achieves log2(n) / mean_cost, which is
strictly below capacity whenever the costs are unequal.

A Varn code is the minimum-average-cost exhaustive prefix code for an
equiprobable source over an alphabet with unequal letter costs: repeatedly
expand the cheapest leaf.  It is optimal for this problem.
"""
import sys, os, heapq, itertools
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ipmorse import codec as c


def capacity(costs, tol=1e-15):
    """log2(r) bits per dot unit, where sum r**-c = 1."""
    lo, hi = 1.0 + 1e-12, 4.0
    f = lambda r: sum(r ** -k for k in costs) - 1.0
    assert f(lo) > 0 > f(hi), "root not bracketed"
    for _ in range(400):
        mid = (lo + hi) / 2
        if f(mid) > 0:
            lo = mid
        else:
            hi = mid
        if hi - lo < tol:
            break
    import math
    return math.log2((lo + hi) / 2)


def varn_code(pool, nwords):
    """Build an exhaustive prefix code with *nwords* codewords over *pool*
    (a dict symbol -> cost).  Returns {codeword_string: index} and the mean
    codeword cost.

    Start with the root as the single leaf, then repeatedly take the
    cheapest leaf and replace it by its |pool| children.  Each expansion
    turns 1 leaf into len(pool) leaves.
    """
    radix = len(pool)
    if (nwords - 1) % (radix - 1) != 0:
        raise ValueError(f"nwords must be 1 mod {radix - 1} for an exhaustive code")
    counter = itertools.count()
    leaves = [(0.0, next(counter), "")]
    while len(leaves) < nwords:
        cost, _, word = heapq.heappop(leaves)
        for sym, sc in pool.items():
            heapq.heappush(leaves, (cost + sc, next(counter), word + sym))
    words = sorted((w for _, _, w in leaves), key=lambda w: (len(w), w))
    mean = sum(sum(pool[s] for s in w) for w in words) / len(words)
    return {w: i for i, w in enumerate(words)}, mean


def report():
    import math
    pool36 = {ch: c.COSTS[ch] for ch in c.DATA_POOL}
    print("# Morse channel capacity\n")
    for label, costs in (
        ("letters only (26)", [c.COSTS[x] for x in c.LETTERS]),
        ("letters + figures (36)", list(pool36.values())),
        ("16 cheapest", [c.COSTS[x] for x in c.ALPHABET_OPT16]),
        ("32 cheapest", [c.COSTS[x] for x in c.ALPHABET_OPT32]),
        ("hexadecimal", [c.COSTS[x] for x in c.ALPHABET_HEX]),
    ):
        cap = capacity(costs)
        print(f"  {label:<24s} capacity {cap:.5f} bit/u  "
              f"= {1/cap:.4f} u/bit  = {cap/c.unit_seconds(20):6.2f} bit/s @20wpm")

    print("\n# Fixed-length alphabets vs. their own capacity\n")
    for a in c.PROFILES.values():
        mean = c.alphabet_cost(a.symbols)
        eff = a.bits / mean
        cap = capacity([c.COSTS[x] for x in a.symbols])
        print(f"  {a.name:<9s} {a.bits} bit/sym  mean {mean:7.4f} u  "
              f"{1/eff:.4f} u/bit   {100*eff/cap:5.1f}% of its alphabet's capacity")

    print("\n# Varn codes over the 16 cheapest symbols\n")
    pool16 = {ch: c.COSTS[ch] for ch in c.ALPHABET_OPT16}
    cap16 = capacity(list(pool16.values()))
    for k in (16, 256, 4096):
        nwords = k
        if (nwords - 1) % 15 != 0:
            nwords = ((nwords - 1) // 15) * 15 + 1
        code, mean = varn_code(pool16, nwords)
        bits = math.log2(len(code))
        print(f"  {len(code):>5d} codewords  mean {mean:7.4f} u  "
              f"{mean/bits:.4f} u/bit  ({100*(bits/mean)/cap16:5.1f}% of capacity)")

    print("\n# Varn code over all 36 letters+figures\n")
    cap36 = capacity(list(pool36.values()))
    for nwords in (36, 71, 106, 211, 351, 1051, 4201):
        if (nwords - 1) % 35 != 0:
            continue
        code, mean = varn_code(pool36, nwords)
        bits = math.log2(len(code))
        print(f"  {len(code):>5d} codewords  mean {mean:7.4f} u  "
              f"{mean/bits:.4f} u/bit  ({100*(bits/mean)/cap36:5.1f}% of capacity)")

    print("\n# Reference points\n")
    print(f"  on-off keying, 1 u/bit                     1.0000 u/bit "
          f"({1/c.unit_seconds(20):6.2f} bit/s @20wpm)  -- not Morse")
    print(f"  one Morse element per bit (dot=0, dash=1)  3.0000 u/bit "
          f"({1/(3*c.unit_seconds(20)):6.2f} bit/s @20wpm)")
    print(f"  M-OPT16                                    "
          f"{1/(4/c.alphabet_cost(c.ALPHABET_OPT16)):.4f} u/bit "
          f"({c.bits_per_second(c.ALPHABET_OPT16, 20):6.2f} bit/s @20wpm)")
    print(f"  M-HEX                                      "
          f"{1/(4/c.alphabet_cost(c.ALPHABET_HEX)):.4f} u/bit "
          f"({c.bits_per_second(c.ALPHABET_HEX, 20):6.2f} bit/s @20wpm)")


if __name__ == "__main__":
    report()
