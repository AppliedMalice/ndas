#!/usr/bin/env python3
"""Measure the Morse bearer's PDU success rate against SNR and PDU length.

Morse carries no forward error correction, so a PDU succeeds only if every
one of its symbols is read correctly.  The per-PDU success rate is therefore
roughly (1 - per-symbol error rate) raised to the symbol count, and falls off
exponentially with PDU length.  That is the quantitative argument for a small
MTU on a Morse link, and this tool measures it.

SNR is in a 2500 Hz reference bandwidth, so the figures are comparable with
the JS8 and JTTY sensitivities in the companion documents.  Note that a Morse
signal occupies far less than 2500 Hz, so a narrow receive filter -- or a
human operator -- does considerably better than these numbers.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np

from ipmorse import mapping
from ipmorse.modem import awgn, demodulate, modulate_audio
from ndas.pdu import Cont, Pdu


def trial(payload_octets: int, snr_db, wpm: float, trials: int,
          profile: int, rng) -> tuple:
    pdu = Pdu(lid=1, cont=Cont.SOLE,
              payload=bytes([0x45] + [(i * 7) % 256
                                      for i in range(payload_octets - 1)]))
    wire = pdu.encode(mapping.PROFILES[profile].fcs)
    text = mapping.encode(wire, profile)
    clean = modulate_audio(text, wpm=wpm)
    nsym = len(text) - 8          # minus <CT>, profile char, <AR>
    ok = 0
    for _ in range(trials):
        x = clean if snr_db is None else awgn(clean, snr_db, rng=rng)
        c = demodulate(x)
        try:
            _, got = mapping.decode(
                c.text.replace("+", "<AR>").replace("<KA>", "<CT>"))
            ok += (got == wire)
        except Exception:
            pass
    return ok / trials, nsym, len(wire)


def main() -> None:
    wpm = float(os.environ.get("WPM", "20"))
    trials = int(os.environ.get("TRIALS", "20"))
    profile = int(os.environ.get("PROFILE", "1"))
    rng = np.random.default_rng(20261007)
    sizes = [2, 4, 8, 16, 32, 64]
    snrs = [None, 9, 6, 3, 0, -3]

    print(f"Morse bearer, profile {profile} "
          f"({mapping.PROFILES[profile].alphabet.name}), {wpm:.0f} WPM, "
          f"{trials} trials/cell")
    print("PDU success rate; SNR in a 2500 Hz reference bandwidth\n")
    hdr = "  payload  symbols  " + "".join(
        f"{'clean' if s is None else f'{s:+d} dB':>9s}" for s in snrs)
    print(hdr)
    print("  " + "-" * (len(hdr) - 2))
    for n in sizes:
        cells, nsym = [], 0
        for s in snrs:
            rate, nsym, wire = trial(n, s, wpm, trials, profile, rng)
            cells.append(f"{rate:8.0%} ")
        print(f"  {n:7d}  {nsym:7d}  " + "".join(cells))
    print("\nThe fall-off along each row is the cost of having no forward")
    print("error correction: every symbol must be right.  Halving the MTU")
    print("roughly squares the success rate at a given SNR.")


if __name__ == "__main__":
    main()
