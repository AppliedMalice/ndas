"""JTTY bearer: NDAS over JTTY.

draft-pesce-ndas-jtty-00.

One NDAS PDU is one JTTY transmission of one to sixteen frames, delimited by
the end-of-message bit, so there is no segmentation header.  Frames of a
transmission MUST be contiguous ("Frame Contiguity"), and because JTTY marks
the end of a transmission but not its start, every profile carries the NDAS
frame check sequence ("Profiles").
"""

from __future__ import annotations

import logging
from typing import List, Optional

from ndas.bearer import Bearer, Received
from ndas.pdu import FcsMode
from ndas.ptt import Ptt, open_ptt

from . import source
from .assemble import CONTIGUITY_F_MAX_HZ, CONTIGUITY_T_MAX_S, FrameAssembler
from .source import MAX_PDU_OCTETS, frames_for_octets, frames_to_pdu, pdu_to_frames

log = logging.getLogger("ndas.jtty")

# ------------------------------------------------------------------ sizes
#
# draft-pesce-ndas-jtty-00, "Principle".  The 59-octet maximum PDU includes
# the NDAS header and the 16-bit frame check sequence, so one PDU carries at
# most 56 octets of datagram behind a short header, or 55 octets of compressed
# residue behind a long header; with the four-octet authenticator of the
# authentication extension, 52 and 51.  NDAS divides a datagram into at most
# eight fragments, which sets the reassembly ceiling: 448 octets, or 416 with
# the authenticator.  The NDAS MTU itself follows the "MTU" section of
# draft-pesce-ndas-morse-00: default 128, never below 68, and on JTTY never
# above the ceiling.

SHORT_HEADER_OCTETS = 1
LONG_HEADER_OCTETS = 2
FCS_OCTETS = 2                     # data PDUs carry the 16-bit FCS
AUTH_OCTETS = 4                    # the optional authenticator
MAX_FRAGMENTS = 8
MIN_MTU = 68
DEFAULT_MTU = 128


def pdu_overhead(compressed: bool = False, authenticated: bool = False) -> int:
    """Octets of a data PDU that are not datagram: header, FCS and, with the
    authentication extension, the authenticator."""
    hdr = LONG_HEADER_OCTETS if compressed else SHORT_HEADER_OCTETS
    return hdr + FCS_OCTETS + (AUTH_OCTETS if authenticated else 0)


def fragment_payload(max_pdu: int = MAX_PDU_OCTETS,
                     compressed: bool = False,
                     authenticated: bool = False) -> int:
    """Octets of datagram (or compressed residue) one data PDU carries."""
    return max_pdu - pdu_overhead(compressed, authenticated)


def mtu_ceiling(max_pdu: int = MAX_PDU_OCTETS,
                authenticated: bool = False) -> int:
    """The reassembly ceiling: 8 x 56 = 448 octets at the full PDU size, or
    8 x 52 = 416 with the authenticator.

    A sender that limits its PDU size ("Frame Contiguity" recommends it on a
    lossy path) lowers the ceiling with it, and MUST NOT offer NDAS a
    datagram larger than eight of its smaller fragments.
    """
    return MAX_FRAGMENTS * fragment_payload(max_pdu,
                                            authenticated=authenticated)


#: 448 octets for an uncompressed datagram, and 440 of compressed residue;
#: with the authenticator, 416 and 408.
REASSEMBLY_CEILING = mtu_ceiling()
COMPRESSED_CEILING = MAX_FRAGMENTS * fragment_payload(compressed=True)
AUTH_REASSEMBLY_CEILING = mtu_ceiling(authenticated=True)
AUTH_COMPRESSED_CEILING = MAX_FRAGMENTS * fragment_payload(
    compressed=True, authenticated=True)


def min_pdu_limit(mtu: int = MIN_MTU, authenticated: bool = False) -> int:
    """The smallest PDU limit at which eight fragments still carry *mtu*."""
    return -(-mtu // MAX_FRAGMENTS) + pdu_overhead(authenticated=authenticated)


#: The smallest PDU limit that still reaches the 68-octet minimum MTU.
MIN_PDU_LIMIT = min_pdu_limit()


def check_mtu(mtu: int, max_pdu: int = MAX_PDU_OCTETS,
              authenticated: bool = False) -> int:
    """Validate an NDAS MTU for a JTTY link; returns it or raises ValueError."""
    if mtu < MIN_MTU:
        raise ValueError(f"NDAS MTU {mtu} is below the {MIN_MTU}-octet minimum")
    ceiling = mtu_ceiling(max_pdu, authenticated)
    if mtu > ceiling:
        raise ValueError(
            f"NDAS MTU {mtu} exceeds the {ceiling}-octet reassembly ceiling of "
            f"a JTTY link with a {max_pdu}-octet maximum PDU"
            + (" and the 4-octet authenticator" if authenticated else ""))
    return mtu


# ------------------------------------------------------------ WSJT-X version
#
# draft-pesce-ndas-jtty-00, "The Mode Is a Release Candidate".  JTTY's wire
# format can change between releases with no version discriminator on the
# air, and HELLO carries no version field, so the WSJT-X version whose JTTY
# format a link uses is agreed by static configuration and MUST be configured
# identically on both stations.  An implementation SHOULD refuse a version
# other than the one it was verified against until an operator confirms it.

#: The WSJT-X release this implementation's JTTY parameters were verified
#: against.
VERIFIED_WSJTX_VERSION = "3.2.0-rc1"


class WsjtxVersionError(ValueError):
    """The configured WSJT-X version is not the verified one."""


def check_wsjtx_version(version: str, confirmed: bool = False) -> str:
    """Refuse an unverified WSJT-X version unless the operator confirmed it."""
    version = version.strip()
    if version != VERIFIED_WSJTX_VERSION and not confirmed:
        raise WsjtxVersionError(
            f"this link is configured for WSJT-X {version!r}, but this "
            f"implementation's JTTY parameters were verified against "
            f"{VERIFIED_WSJTX_VERSION}; confirm compatibility explicitly to "
            f"proceed, and configure the same version at both stations")
    return version


# ------------------------------------------------------------------ bearer

class JttyBearer(Bearer):
    name = "jtty"
    #: "Profiles": every JTTY profile carries the NDAS frame check sequence,
    #: because the loss of a transmission's first frame is invisible to the
    #: per-frame CRC-12 and grammar check ("Frame Contiguity").
    fcs = FcsMode.REQUIRED
    max_pdu = MAX_PDU_OCTETS

    #: Tolerance on "one frame period later", in symbols, and on "the same
    #: frequency", in hertz.  "Frame Contiguity" caps them at 0.1 s and 10 Hz,
    #: the tolerances WSJT-X itself applies when it assembles consecutive
    #: frames, and lets a receiver use tighter ones.  A conforming transmitter
    #: sends a transmission as one waveform, so the true offset is zero and
    #: these need only absorb this receiver's own estimation error: half a
    #: symbol (16 ms at 31.25 baud) and a tenth of the tone spacing.
    CONTIGUITY_T_TOL_SYMBOLS = 0.5
    CONTIGUITY_F_TOL_HZ = 3.125

    def __init__(self, nsps: int = 384, f0: float = 1500.0,
                 ptt: Optional[Ptt] = None, sink=None, source_fn=None,
                 dry_run: bool = True,
                 wsjtx_version: str = VERIFIED_WSJTX_VERSION,
                 wsjtx_version_confirmed: bool = False,
                 max_pdu: int = MAX_PDU_OCTETS,
                 f_search: float = 20.0,
                 authenticated: bool = False) -> None:
        from .modem import Params
        #: The WSJT-X version, from static configuration.
        self.wsjtx_version = check_wsjtx_version(wsjtx_version,
                                                 wsjtx_version_confirmed)
        if self.wsjtx_version != VERIFIED_WSJTX_VERSION:
            log.warning("operating with WSJT-X %s, confirmed by the operator; "
                        "verified against %s", self.wsjtx_version,
                        VERIFIED_WSJTX_VERSION)
        #: Whether the link uses the authentication extension, whose 4-octet
        #: authenticator every PDU carries and which lowers the ceiling.
        self.authenticated = authenticated
        floor = min_pdu_limit(authenticated=authenticated)
        if not floor <= max_pdu <= MAX_PDU_OCTETS:
            raise ValueError(f"maximum PDU must be {floor} to "
                             f"{MAX_PDU_OCTETS} octets")
        #: The data PDU size the engine fragments to.  Control PDUs may still
        #: use the full 59 octets.
        self.max_pdu = max_pdu
        #: The configured maximum, which adaptive sizing never exceeds.
        self.configured_max_pdu = max_pdu
        self.sizer = None
        self.params = Params(nsps=nsps)
        t_tol_s = self.CONTIGUITY_T_TOL_SYMBOLS * nsps / self.params.fs
        if (t_tol_s > CONTIGUITY_T_MAX_S
                or self.CONTIGUITY_F_TOL_HZ > CONTIGUITY_F_MAX_HZ):
            raise ValueError("contiguity tolerances exceed 0.1 s / 10 Hz")
        self.f0 = f0
        self.f_search = f_search
        self.ptt = ptt or open_ptt("null")
        self.sink = sink
        self.source_fn = source_fn
        self.dry_run = dry_run
        self.inbox: List[Received] = []
        self.sent_frames: List[List[List[int]]] = []
        self.stats = {"sent": 0, "frames": 0, "received": 0, "rejected": 0}
        self.assembler = FrameAssembler(
            self.params.frame_samples,
            int(self.CONTIGUITY_T_TOL_SYMBOLS * self.params.nsps),
            self.CONTIGUITY_F_TOL_HZ)
        self._buf = None              # received audio not yet consumed
        self._base = 0                # absolute sample index of _buf[0]
        self._pos = 0                 # absolute index where free search resumes
        self._flushing = False

    # ----------------------------------------------------------- figures

    @property
    def rate_bps(self) -> float:
        """Rate of the bit string ("Principle"), header, FCS and padding
        included: 15.89 bit/s at 31.25 baud."""
        return source.NATIVE_BITS_PER_FRAME / self.params.frame_seconds

    @property
    def datagram_rate_bps(self) -> float:
        """Datagram octets per second of a full-size data PDU: at 31.25 baud a
        59-octet PDU delivers 56 octets of datagram in sixteen frames, 30.2 s,
        14.83 bit/s."""
        frames = frames_for_octets(self.max_pdu)
        return 8 * fragment_payload(self.max_pdu) / (
            frames * self.params.frame_seconds)

    @property
    def mtu_ceiling(self) -> int:
        """The largest NDAS MTU this link may use."""
        return mtu_ceiling(self.max_pdu, self.authenticated)

    def check_mtu(self, mtu: int) -> int:
        return check_mtu(mtu, self.max_pdu, self.authenticated)

    # ------------------------------------------------------ adaptive sizing

    def enable_adaptive_sizing(self, mtu: int) -> None:
        """"Frame Contiguity": adapt the data PDU size to the observed frame
        loss rate, between the configured maximum and the smallest size at
        which eight fragments still carry *mtu*.  Needs ARQ feedback, which
        arrives through :meth:`report_pdu`."""
        from .sizing import PduSizer
        self.check_mtu(mtu)
        self.sizer = PduSizer(
            max_pdu=self.configured_max_pdu,
            min_pdu=min_pdu_limit(mtu, self.authenticated),
            overhead=pdu_overhead(authenticated=self.authenticated))
        self.max_pdu = self.sizer.pdu_octets

    def report_pdu(self, pdu_octets: int, delivered: bool) -> int:
        """ARQ outcome of one data PDU of *pdu_octets*: acknowledged by the
        first ACK that covered it, or not.  Returns the data PDU size now in
        force, and logs any change, so the operator can see it."""
        if self.sizer is None:
            return self.max_pdu
        new = self.sizer.record(frames_for_octets(pdu_octets), delivered)
        if new != self.max_pdu:
            log.warning("JTTY data PDU size %d -> %d octets (%d frames; "
                        "estimated frame success %.3f)", self.max_pdu, new,
                        frames_for_octets(new), self.sizer.p_hat())
            self.max_pdu = new
        return self.max_pdu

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
        # "Frame Contiguity": the frames of a transmission must be contiguous,
        # so the whole transmission is synthesized and sent as one waveform.
        wave = np.concatenate([
            modulate_payload(p, f0=self.f0, p=self.params) for p in frames])
        self.ptt.key(True)
        try:
            if self.sink is not None:
                self.sink(wave, self.params.fs)
        finally:
            self.ptt.key(False)

    def identify(self, callsign: str) -> float:
        """"Station Identification": identify with an ordinary JTTY call28
        atom, which any JTTY receiver decodes and displays.

        This implementation does not yet build call28 atoms, so it sends the
        call sign as TEXT5 instead -- two frames for a six-character call
        rather than one -- and says so, because quietly substituting a
        non-standard form would defeat the purpose of the requirement.
        """
        log.warning("identifying as TEXT5, not call28: a JTTY receiver will "
                    "show the call sign as text. \"Station Identification\" "
                    "prefers call28; it is not implemented here.")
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
        """Demodulate received audio.

        Successive calls are treated as one continuous stream, so a
        transmission may straddle calls; a frame is decoded once all of it
        has arrived.  Call :meth:`flush` at the end of a recording to declare
        that nothing more follows.
        """
        import numpy as np
        audio = np.asarray(audio)
        if self._buf is None or not len(self._buf):
            self._buf = audio
        else:
            self._buf = np.concatenate([self._buf, audio])
        self._scan()

    def flush(self) -> None:
        """End of the audio: a transmission still in progress has lost its
        next frame, and is abandoned ("Frame Contiguity")."""
        self._flushing = True
        try:
            self._scan()
        finally:
            self._flushing = False
        if self.assembler.expecting() is not None:
            self.assembler.absent()
            self.stats["rejected"] += 1
        if self._buf is not None:
            self._base += len(self._buf)
            self._pos = self._base
            self._buf = self._buf[:0]
        self.assembler.expire(self._pos)

    def _scan(self) -> None:
        """Find, decode and assemble every frame the buffer now allows.

        Two kinds of search alternate.  Where a transmission is in progress,
        only the position one frame period after its last frame is examined,
        within the contiguity tolerances.  Otherwise a free search looks for
        the EARLIEST sync vector that passes the acquisition gate, then peaks
        it up within one symbol.  Taking the best-scoring sync over a longer
        window would sometimes lock onto a later frame of the transmission
        (the draft's appendix "Reference Implementation Notes").
        """
        from .modem import (ACQUIRE_SCORE, SYNC_GATE, Detection, find_frame,
                            peak_up)
        p = self.params
        nfs, nsps = p.frame_samples, p.nsps
        asm = self.assembler
        tol = asm.t_tol
        while self._buf is not None:
            base, buf = self._base, self._buf
            end = base + len(buf)
            exp = asm.expecting()
            if exp is not None:
                es, ef = exp
                lo = max(es - tol, base)
                if lo + nfs > end:
                    break                         # wait for the slot
                hi = min(es + tol, end - nfs)
                det = find_frame(buf[lo - base:], f0_centre=ef,
                                 f_tol=asm.f_tol, f_step=asm.f_tol / 4,
                                 t_step=max(1, nsps // 32), p=p,
                                 search_samples=hi - lo)
                found = det is not None and det.nsync >= SYNC_GATE
                if not found and hi < es + tol and not self._flushing:
                    break                         # rest of the slot to come
                if not found:
                    # Nothing where the next frame was due.  A late frame is
                    # not appended; the free search resumes at the slot.
                    asm.absent()
                    self.stats["rejected"] += 1
                    self._pos = lo
                else:
                    self._decode(Detection(det.start + lo, det.f0, det.score,
                                           det.nsync))
            else:
                pos = max(self._pos, base)
                avail = end - nfs - pos
                if avail < 0:
                    break
                search = min(nfs - 1, avail)
                det = find_frame(buf[pos - base:], f0_centre=self.f0,
                                 f_tol=self.f_search, p=p,
                                 search_samples=search, earliest=True,
                                 min_score=ACQUIRE_SCORE)
                if (det is None or det.nsync < SYNC_GATE
                        or det.score < ACQUIRE_SCORE):
                    self._pos = pos + search + 1
                else:
                    rel = Detection(det.start + pos - base, det.f0,
                                    det.score, det.nsync)
                    rel = peak_up(buf, rel, p)
                    self._decode(Detection(rel.start + base, rel.f0,
                                           rel.score, rel.nsync),
                                 free=True)
            asm.expire(self._pos)
            self._trim()

    def _decode(self, det, free: bool = False) -> None:
        """Demodulate the frame at absolute position *det.start* and hand the
        outcome to the assembler."""
        from .modem import Detection, demodulate
        p = self.params
        rel = Detection(det.start - self._base, det.f0, det.score, det.nsync)
        got = demodulate(self._buf, rel, p)
        if got is None:
            # Sync detected, CRC failed: the assembler abandons a transmission
            # this frame continued, and marks the frame one period on as not
            # a first frame.  A free search resumes a symbol on.
            self.assembler.failed(det.start, det.f0)
            if not free:
                self.stats["rejected"] += 1
            self._pos = det.start + (p.nsps if free
                                     else p.frame_samples - p.nsps // 4)
            return
        before = self.assembler.stats["abandoned"]
        done = self.assembler.frame(det.start, det.f0, got)
        if self.assembler.stats["abandoned"] != before:
            self.stats["rejected"] += 1
        # Free search resumes just short of where the next frame would start,
        # so a back-to-back transmission is found from its first symbol.
        self._pos = det.start + p.frame_samples - p.nsps // 4
        if done:
            self.feed_payloads(done)

    def _trim(self) -> None:
        """Drop audio that no search can need again."""
        exp = self.assembler.expecting()
        keep = (exp[0] - self.assembler.t_tol) if exp else self._pos
        drop = keep - self.params.nsps - self._base
        if drop > 0:
            self._buf = self._buf[drop:]
            self._base += drop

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
