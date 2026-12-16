"""JTTY 4-GFSK modulator and demodulator.

draft-pesce-ndas-jtty-00, "Waveform and Frame" and the appendix "Reference
Implementation Notes".

The modulator follows the frequency-pulse superposition that WSJT-X uses for
FT8 and FST4 and that JTTY reuses with BT = 2.0 and modulation index h = 1:
a Gaussian frequency pulse three symbols long is scaled by each tone index and
summed, the result is integrated to phase, and dummy symbols repeat the first
and last tone so the pulse tails are correct at the edges.

The demodulator is non-coherent and deliberately simple: a brute-force search
over frequency and time offset to find the 13-symbol sync vector, then
per-symbol tone energies fed as soft metrics to the tail-biting Viterbi
decoder.  It is adequate for a bench test and for the loopback harness.  It is
NOT competitive with WSJT-X on a weak signal, which uses coherent block
metrics, a list decoder, peak-up refinement and signal subtraction; expect to
need several dB more signal than WSJT-X requires.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

import numpy as np

import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from .tbcc import (DATA_SYMBOLS, FRAME_SYMBOLS, SYNC, decode_soft,
                   encode_frame, gray_tone)

#: Samples per symbol at 12 kHz, and the resulting symbol rates.
#: Upstream's receiver core accepts all four; the application uses only 384.
NSPS_CHOICES = {480: 25.0, 384: 31.25, 320: 37.5, 240: 50.0}
NSPS_DEFAULT = 384
FS_DEFAULT = 12000.0
BT = 2.0                      # Gaussian bandwidth-time product
HMOD = 1.0                    # modulation index: tone spacing == baud
NTONES = 4
RAMP_DIVISOR = 8              # envelope ramp is nsps/8 samples

#: Sync symbols that must match for a hypothesis to count as a detected
#: synchronization vector at all: more than six of thirteen, upstream's
#: channel-0 gate.
SYNC_GATE = 7
#: The sync score (mean on-tone energy over mean off-tone energy) a hypothesis
#: must also reach before a free search, one not looking at the position where
#: a transmission's next frame is due, treats it as a frame.  On noise alone
#: about one time step in twelve passes SYNC_GATE by chance, which would make
#: the missing-frame rules of "Frame Contiguity" fire constantly; a score of 3
#: was not reached once in five frame periods of noise, and is the median score
#: of a frame at -12 dB, about where frames stop decoding anyway.
ACQUIRE_SCORE = 3.0


@dataclass(frozen=True)
class Params:
    """Derived modem parameters."""
    nsps: int = NSPS_DEFAULT
    fs: float = FS_DEFAULT

    @property
    def baud(self) -> float:
        return self.fs / self.nsps

    @property
    def tone_spacing(self) -> float:
        return self.baud * HMOD

    @property
    def frame_seconds(self) -> float:
        return FRAME_SYMBOLS * self.nsps / self.fs

    @property
    def frame_samples(self) -> int:
        return FRAME_SYMBOLS * self.nsps

    @property
    def bandwidth(self) -> float:
        """Rough occupied bandwidth: the tone span plus one spacing of
        shaping."""
        return self.tone_spacing * NTONES

    def describe(self) -> str:
        return (f"nsps={self.nsps} fs={self.fs:.0f} baud={self.baud:.2f} "
                f"spacing={self.tone_spacing:.2f} Hz "
                f"frame={self.frame_seconds:.3f} s "
                f"bw~{self.bandwidth:.0f} Hz")


def gfsk_pulse(nsps: int, bt: float = BT, nsym: int = 3) -> np.ndarray:
    """The Gaussian frequency pulse, *nsym* symbols long.

    Matches WSJT-X's ``gfsk_pulse``: the difference of two error functions,
    which is the Gaussian-filtered rectangle.
    """
    from math import erf, log, pi, sqrt
    c = pi * sqrt(2.0 / log(2.0))
    n = np.arange(nsym * nsps, dtype=np.float64)
    t = (n - 1.5 * nsps) / nsps
    return np.array([(erf(c * bt * (x + 0.5)) - erf(c * bt * (x - 0.5))) / 2.0
                     for x in t])


def modulate(tones: Sequence[int], f0: float = 1500.0,
             p: Params = Params(), amplitude: float = 0.5,
             complex_out: bool = False) -> np.ndarray:
    """Synthesize the waveform for a tone sequence.

    *f0* is the frequency of tone 0 in Hz.  With ``complex_out`` the result is
    analytic baseband suitable for a software-defined radio; otherwise it is
    real audio for a single-sideband transmitter.
    """
    tones = list(tones)
    nsym, nsps = len(tones), p.nsps
    pulse = gfsk_pulse(nsps)
    dphi_peak = 2.0 * math.pi * HMOD / nsps
    dphi = np.zeros((nsym + 2) * nsps)

    for j, t in enumerate(tones):
        ib = j * nsps
        dphi[ib:ib + 3 * nsps] += dphi_peak * pulse * t

    # Dummy symbols repeating the first and last tone, so the pulse tails are
    # right at the edges (WSJT-X does exactly this).
    dphi[0:2 * nsps] += dphi_peak * pulse[nsps:3 * nsps] * tones[0]
    dphi[nsym * nsps:(nsym + 2) * nsps] += \
        dphi_peak * pulse[0:2 * nsps] * tones[-1]

    # Add the carrier and integrate to phase, reading past the leading dummy.
    # The phase of sample k is the sum of the increments before it, so the
    # first sample has phase 0, as in WSJT-X's gen_jttywave.
    dphi += 2.0 * math.pi * f0 / p.fs
    phi = np.concatenate(([0.0], np.cumsum(dphi[nsps:nsps + nsym * nsps - 1])))

    wave = (np.exp(1j * phi) if complex_out else np.sin(phi)) * amplitude

    # Envelope ramp, nsps/8 samples each end.  Without it the keying
    # transients occupy far more bandwidth than the information.
    nr = max(1, nsps // RAMP_DIVISOR)
    ramp = 0.5 * (1.0 - np.cos(np.pi * np.arange(nr) / nr))
    wave[:nr] *= ramp
    wave[-nr:] *= ramp[::-1]
    return wave


def modulate_payload(payload: Sequence[int], **kw) -> np.ndarray:
    """34 payload bits straight to a waveform."""
    return modulate(encode_frame(payload), **kw)


# ----------------------------------------------------------------- receive

def tone_energies(x: np.ndarray, start: int, f0: float,
                  nsym: int, p: Params = Params()) -> np.ndarray:
    """Per-symbol energy in each of the four tones.

    Returns an (nsym, 4) array of |z|^2, the non-coherent metric the Viterbi
    decoder consumes.  Implemented as a direct discrete Fourier transform at
    each tone frequency over each symbol, which is clearer than a filter bank
    and fast enough at these rates.
    """
    nsps = p.nsps
    n = np.arange(nsps)
    refs = np.stack([
        np.exp(-2j * np.pi * (f0 + k * p.tone_spacing) * n / p.fs)
        for k in range(NTONES)
    ])                                              # (4, nsps)
    out = np.zeros((nsym, NTONES))
    for i in range(nsym):
        seg = x[start + i * nsps: start + (i + 1) * nsps]
        if len(seg) < nsps:
            break
        z = refs @ seg
        out[i] = np.abs(z) ** 2
    return out


def sync_score(x: np.ndarray, start: int, f0: float,
               p: Params = Params()) -> Tuple[float, int]:
    """Score the 13-symbol sync vector at a (time, frequency) hypothesis.

    Returns (score, nsync) where nsync is the number of sync symbols whose
    hard decision matches, which the specification's gate uses.
    """
    e = tone_energies(x, start, f0, len(SYNC), p)
    if e.shape[0] < len(SYNC):
        return float("-inf"), 0
    want = np.asarray(SYNC)
    on = e[np.arange(len(SYNC)), want]
    off = (e.sum(axis=1) - on) / (NTONES - 1)
    nsync = int((e.argmax(axis=1) == want).sum())
    denom = off.mean()
    score = float(on.mean() / denom) if denom > 0 else float("inf")
    return score, nsync


@dataclass
class Detection:
    start: int
    f0: float
    score: float
    nsync: int


def find_frame(x: np.ndarray, f0_centre: float = 1500.0,
               f_tol: float = 20.0, f_step: float = 1.5625,
               t_step: Optional[int] = None,
               p: Params = Params(),
               search_samples: Optional[int] = None,
               earliest: bool = False,
               min_nsync: int = SYNC_GATE,
               min_score: float = 0.0) -> Optional[Detection]:
    """Search for a frame's sync vector over frequency and time offset.

    *f_step* defaults to one twentieth of the tone spacing at 31.25 baud.
    *t_step* defaults to one sixteenth of a symbol.

    With ``earliest`` the search returns the FIRST hypothesis that passes the
    gate of *min_nsync* rather than the best-scoring one.  That distinction
    matters for a multi-frame transmission: every frame carries the same sync
    vector, so a search window spanning more than one frame period contains
    several valid syncs, and the best-scoring one is not necessarily the
    first.  A caller that intends to step through a contiguous transmission
    frame by frame MUST use ``earliest``, or it will lock onto a later frame
    and mis-slice everything.

    *min_score* additionally requires the sync score to reach that value
    before ``earliest`` accepts a hypothesis; see :data:`ACQUIRE_SCORE`.
    """
    nsps = p.nsps
    if t_step is None:
        t_step = max(1, nsps // 16)
    need = p.frame_samples
    limit = len(x) - need
    if limit < 0:
        return None
    if search_samples is not None:
        limit = min(limit, search_samples)

    freqs = np.arange(f0_centre - f_tol, f0_centre + f_tol + 1e-9, f_step)
    best: Optional[Detection] = None
    for start in range(0, limit + 1, t_step):
        local: Optional[Detection] = None
        for f0 in freqs:
            score, nsync = sync_score(x, start, float(f0), p)
            if local is None or score > local.score:
                local = Detection(start, float(f0), score, nsync)
        if local is None:
            continue
        if earliest and local.nsync >= min_nsync and local.score >= min_score:
            return local
        if best is None or local.score > best.score:
            best = local
    return best


def peak_up(x: np.ndarray, det: Detection, p: Params = Params(),
            span: Optional[int] = None, f_tol: float = 3.125,
            f_step: float = 0.78125, t_step: Optional[int] = None
            ) -> Detection:
    """Refine a detection to the best-scoring hypothesis near it.

    The earliest hypothesis that passes the gate is usually a few time steps
    BEFORE the true frame start, where the first sync symbols only partly
    overlap.  Searching forward from it over *span* samples (default one
    symbol) and *f_tol* Hz either side finds the true alignment without any
    risk of moving to the next frame, which is a whole frame period away.
    """
    nsps = p.nsps
    if span is None:
        span = nsps
    if t_step is None:
        t_step = max(1, nsps // 32)
    last = min(det.start + span, len(x) - p.frame_samples)
    best = det
    freqs = np.arange(det.f0 - f_tol, det.f0 + f_tol + 1e-9, f_step)
    for start in range(det.start, last + 1, t_step):
        for f0 in freqs:
            score, nsync = sync_score(x, start, float(f0), p)
            if score > best.score:
                best = Detection(start, float(f0), score, nsync)
    return best


def demodulate(x: np.ndarray, det: Optional[Detection] = None,
               p: Params = Params(), **find_kw) -> Optional[List[int]]:
    """Recover the 34 payload bits from a waveform, or None.

    The gate on nsync is what keeps the decoder from spending its CRC trials
    on noise.  Requiring more than six of thirteen is upstream's channel-0
    threshold (:data:`SYNC_GATE`).
    """
    if det is None:
        det = find_frame(x, p=p, **find_kw)
    if det is None or det.nsync < SYNC_GATE:
        return None
    e = tone_energies(x, det.start + len(SYNC) * p.nsps, det.f0,
                      DATA_SYMBOLS, p)
    if e.shape[0] < DATA_SYMBOLS:
        return None
    # Normalize per symbol so the Viterbi metric is scale-free.
    rows = e.sum(axis=1, keepdims=True)
    rows[rows == 0] = 1.0
    return decode_soft((e / rows).tolist())


# ------------------------------------------------------------------ channel

def awgn(x: np.ndarray, snr_db: float, bandwidth: float = 2500.0,
         p: Params = Params(), rng: Optional[np.random.Generator] = None
         ) -> np.ndarray:
    """Add white Gaussian noise for a given SNR in *bandwidth* Hz.

    WSJT and JS8 sensitivities are quoted in a 2500 Hz reference bandwidth,
    so that is the default and the figures are directly comparable.
    """
    rng = rng or np.random.default_rng()
    sig_power = float(np.mean(np.abs(x) ** 2))
    if sig_power <= 0:
        return x.copy()
    # Noise power in the reference bandwidth, referred to the full sample rate.
    n_power = sig_power / (10 ** (snr_db / 10.0)) * (p.fs / bandwidth)
    if np.iscomplexobj(x):
        n = (rng.normal(0, math.sqrt(n_power / 2), len(x))
             + 1j * rng.normal(0, math.sqrt(n_power / 2), len(x)))
    else:
        n = rng.normal(0, math.sqrt(n_power), len(x))
    return x + n


def self_test() -> None:
    from .source import build_payload, text5_bits
    p = Params()

    # Parameters must match the specification's table.
    assert abs(p.baud - 31.25) < 1e-9
    assert abs(p.tone_spacing - 31.25) < 1e-9
    assert abs(p.frame_seconds - 1.888) < 1e-9, p.frame_seconds
    assert p.frame_samples == 59 * 384

    payload = build_payload(text5_bits("HELLO"), eom=True)
    wave = modulate_payload(payload, f0=1500.0, p=p)
    assert len(wave) == p.frame_samples
    assert np.max(np.abs(wave)) <= 0.5 + 1e-9

    # Noiseless, perfectly aligned.
    det = Detection(0, 1500.0, 1.0, 13)
    got = demodulate(wave, det, p)
    assert got == payload, "noiseless aligned demodulation failed"

    # Noiseless, unknown time and frequency offset.
    pad = np.zeros(1000)
    off = np.concatenate([pad, modulate_payload(payload, f0=1507.8125, p=p)])
    d = find_frame(off, f0_centre=1500.0, f_tol=20.0, p=p,
                   search_samples=1200)
    assert d is not None and d.nsync >= 12, d
    assert abs(d.start - 1000) <= 24, d.start
    assert demodulate(off, d, p) == payload, "offset demodulation failed"


if __name__ == "__main__":
    self_test()
    print("jtty modem self-test ok")
    for nsps, baud in sorted(NSPS_CHOICES.items(), reverse=True):
        q = Params(nsps=nsps)
        print(f"  {q.describe()}   -> {30 / q.frame_seconds:5.2f} bit/s native")
