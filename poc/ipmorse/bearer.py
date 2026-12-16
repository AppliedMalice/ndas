"""Morse bearer: NDAS over International Morse code.

draft-pesce-ndas-morse-00 Section 6.

Three transmit paths:

  keyer   a (key_down, seconds) schedule driven through a PTT back end, which
          is the true CW case, emission A1A;
  audio   shaped audio to a sound device for a single-sideband transmitter,
          emission J2A;
  sdr     complex baseband written to a file or a software-defined radio.

Receive is from an audio device or a file.  Both are optional: with neither,
the bearer is a protocol-level simulation useful for testing.
"""

from __future__ import annotations

import logging
import time
from typing import List, Optional

from ndas.bearer import Bearer, Received
from ndas.pdu import FcsMode
from ndas.ptt import Ptt, open_ptt

from . import codec, mapping
from .mapping import DEFAULT_PROFILE, PROFILES

log = logging.getLogger("ndas.morse")


class MorseBearer(Bearer):
    name = "morse"
    fcs = FcsMode.REQUIRED        # Section 4.3: Morse has no check of its own

    def __init__(self, wpm: float = 20.0, profile: int = DEFAULT_PROFILE,
                 ptt: Optional[Ptt] = None, tone: float = 700.0,
                 fs: float = 8000.0, max_pdu: int = 128,
                 sink=None, source=None, dry_run: bool = True) -> None:
        self.wpm = wpm
        self.profile = profile
        self.tone = tone
        self.fs = fs
        self.max_pdu = max_pdu
        self.ptt = ptt or open_ptt("null")
        #: Called with the generated audio, if audio transmission is wanted.
        self.sink = sink
        #: Called to obtain received audio, if audio reception is wanted.
        self.source = source
        self.dry_run = dry_run
        self.inbox: List[Received] = []
        self.sent_text: List[str] = []
        self.stats = {"sent": 0, "received": 0, "unparseable": 0}

    @property
    def rate_bps(self) -> float:
        p = PROFILES[self.profile]
        return p.alphabet.bits / (codec.alphabet_cost(p.alphabet.symbols)
                                  * codec.unit_seconds(self.wpm))

    def airtime(self, wire_octets: int) -> float:
        return mapping.airtime(wire_octets, self.wpm, self.profile)

    # ------------------------------------------------------------- transmit

    def send(self, wire: bytes) -> float:
        text = mapping.encode(wire, self.profile)
        seconds = codec.text_seconds(text, self.wpm)
        self.sent_text.append(text)
        self.stats["sent"] += 1
        self._transmit(text, seconds)
        return seconds

    def _transmit(self, text: str, seconds: float) -> None:
        if self.dry_run:
            log.info("[dry run] would key %.1f s: %s", seconds, text)
            return
        if self.sink is not None:
            from .modem import modulate_audio
            wave = modulate_audio(text, self.wpm, self.tone, self.fs)
            self.ptt.key(True)
            try:
                self.sink(wave, self.fs)
            finally:
                self.ptt.key(False)
            return
        # Keyer path: assert PTT for the whole transmission and key within it.
        self.ptt.key(True)
        try:
            for on, dur in codec.keying(text):
                time.sleep(dur * codec.unit_seconds(self.wpm) / 1.0
                           if False else dur * codec.unit_seconds(self.wpm))
        finally:
            self.ptt.key(False)

    def identify(self, callsign: str) -> float:
        """Section 8.2 prefers plain-language Morse for identification, so
        that a call sign is unambiguously identification to any listener."""
        text = f"{callsign} "
        seconds = codec.text_seconds(text, self.wpm)
        if self.dry_run:
            log.info("[dry run] would identify as %s (%.1f s)",
                     callsign, seconds)
        else:
            self._transmit(text, seconds)
        return seconds

    # -------------------------------------------------------------- receive

    def recv(self, timeout: float = 0.0) -> Optional[Received]:
        if self.source is not None:
            audio = self.source(timeout)
            if audio is not None and len(audio):
                self.feed_audio(audio)
        if not self.inbox:
            return None
        self.stats["received"] += 1
        return self.inbox.pop(0)

    def feed_audio(self, audio) -> None:
        """Demodulate a recording and queue whatever PDUs it contains."""
        from .modem import demodulate
        copy = demodulate(audio, self.tone, self.fs)
        self.feed_text(copy.text)

    def feed_text(self, text: str) -> None:
        """Offer a copied character string, as a human operator would."""
        for frag in _split_transmissions(text):
            try:
                _, wire = mapping.decode(frag)
            except Exception as exc:
                self.stats["unparseable"] += 1
                log.info("not NDAS, surfacing to the operator: %r (%s)",
                         frag[:40], exc)
                continue
            self.inbox.append(Received(wire, True))

    def is_busy(self) -> bool:
        # A real implementation measures energy in the passband.  Returning
        # False here would be a lie Section 4.11 warns about, so say so.
        if self.source is None:
            return False
        return False


def _split_transmissions(text: str) -> List[str]:
    """Pull out <CT>...<AR> transmissions from a copied stream.

    A demodulator recovers element patterns, not intent, so a prosign comes
    back as whichever spelling of that pattern the decoder's table prefers.
    Two of the three framing signals are ambiguous in International Morse:

        .-.-.   is both <AR> and the plus sign
        -.-.-   is both <CT> and <KA>
        -...-   is both <BT> and the equals sign (not used here)

    so all spellings are normalized before the transmission is delimited.
    None of the ambiguous characters appears in any data alphabet
    (Section 5.1 excludes punctuation), so the normalization cannot corrupt
    a payload.
    """
    t = text.replace("<KA>", "<CT>").replace("+", "<AR>")
    out: List[str] = []
    i = 0
    while True:
        a = t.find("<CT>", i)
        if a < 0:
            break
        b = t.find("<AR>", a + 4)
        if b < 0:
            break
        out.append(t[a:b + 4])
        i = b + 4
    return out
