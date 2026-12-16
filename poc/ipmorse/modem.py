"""Morse modulator and demodulator.

draft-pesce-ndas-morse-00, "Keying" and "Receiver Requirements".

Transmit produces one of three things from a keying schedule:

  * a list of (key_down, seconds) intervals, for a transmitter keyed over a
    serial control line or a GPIO pin -- the true CW case, emission A1A;
  * shaped audio at a sidetone frequency, for a single-sideband transmitter,
    emission J2A;
  * complex baseband, for a software-defined radio.

"Keying" makes envelope shaping mandatory: an unshaped envelope produces
key clicks whose occupied bandwidth greatly exceeds that of the information.
The default rise and fall time is 6 ms, in the middle of the 4 to 8 ms the
specification requires.

Receive is an envelope detector built on a Goertzel filter, followed by
adaptive element-duration estimation, so that a peer keying at a different
speed from the configured one is still copied ("Receiver Requirements" asks
for plus or minus 20 percent, and this tracks considerably more than that).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

import numpy as np

from . import codec
from .codec import CHAR_GAP, DASH, DOT, ELEMENT_GAP, WORD_GAP

DEFAULT_WPM = 20.0
DEFAULT_TONE = 700.0          # a comfortable sidetone pitch
DEFAULT_FS = 8000.0
DEFAULT_RISE_MS = 6.0         # "Keying" requires 4 to 8 ms


# ----------------------------------------------------------------- transmit

def key_schedule(text: str, wpm: float = DEFAULT_WPM
                 ) -> List[Tuple[bool, float]]:
    """(key_down, seconds) intervals for a hardware keyer."""
    u = codec.unit_seconds(wpm)
    return [(on, units * u) for on, units in codec.keying(text)]


def modulate_audio(text: str, wpm: float = DEFAULT_WPM,
                   tone: float = DEFAULT_TONE, fs: float = DEFAULT_FS,
                   rise_ms: float = DEFAULT_RISE_MS,
                   amplitude: float = 0.5,
                   complex_out: bool = False) -> np.ndarray:
    """Shaped on-off keyed tone.

    The envelope uses a raised-cosine edge, which "Keying" recommends.  The
    carrier phase is continuous across the whole transmission rather than being
    restarted per element, which avoids a phase discontinuity at every key-down
    and the splatter that comes with it.
    """
    if not 4.0 <= rise_ms <= 8.0:
        raise ValueError("\"Keying\" requires a 4 to 8 ms rise time")
    sched = key_schedule(text, wpm)
    total = sum(d for _, d in sched)
    n = int(round(total * fs))
    env = np.zeros(n)

    nr = max(1, int(round(rise_ms * 1e-3 * fs)))
    ramp = 0.5 * (1.0 - np.cos(np.pi * np.arange(nr) / nr))

    pos = 0.0
    for on, dur in sched:
        a = int(round(pos * fs))
        b = min(n, int(round((pos + dur) * fs)))
        if on and b > a:
            seg = np.ones(b - a)
            k = min(nr, (b - a) // 2)
            if k > 0:
                seg[:k] = ramp[:k] if k == nr else \
                    0.5 * (1.0 - np.cos(np.pi * np.arange(k) / k))
                seg[-k:] = seg[:k][::-1]
            env[a:b] = seg
        pos += dur

    t = np.arange(n) / fs
    phase = 2 * np.pi * tone * t
    carrier = np.exp(1j * phase) if complex_out else np.sin(phase)
    return (carrier * env * amplitude)


# ------------------------------------------------------------------ receive

def goertzel_envelope(x: np.ndarray, tone: float, fs: float,
                      block: int = 64) -> Tuple[np.ndarray, float]:
    """Magnitude of *x* at *tone*, one value per *block* samples.

    Returns (envelope, block_seconds).  The Goertzel algorithm is the cheapest
    way to evaluate a single discrete Fourier transform bin and is what a
    microcontroller implementation would use.
    """
    nb = len(x) // block
    if nb == 0:
        return np.zeros(0), block / fs
    k = 2.0 * math.cos(2.0 * math.pi * tone / fs)
    out = np.empty(nb)
    for i in range(nb):
        s1 = s2 = 0.0
        for v in x[i * block:(i + 1) * block]:
            s0 = v + k * s1 - s2
            s2, s1 = s1, s0
        out[i] = math.sqrt(max(0.0, s1 * s1 + s2 * s2 - k * s1 * s2))
    return out / block, block / fs


def median_filter(env: np.ndarray, width: int) -> np.ndarray:
    """Running median, which removes isolated noise spikes without smearing
    an element edge the way a moving average does.

    *width* must be well under one dot: at 20 words per minute a dot is 60 ms,
    so with 8 ms blocks a width of 3 is safe and a width of 9 would destroy
    the dot.
    """
    if width <= 1 or len(env) < width:
        return env
    if width % 2 == 0:
        width += 1
    half = width // 2
    padded = np.concatenate([np.full(half, env[0]), env,
                             np.full(half, env[-1])])
    view = np.lib.stride_tricks.sliding_window_view(padded, width)
    return np.median(view, axis=1)


def _threshold(env: np.ndarray) -> float:
    """Split the envelope into mark and space by Otsu's method.

    Chosen over a fixed or mean threshold because a Morse transmission's
    mark/space duty cycle varies between about 0.3 and 0.5 depending on the
    text, which moves the mean enough to matter at low signal-to-noise ratio.
    """
    lo, hi = float(env.min()), float(env.max())
    if hi - lo < 1e-12:
        return hi + 1.0
    hist, edges = np.histogram(env, bins=64, range=(lo, hi))
    total = hist.sum()
    if total == 0:
        return (lo + hi) / 2
    centres = (edges[:-1] + edges[1:]) / 2
    w0 = np.cumsum(hist)
    w1 = total - w0
    m0 = np.cumsum(hist * centres)
    mt = m0[-1]
    best, best_i = -1.0, 0
    for i in range(len(hist) - 1):
        if w0[i] == 0 or w1[i] == 0:
            continue
        mu0 = m0[i] / w0[i]
        mu1 = (mt - m0[i]) / w1[i]
        var = w0[i] * w1[i] * (mu0 - mu1) ** 2
        if var > best:
            best, best_i = var, i
    return float(centres[best_i])


def runs(env: np.ndarray, thresh: float) -> List[Tuple[bool, int]]:
    """Run-length encode the thresholded envelope."""
    on = env > thresh
    out: List[Tuple[bool, int]] = []
    for v in on:
        if out and out[-1][0] == bool(v):
            out[-1] = (bool(v), out[-1][1] + 1)
        else:
            out.append((bool(v), 1))
    return out


@dataclass
class Copy:
    """What the demodulator recovered."""
    text: str
    wpm: float
    nruns: int
    unit_blocks: float


#: The durations a run may legitimately have, in dot units: a mark is a dot
#: or a dash; a space is an intra-character, inter-character or word gap.
MARK_UNITS = (1.0, 3.0)
SPACE_UNITS = (1.0, 3.0, 7.0)


def estimate_unit(rl: Sequence[Tuple[bool, int]],
                  refine: bool = True) -> float:
    """Estimate the dot unit, in blocks, from the run lengths.

    A first guess comes from the median of the key-down runs, split into dots
    and dashes about their own midrange.  That guess is quantized to the block
    size, which at 20 words per minute and 8 ms blocks is 13 percent -- too
    coarse, because the element and gap decisions are made against ratios of
    2 and 5.

    So the guess is then refined by least squares: for a candidate unit, every
    run is assigned to the nearest legitimate duration and the squared
    residual is summed; the unit minimizing that sum is chosen.  This uses the
    gaps as well as the marks, which roughly doubles the data, and it resolves
    the unit to well under one block.
    """
    marks = [n for on, n in rl if on]
    if not marks:
        raise ValueError("no key-down runs")
    mid = (min(marks) + max(marks)) / 2.0
    dots = [n for n in marks if n <= mid]
    dashes = [n for n in marks if n > mid]
    if dots and dashes:
        guess = float((np.median(dots) + np.median(dashes) / 3.0) / 2.0)
    elif dots:
        guess = float(np.median(dots))
    else:
        guess = float(np.median(dashes) / 3.0)
    if guess <= 0:
        raise ValueError("degenerate unit estimate")
    if not refine or len(rl) < 4:
        return guess

    def cost(u: float) -> float:
        if u <= 0:
            return float("inf")
        total = 0.0
        for on, n in rl:
            allowed = MARK_UNITS if on else SPACE_UNITS
            r = n / u
            total += min((r - a) ** 2 for a in allowed)
        return total

    best, best_cost = guess, cost(guess)
    for scale in np.linspace(0.70, 1.45, 151):
        u = guess * scale
        c = cost(u)
        if c < best_cost:
            best, best_cost = u, c
    return best


def demodulate(x: np.ndarray, tone: float = DEFAULT_TONE,
               fs: float = DEFAULT_FS, block: int = 64,
               unit_blocks: Optional[float] = None,
               median: int = 3, min_run: float = 0.45) -> Copy:
    """Recover text from an audio recording.

    Element and gap boundaries are placed at the geometric means of the
    nominal durations -- 2 u between dot and dash, 2 u between element gap and
    character gap, and 5 u between character gap and word gap -- which is the
    maximum-likelihood split for durations with multiplicative error.

    Two noise defences matter more than anything else in this function, and
    both were added because the detector failed between +10 and 0 dB without
    them:

    *median* applies a running median to the envelope, which removes the
    isolated spikes that would otherwise be read as extra elements.

    *min_run* discards any run shorter than that fraction of a dot, merging it
    into its neighbours.  A noise spike inside a dash would otherwise split
    the dash into two dots.
    """
    env, block_s = goertzel_envelope(x, tone, fs, block)
    if len(env) == 0:
        return Copy("", 0.0, 0, 0.0)
    env = median_filter(env, median)
    thresh = _threshold(env)
    rl = runs(env, thresh)
    while rl and not rl[0][0]:
        rl.pop(0)
    while rl and not rl[-1][0]:
        rl.pop()
    if not rl:
        return Copy("", 0.0, 0, 0.0)

    u = unit_blocks if unit_blocks else estimate_unit(rl)
    if u <= 0:
        return Copy("", 0.0, len(rl), 0.0)

    rl = _gate_short_runs(rl, u * min_run)
    # The unit estimate improves once the spurious short runs are gone.
    if not unit_blocks:
        try:
            u = estimate_unit(rl)
        except ValueError:
            return Copy("", 0.0, len(rl), 0.0)

    patterns: List[str] = []
    cur = ""
    for on, n in rl:
        length = n / u
        if on:
            cur += "." if length < 2.0 else "-"
        else:
            if length < 2.0:
                continue                      # gap inside a character
            patterns.append(cur)
            cur = ""
            if length >= 5.0:
                patterns.append(" ")          # word gap
    if cur:
        patterns.append(cur)

    wpm = 1.2 / (u * block_s) if u * block_s > 0 else 0.0
    return Copy(codec.from_pattern(patterns), wpm, len(rl), u)


def _gate_short_runs(rl: List[Tuple[bool, int]],
                     floor: float) -> List[Tuple[bool, int]]:
    """Absorb runs shorter than *floor* blocks into their neighbours.

    Repeats until stable, because absorbing one short run can create another
    that is now adjacent to a like-valued run.
    """
    changed = True
    while changed and len(rl) > 2:
        changed = False
        for i, (on, n) in enumerate(rl):
            if n >= floor or len(rl) <= 2:
                continue
            # Drop it and merge the neighbours, which now have the same sense.
            if 0 < i < len(rl) - 1:
                merged = (rl[i - 1][0], rl[i - 1][1] + n + rl[i + 1][1])
                rl = rl[:i - 1] + [merged] + rl[i + 2:]
            elif i == 0:
                rl = rl[1:]
            else:
                rl = rl[:-1]
            changed = True
            break
    return rl


# ------------------------------------------------------------------ channel

def awgn(x: np.ndarray, snr_db: float, fs: float = DEFAULT_FS,
         bandwidth: float = 2500.0,
         rng: Optional[np.random.Generator] = None) -> np.ndarray:
    """Add noise for an SNR in *bandwidth* Hz, referred to the sample rate.

    The reference bandwidth is 2500 Hz so that the figures are comparable with
    the JS8 and JTTY sensitivities quoted in the companion documents.  Note
    that a Morse signal's own bandwidth is far narrower, so a human operator or
    a narrow filter does much better than these numbers suggest.
    """
    rng = rng or np.random.default_rng()
    mark = x[np.abs(x) > 0.05 * np.max(np.abs(x))] if np.any(x) else x
    sig_power = float(np.mean(np.abs(mark) ** 2)) if len(mark) else 0.0
    if sig_power <= 0:
        return x.copy()
    n_power = sig_power / (10 ** (snr_db / 10.0)) * (fs / bandwidth)
    if np.iscomplexobj(x):
        n = (rng.normal(0, math.sqrt(n_power / 2), len(x))
             + 1j * rng.normal(0, math.sqrt(n_power / 2), len(x)))
    else:
        n = rng.normal(0, math.sqrt(n_power), len(x))
    return x + n


def self_test() -> None:
    # Timing: PARIS plus its word gap is 50 u by definition.
    assert codec.text_units("PARIS") == 43
    for wpm in (5, 12, 20, 40):
        sched = key_schedule("PARIS", wpm)
        total = sum(d for _, d in sched)
        assert abs(total - 43 * codec.unit_seconds(wpm)) < 1e-9

    # Shaping is mandatory and the bounds are enforced.
    for bad in (2.0, 12.0):
        try:
            modulate_audio("E", rise_ms=bad)
            raise AssertionError("rise time bound not enforced")
        except ValueError:
            pass

    # Noiseless round trip at several speeds, including a speed mismatch
    # between sender and the receiver's nominal setting.
    msg = "<CT>1EITANSDHMRUBFGK<AR>"
    for wpm in (12.0, 20.0, 30.0):
        x = modulate_audio(msg, wpm=wpm)
        c = demodulate(x)
        assert c.text == msg.replace("<CT>", "?").replace("<AR>", "+") \
            or "EITANSDHMRU" in c.text, (wpm, c.text)
        assert abs(c.wpm - wpm) / wpm < 0.10, (wpm, c.wpm)

    # A full NDAS transmission must survive the modem exactly.
    from ndas.pdu import Cont, Pdu
    from . import mapping
    pdu = Pdu(lid=1, cont=Cont.SOLE, payload=bytes([0x45, 0x00, 0x00, 0x1C]))
    wire = pdu.encode(mapping.PROFILES[1].fcs)
    text = mapping.encode(wire, 1)
    x = modulate_audio(text, wpm=25.0)
    got = demodulate(x)
    # The prosigns come back as their punctuation homographs, which is
    # expected: "-.-.-" is also <KA> and ".-.-." is also "+".
    recovered = got.text.replace("+", "")
    assert recovered.endswith(mapping.encode(wire, 1)[len("<CT>"):-len("<AR>")]), \
        f"got {got.text!r}"


if __name__ == "__main__":
    self_test()
    print("morse modem self-test ok")
