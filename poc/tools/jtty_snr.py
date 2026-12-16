#!/usr/bin/env python3
"""Measure the reference JTTY demodulator's frame decode rate against SNR.

Reports the 50 percent decode threshold in a 2500 Hz reference bandwidth, the
convention WSJT and JS8 sensitivities are quoted in, so the figure is directly
comparable with JS8's -24 dB at Normal speed.

This measures THIS implementation, not WSJT-X.  The reference decoder uses
coherent block metrics, a list decoder and peak-up refinement that this one
does not; the WSJT-X 3.2.0-rc1 decoder, measured the same way, reaches 50
percent at -15.9 dB (the draft's "Implementation Status").

It also prints the rates draft-pesce-ndas-jtty-00 quotes ("Principle"): the
rate of the bit string, which includes the NDAS header, the NDAS frame check
sequence and padding (15.89 bit/s at 31.25 baud), and the datagram-level rate
of a full sixteen-frame transmission, 56 octets of datagram in a 59-octet PDU
(14.83 bit/s).
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np

from ipjtty.bearer import JttyBearer
from ipjtty.modem import Detection, Params, awgn, demodulate, modulate_payload
from ipjtty.source import build_payload


def trial(snr_db: float, trials: int, p: Params, rng, aligned: bool) -> float:
    ok = 0
    for _ in range(trials):
        field = [int(b) for b in rng.integers(0, 2, 30)]
        payload = build_payload(field, eom=True)
        f0 = 1500.0
        wave = modulate_payload(payload, f0=f0, p=p)
        if aligned:
            x = awgn(wave, snr_db, p=p, rng=rng)
            det = Detection(0, f0, 1.0, 13)
        else:
            lead = int(rng.integers(0, p.nsps))
            x = np.concatenate([np.zeros(lead), wave, np.zeros(p.nsps)])
            x = awgn(x, snr_db, p=p, rng=rng)
            det = None
        got = demodulate(x, det, p) if aligned else demodulate(
            x, None, p=p, f0_centre=f0, f_tol=6.0, f_step=1.5,
            search_samples=2 * p.nsps)
        if got == payload:
            ok += 1
    return ok / trials


def main() -> None:
    p = Params()
    rng = np.random.default_rng(20261007)
    trials = int(os.environ.get("TRIALS", "40"))

    print(f"JTTY reference demodulator, {p.describe()}")
    b = JttyBearer(nsps=p.nsps)
    print(f"rates: {b.rate_bps:.2f} bit/s bit string (header, FCS, padding "
          f"included); {b.datagram_rate_bps:.2f} bit/s of datagram in a "
          f"{b.max_pdu}-octet PDU, {b.airtime(b.max_pdu):.1f} s")
    print(f"{trials} trials per point, SNR in 2500 Hz reference bandwidth\n")
    print("  SNR dB   aligned   searched")
    print("  ------   -------   --------")
    rows = []
    for snr in range(-6, -24, -2):
        a = trial(float(snr), trials, p, rng, aligned=True)
        b = trial(float(snr), max(8, trials // 4), p, rng, aligned=False)
        rows.append((snr, a, b))
        print(f"  {snr:6.0f}   {a:7.0%}   {b:8.0%}")
        if a == 0.0 and b == 0.0:
            break

    thr = None
    for (s1, a1, _), (s2, a2, _) in zip(rows, rows[1:]):
        if a1 >= 0.5 > a2:
            thr = s1 + (s2 - s1) * (a1 - 0.5) / (a1 - a2)
            break
    print()
    if thr is not None:
        print(f"50% decode threshold (aligned): {thr:.1f} dB")
    else:
        print("50% threshold outside the swept range")
    print("For comparison: JS8 Normal -24 dB, JS8 Slow -28 dB, JS8 40 -18 dB.")


if __name__ == "__main__":
    main()
