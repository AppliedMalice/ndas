#!/usr/bin/env python3
"""Emit the Morse symbol-cost and data-alphabet tables used by
draft-pesce-ndas-morse-00.  Run with no arguments; writes Markdown to stdout.
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ipmorse import codec as c


def cost_table() -> str:
    rows = c.ranked_pool()
    out = ["| cost (u) | characters |", "|---:|---|"]
    by_cost: dict[int, list[str]] = {}
    for ch, cost in rows:
        by_cost.setdefault(cost, []).append(ch)
    for cost in sorted(by_cost):
        out.append(f"| {cost} | {' '.join(sorted(by_cost[cost]))} |")
    return "\n".join(out)


def alphabet_table(a) -> str:
    out = [f"### {a.name} ({a.bits} bits/symbol)", ""]
    out.append("| value | sym | cost | value | sym | cost |")
    out.append("|---:|:--:|---:|---:|:--:|---:|")
    half = len(a.symbols) // 2
    for i in range(half):
        j = i + half
        out.append(f"| {i:2d} | {a.symbols[i]} | {c.COSTS[a.symbols[i]]:2d} "
                   f"| {j:2d} | {a.symbols[j]} | {c.COSTS[a.symbols[j]]:2d} |")
    mean = c.alphabet_cost(a.symbols)
    out += ["", f"mean cost {mean:.4f} u/symbol = {mean / a.bits:.4f} u/bit"]
    return "\n".join(out)


def throughput_table() -> str:
    speeds = [5, 10, 12, 15, 20, 25, 30, 40, 60]
    out = ["| WPM | unit (ms) | " + " | ".join(p for p in c.PROFILES) + " |"]
    out.append("|---:|---:|" + "---:|" * len(c.PROFILES))
    for wpm in speeds:
        cells = [f"{c.bits_per_second(a.symbols, wpm):.2f}"
                 for a in c.PROFILES.values()]
        out.append(f"| {wpm} | {c.unit_seconds(wpm)*1000:.1f} | "
                   + " | ".join(cells) + " |")
    out.append("")
    out.append("Payload bit/s, framing excluded.")
    return "\n".join(out)


def latency_table() -> str:
    """Seconds to move one NDAS PDU of the given payload size."""
    sizes = [4, 8, 16, 32, 64, 128, 576, 1280]
    out = ["| payload (octets) | " + " | ".join(
        f"{p} @20wpm" for p in c.PROFILES) + " |"]
    out.append("|---:|" + "---:|" * len(c.PROFILES))
    for n in sizes:
        cells = []
        for a in c.PROFILES.values():
            syms = a.symbols_for_octets(n)
            secs = syms * c.alphabet_cost(a.symbols) * c.unit_seconds(20)
            cells.append(f"{secs:.1f}" if secs < 600 else f"{secs/60:.1f} min")
        out.append(f"| {n} | " + " | ".join(cells) + " |")
    return "\n".join(out)


if __name__ == "__main__":
    print("## Morse symbol costs (dot units, incl. inter-character gap)\n")
    print(cost_table())
    print("\n## Data alphabets\n")
    for a in c.PROFILES.values():
        print(alphabet_table(a))
        print()
    print("## Throughput\n")
    print(throughput_table())
    print("\n## Time to send one payload\n")
    print(latency_table())
