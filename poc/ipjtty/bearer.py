"""JTTY bearer: NDAS over JTTY.

draft-pesce-ndas-jtty-00.

One NDAS PDU is one JTTY transmission of one to sixteen frames, delimited by
the end-of-message bit, so there is no segmentation header.  Frames of a
transmission MUST be contiguous (Section 4.2).
"""

from __future__ import annotations

import logging
from typing import List, Optional

from ndas.bearer import Bearer, Received
from ndas.pdu import FcsMode
from ndas.ptt import Ptt, open_ptt

from . import source
from .source import MAX_PDU_OCTETS, frames_for_octets, frames_to_pdu, pdu_to_frames

log = logging.getLogger("ndas.jtty")

#: Section 4.1 recommends a 56-octet MTU on a JTTY link: reachable in fifteen
#: frames, leaving a frame of margin under the 59-octet maximum.
RECOMMENDED_MTU = 56


class JttyBearer(Bearer):
    name = "jtty"
    fcs = FcsMode.OMITTED         # Section 5: CRC-12 + FEC + grammar check
    max_pdu = MAX_PDU_OCTETS

    def __init__(self, nsps: int = 384, f0: float = 1500.0,
                 ptt: Optional[Ptt] = None, sink=None, source_fn=None,
                 dry_run: bool = True, wsjtx_version: str = "3.2.0-rc1") -> None:
        from .modem import Params
        self.params = Params(nsps=nsps)
        self.f0 = f0
        self.ptt = ptt or open_ptt("null")
        self.sink = sink
        self.source_fn = source_fn
        self.dry_run = dry_run
        #: Section 9.3 requires recording the WSJT-X version the parameters
        #: were verified against, because JTTY's wire format can change
        #: without a version discriminator on the air.
        self.wsjtx_version = wsjtx_version
        self.inbox: List[Received] = []
        self.sent_frames: List[List[List[int]]] = []
        self.stats = {"sent": 0, "frames": 0, "received": 0, "rejected": 0}

    @property
    def rate_bps(self) -> float:
        return source.NATIVE_BITS_PER_FRAME / self.params.frame_seconds

    def airtime(self, wire_octets: int) -> float:
        return frames_for_octets(wire_octets) * self.params.frame_seconds

    # ------------------------------------------------------------- transmit

    def send(self, wire: bytes) -> float:
        frames = pdu_to_frames(wire)
        self.sent_frames.append(frames)
        self.stats["sent"] += 1
        self.stats["frames"] += len(frames)
        seconds = len(frames) * self.params.frame_seconds
        if self.dry_run:
            log.info("[dry run] %d octets -> %d JTTY frames, %.1f s",
                     len(wire), len(frames), seconds)
            return seconds
        self._transmit(frames)
        return seconds

    def _transmit(self, frames: List[List[int]]) -> None:
        import numpy as np
        from .modem import modulate_payload
        # Section 4.2: the frames of a transmission must be contiguous, so the
        # whole transmission is synthesized and sent as one waveform.
        wave = np.concatenate([
            modulate_payload(p, f0=self.f0, p=self.params) for p in frames])
        self.ptt.key(True)
        try:
            if self.sink is not None:
                self.sink(wave, self.params.fs)
        finally:
            self.ptt.key(False)

    def identify(self, callsign: str) -> float:
        """Section 6: identify with an ordinary JTTY call28 atom, which any
        JTTY receiver decodes and displays.

        This implementation does not yet build call28 atoms, so it sends the
        call sign as TEXT5 instead -- two frames for a six-character call
        rather than one -- and says so, because quietly substituting a
        non-standard form would defeat the purpose of the requirement.
        """
        log.warning("identifying as TEXT5, not call28: a JTTY receiver will "
                    "show the call sign as text. Section 6 prefers call28; "
                    "it is not implemented here.")
        padded = callsign.ljust(((len(callsign) + 4) // 5) * 5)
        frames = [source.build_payload(source.text5_bits(padded[i:i + 5]),
                                       eom=(i + 5 >= len(padded)))
                  for i in range(0, len(padded), 5)]
        seconds = len(frames) * self.params.frame_seconds
        if not self.dry_run:
            self._transmit(frames)
        return seconds

    # -------------------------------------------------------------- receive

    def recv(self, timeout: float = 0.0) -> Optional[Received]:
        if self.source_fn is not None:
            audio = self.source_fn(timeout)
            if audio is not None and len(audio):
                self.feed_audio(audio)
        if not self.inbox:
            return None
        self.stats["received"] += 1
        return self.inbox.pop(0)

    def feed_audio(self, audio) -> None:
        """Demodulate a recording of one complete transmission."""
        from .modem import demodulate, find_frame
        payloads: List[List[int]] = []
        nfs = self.params.frame_samples
        nframes = len(audio) // nfs
        # Section 4.2: the frames of a transmission are contiguous, so lock
        # onto the EARLIEST sync in the first frame period and step from
        # there.  Searching for the best-scoring sync would sometimes lock
        # onto a later frame of the same transmission.
        det = find_frame(audio, f0_centre=self.f0, p=self.params,
                         search_samples=nfs - 1, earliest=True)
        if det is None:
            return
        for i in range(nframes):
            from .modem import Detection
            d = Detection(det.start + i * nfs, det.f0, det.score, det.nsync)
            if d.start + nfs > len(audio):
                break
            got = demodulate(audio, d, self.params)
            if got is None:
                self.stats["rejected"] += 1
                return                        # Section 4.2: no partial delivery
            payloads.append(got)
        self.feed_payloads(payloads)

    def feed_payloads(self, payloads: List[List[int]]) -> None:
        if not payloads:
            return
        try:
            wire = frames_to_pdu(payloads)
        except source.SourceError as exc:
            self.stats["rejected"] += 1
            log.info("transmission rejected: %s", exc)
            return
        self.inbox.append(Received(wire, True))
