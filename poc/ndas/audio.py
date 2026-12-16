"""Audio and software-defined-radio sinks and sources.

Each back end is optional and reports clearly when its dependency is absent,
rather than failing at import time, so that the protocol layers remain usable
on a machine with no sound card and no radio.

  alsa / sounddevice   a sound card, for a single-sideband transmitter driven
                       through a DigiRig or similar interface
  wavfile              write and read WAV files, for bench work and for
                       sending a recording to someone else to decode
  hackrf               complex baseband through hackrf_transfer, for a
                       HackRF One or HackRF Pro
"""

from __future__ import annotations

import logging
import os
import shutil
import struct
import subprocess
import tempfile
import wave
from typing import Callable, Optional

log = logging.getLogger("ndas.audio")


class AudioError(OSError):
    pass


# ----------------------------------------------------------------- WAV files

def write_wav(path: str, wave_data, fs: float, amplitude: float = 0.8) -> None:
    """Write real samples as 16-bit mono PCM."""
    import numpy as np
    x = np.asarray(wave_data)
    if np.iscomplexobj(x):
        x = x.real
    peak = float(np.max(np.abs(x))) or 1.0
    pcm = (x / peak * amplitude * 32767).astype("<i2")
    with wave.open(path, "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(int(fs))
        fh.writeframes(pcm.tobytes())


def read_wav(path: str):
    """-> (samples as float64 in [-1, 1], sample rate)."""
    import numpy as np
    with wave.open(path, "rb") as fh:
        if fh.getsampwidth() != 2:
            raise AudioError("only 16-bit WAV files are supported")
        n = fh.getnframes()
        fs = fh.getframerate()
        raw = fh.readframes(n)
        ch = fh.getnchannels()
    x = np.frombuffer(raw, dtype="<i2").astype("float64") / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch)[:, 0]
    return x, float(fs)


def wav_sink(path: str) -> Callable:
    """A sink that writes each transmission to a numbered WAV file."""
    counter = [0]

    def sink(wave_data, fs):
        counter[0] += 1
        out = f"{path}-{counter[0]:04d}.wav"
        write_wav(out, wave_data, fs)
        log.info("wrote %s (%.1f s)", out, len(wave_data) / fs)
    return sink


# -------------------------------------------------------------- sound device

def sounddevice_sink(device=None, blocking: bool = True) -> Callable:
    """Play transmissions through a sound card."""
    try:
        import sounddevice as sd
    except ImportError:
        raise AudioError("the sound-card sink needs python3-sounddevice "
                         "(pip install sounddevice)") from None

    def sink(wave_data, fs):
        import numpy as np
        x = np.asarray(wave_data)
        if np.iscomplexobj(x):
            x = x.real
        sd.play(x.astype("float32"), int(fs), device=device,
                blocking=blocking)
    return sink


def sounddevice_source(fs: float, seconds: float, device=None) -> Callable:
    """Record *seconds* of audio on each call."""
    try:
        import sounddevice as sd
    except ImportError:
        raise AudioError("the sound-card source needs python3-sounddevice "
                         "(pip install sounddevice)") from None

    def source(timeout: float = 0.0):
        import numpy as np
        n = int(round(seconds * fs))
        rec = sd.rec(n, samplerate=int(fs), channels=1, device=device,
                     dtype="float32")
        sd.wait()
        return rec[:, 0].astype("float64")
    return source


# -------------------------------------------------------------------- HackRF

HACKRF_MIN_RATE = 2_000_000      # hackrf_transfer's lowest practical rate


def hackrf_available() -> Optional[str]:
    return shutil.which("hackrf_transfer")


def hackrf_sink(freq_hz: float, sample_rate: int = HACKRF_MIN_RATE,
                tx_gain: int = 20, amp: bool = False,
                carrier_offset: float = 0.0) -> Callable:
    """Transmit complex baseband through hackrf_transfer.

    The bearer produces audio-rate complex baseband; this resamples it to the
    HackRF's sample rate, shifts it to *carrier_offset* within the passband,
    and writes interleaved signed 8-bit I/Q, which is what hackrf_transfer
    expects.

    A HackRF One or Pro transmitting into an antenna requires an amateur
    licence and an appropriate band plan, and almost certainly a low-pass
    filter and a linear amplifier: the HackRF's output is around -10 dBm and
    its harmonics are not suppressed.  See docs/HARDWARE.md.
    """
    exe = hackrf_available()
    if exe is None:
        raise AudioError("hackrf_transfer is not on PATH; install hackrf "
                         "(apt install hackrf)")
    if not 1 <= tx_gain <= 47:
        raise AudioError("HackRF TX VGA gain is 0 to 47 dB")

    def sink(wave_data, fs):
        import numpy as np
        x = np.asarray(wave_data)
        if not np.iscomplexobj(x):
            # Make an analytic signal so the upconversion is single-sideband.
            from scipy.signal import hilbert  # optional
            x = hilbert(x)
        # Integer-factor upsampling by sample-and-hold, then a frequency shift.
        factor = max(1, int(round(sample_rate / fs)))
        up = np.repeat(x, factor)
        if carrier_offset:
            n = np.arange(len(up))
            up = up * np.exp(2j * np.pi * carrier_offset * n / (fs * factor))
        peak = float(np.max(np.abs(up))) or 1.0
        iq = np.empty(len(up) * 2, dtype=np.int8)
        iq[0::2] = np.clip(up.real / peak * 110, -127, 127).astype(np.int8)
        iq[1::2] = np.clip(up.imag / peak * 110, -127, 127).astype(np.int8)

        with tempfile.NamedTemporaryFile(suffix=".iq8", delete=False) as fh:
            fh.write(iq.tobytes())
            path = fh.name
        cmd = [exe, "-t", path, "-f", str(int(freq_hz)),
               "-s", str(int(fs * factor)), "-x", str(tx_gain)]
        if amp:
            cmd += ["-a", "1"]
        log.info("hackrf_transfer: %.6f MHz, %d Sps, %d dB, %.1f s",
                 freq_hz / 1e6, int(fs * factor), tx_gain,
                 len(up) / (fs * factor))
        try:
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode:
                raise AudioError(f"hackrf_transfer failed: {r.stderr.strip()}")
        finally:
            os.unlink(path)
    return sink


def hackrf_source(freq_hz: float, seconds: float,
                  sample_rate: int = HACKRF_MIN_RATE, lna: int = 24,
                  vga: int = 20, decimate_to: float = 12000.0) -> Callable:
    """Receive complex baseband through hackrf_transfer and decimate it."""
    exe = hackrf_available()
    if exe is None:
        raise AudioError("hackrf_transfer is not on PATH")

    def source(timeout: float = 0.0):
        import numpy as np
        n = int(sample_rate * seconds)
        with tempfile.NamedTemporaryFile(suffix=".iq8", delete=False) as fh:
            path = fh.name
        cmd = [exe, "-r", path, "-f", str(int(freq_hz)),
               "-s", str(int(sample_rate)), "-n", str(n),
               "-l", str(lna), "-g", str(vga)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode:
                raise AudioError(f"hackrf_transfer failed: {r.stderr.strip()}")
            raw = np.fromfile(path, dtype=np.int8)
        finally:
            os.unlink(path)
        iq = (raw[0::2].astype("float64") + 1j * raw[1::2].astype("float64")) / 128.0
        factor = max(1, int(round(sample_rate / decimate_to)))
        # Boxcar decimation: crude but adequate for a 127 Hz signal sitting in
        # a 2 MHz passband, and it needs no filter design.
        trim = (len(iq) // factor) * factor
        return iq[:trim].reshape(-1, factor).mean(axis=1)
    return source
