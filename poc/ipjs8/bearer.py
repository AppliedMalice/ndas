"""JS8 bearer: NDAS over JS8.

draft-pesce-ndas-js8-00.

Three profiles ("Profiles"), identified in the PARAM field of HELLO and
HELLO-ACK:

    ID  Name       NDAS FCS  Requires
    0   J-API      omitted   an unmodified JS8Call and its API
    1   J-NATIVE   omitted   a JS8 modem and the check constant JS8-NDAS-MASK
    2   J-API-FCS  16-bit    as J-API, with the NDAS FCS retained

J-API carries NDAS PDUs as JS8Call directed-message text through the
application's JSON interface, half duplex by turn-taking, with slot timing
left to JS8Call.  J-NATIVE uses the JS8 physical layer directly with the
even/odd slot allocation; its burst, frame and check layers and its slot
discipline are implemented here, and its LDPC(174,87) code and waveform are
left to a modem object (see "Reference Implementation Notes": the parity
table is in the JS8Call source, JS8.cpp, and is not embedded here).
"""

from __future__ import annotations

import logging
import random
import time
from typing import Callable, List, Optional, Tuple

from ndas.access import MAX_DEFERRALS, T_ID_DEFAULT, T_LBT_DEFAULT
from ndas.bearer import Bearer, Received
from ndas.pdu import FcsMode

from . import burst, frame, slots
from .api import Decode, Js8CallClient, decode_directed, ptt_state
from .base32 import DEFAULT as B32
from .base32 import PREFIX, Base32Error, Codec
from .slots import ChannelMonitor, Js8TimeError, TimeReference

log = logging.getLogger("ndas.js8")

#: "Profiles", Table 3.
PROFILE_J_API = 0
PROFILE_J_NATIVE = 1
PROFILE_J_API_FCS = 2
PROFILES = {PROFILE_J_API: "J-API", PROFILE_J_NATIVE: "J-NATIVE",
            PROFILE_J_API_FCS: "J-API-FCS"}


class Js8Refused(RuntimeError):
    """The bearer will not transmit now, and says why."""


def _warn_speed(speed: str) -> None:
    if speed not in burst.SPEEDS:
        raise ValueError(f"unknown JS8 speed {speed!r}; one of "
                         f"{', '.join(burst.SPEEDS)}")
    if speed == "js8-60":
        log.warning("JS8 60 is the least proven speed: its 250 Hz bandwidth "
                    "loses the margin under the 500 Hz automatic-control "
                    "threshold, and at -16 dB it gives up most of JS8's "
                    "weak-signal advantage")


# =========================================================================
# J-API
# =========================================================================

class Js8ApiBearer(Bearer):
    """The J-API profile: an unmodified JS8Call through its JSON interface.

    Turn-taking ("Slot Discipline", for J-API), enforced both in
    :meth:`is_busy`, which the engine's channel access consults, and in
    :meth:`send`, which refuses rather than break a rule:

    * no submission while a message from the peer is being received -- from
      the first RX.ACTIVITY at the peer's offset until the RX.DIRECTED that
      completes it, or T_burst after the last such activity;
    * a further guard of one slot period after the peer's message ends;
    * no submission while this station's previous message is still being
      transmitted, as RIG.PTT shows.  A message can span several frames,
      each keying the transmitter, so it is taken as finished only once PTT
      has stayed off for a slot period.  If no RIG.PTT is seen for it, the
      draft's fallback applies: the message is taken to occupy
      1 + ceil(C/6) slots from the first boundary after submission (C its
      characters after the call sign) and to be finished one slot period
      after them, (F + 2) slot periods after the start of the slot in which
      it was submitted;
    * channel acquisition before each submission: RX.ACTIVITY and RX.SPOT
      from other stations within the link's passband in the last T_lbt are
      a detected signal.

    The call sign, speed and audio offset are read from JS8Call on first use
    (:meth:`start`); *speed* is only the assumption until then.
    """

    name = "js8-api"
    profile = PROFILE_J_API
    supported_profiles = frozenset({PROFILE_J_API})
    fcs = FcsMode.OMITTED          # "Profiles": JS8's check and LDPC suffice
    max_pdu = burst.MAX_PDU_OCTETS

    def __init__(self, client: Js8CallClient, peer_call: str,
                 speed: str = burst.DEFAULT_SPEED,
                 codec: Optional[Codec] = None,
                 slot_share: int = 2,
                 t_lbt: float = T_LBT_DEFAULT,
                 offset: Optional[int] = None,
                 offset_tolerance: Optional[float] = None,
                 timeref: Optional[TimeReference] = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        _warn_speed(speed)
        self.client = client
        self.peer_call = peer_call.upper()
        self.speed = speed
        self.codec = codec or B32
        #: Half duplex by turn-taking: each direction gets about half.
        self.slot_share = slot_share
        self.t_lbt = t_lbt
        #: This station's audio offset in Hz, and the peer's.
        self.offset = offset
        self.peer_offset = offset
        self._tol = offset_tolerance
        self.timeref = timeref or TimeReference()
        self._clock = clock
        self.callsign: Optional[str] = None
        self._started = False
        self._inbox: List[Decode] = []
        #: Directed messages that are not NDAS traffic, for the operator.
        self.operator_messages: List[Decode] = []
        self._peer_since: Optional[float] = None
        self._peer_last: Optional[float] = None
        self._peer_end: Optional[float] = None
        self._other_last: Optional[float] = None
        self._sub_at: Optional[float] = None
        self._sub_done: Optional[float] = None
        self._ptt_on = False
        self._ptt_seen = False
        self._ptt_off_at: Optional[float] = None
        self.last_busy_reason: Optional[str] = None
        self.stats = {"sent": 0, "refused_queue": 0, "refused_turn": 0,
                      "received": 0, "non_ndas": 0, "foreign_ndas": 0}

    # ------------------------------------------------------------ startup

    def start(self) -> str:
        """Read call sign, speed and offset from JS8Call.

        "Station Identification" requires verifying at startup, via
        STATION.GET_CALLSIGN, that a call sign is configured; without one
        this refuses to operate.
        """
        call = self.client.get_callsign()
        if not call:
            raise Js8Refused("JS8Call reports no call sign configured; J-API "
                             "relies on JS8Call to identify the station")
        self.callsign = call
        sp = self.client.get_speed()
        if sp is not None:
            if sp != self.speed:
                log.warning("JS8Call is at speed %s, not %s; using JS8Call's",
                            sp, self.speed)
            _warn_speed(sp)
            self.speed = sp
        freq = self.client.get_freq()
        if freq and "OFFSET" in freq:
            if self.offset is None or self.peer_offset == self.offset:
                self.peer_offset = freq["OFFSET"]
            self.offset = freq["OFFSET"]
        log.info("J-API: %s at %s, offset %s Hz, peer %s; %s", call,
                 self.speed, self.offset, self.peer_call,
                 self.timeref.describe())
        self._started = True
        return call

    # ------------------------------------------------------------- rates

    @property
    def period(self) -> float:
        return burst.SPEEDS[self.speed].slot

    @property
    def t_burst(self) -> float:
        return burst.t_burst(self.speed)

    @property
    def rate_bps(self) -> float:
        # "The Cost of J-API": a full 128-octet PDU, at the conservative
        # frame count of burst.api_frames, in consecutive slots, halved for
        # turn-taking.
        n = burst.MAX_PDU_OCTETS
        return 8.0 * n / (self.frames_for(n) * self.period) / self.slot_share

    def frames_for(self, wire_octets: int) -> int:
        """Frames JS8Call will use for a PDU: one directed frame and the data
        frames, from figures computed with JS8Call v2.3.1's encoder."""
        return burst.api_frames(self.codec.chars_for(wire_octets), self.speed)

    def airtime(self, wire_octets: int) -> float:
        """Seconds of transmission, which is what the duty cycle is charged:
        JS8Call sends the frames of a message in consecutive slots.  "Slot
        Discipline" counts the bound F = 1 + ceil(C/6) frames."""
        f = burst.api_frames_bound(self.codec.chars_for(wire_octets))
        return f * burst.SPEEDS[self.speed].tx

    # ------------------------------------------------------- event intake

    def _in_passband(self, off) -> bool:
        if off is None or self.offset is None:
            return True
        return abs(float(off) - self.offset) < burst.SPEEDS[self.speed].bandwidth

    def _at_peer(self, off) -> bool:
        if off is None or self.peer_offset is None:
            return False
        tol = self._tol if self._tol is not None else \
            burst.SPEEDS[self.speed].bandwidth / 2
        return abs(float(off) - self.peer_offset) <= tol

    def _process(self, msg: dict, now: float) -> None:
        kind = msg.get("type", "")
        p = msg.get("params", {}) or {}
        if kind == "RX.DIRECTED":
            self._directed(decode_directed(msg), now)
        elif kind == "RX.ACTIVITY":
            off = p.get("OFFSET")
            if self._at_peer(off):
                if self._peer_since is None:
                    self._peer_since = now
                self._peer_last = now
            elif self._in_passband(off):
                self._other_last = now
        elif kind == "RX.SPOT":
            call = str(p.get("CALL", "")).upper()
            if call != self.peer_call and self._in_passband(p.get("OFFSET")):
                self._other_last = now
        else:
            ptt = ptt_state(msg)
            if ptt is True:
                self._ptt_on = True
                self._ptt_seen = True
            elif ptt is False:
                self._ptt_on = False
                self._ptt_off_at = now

    def _directed(self, d: Decode, now: float) -> None:
        mine = self.callsign is None or d.to in ("", self.callsign)
        if d.frm == self.peer_call:
            # The RX.DIRECTED that completes the peer's message.
            self._peer_since = None
            self._peer_end = now
            if d.offset is not None:
                self.peer_offset = int(d.offset)
        elif self._in_passband(d.offset):
            self._other_last = now
        if not mine:
            return
        if not d.text.upper().startswith(PREFIX):
            # "Encoding": ignore it as traffic, and surface it, since it is
            # probably a person asking a question.
            self.stats["non_ndas"] += 1
            self.operator_messages.append(d)
            log.warning("message for the operator from %s: %r", d.frm,
                        d.text[:120])
            return
        if d.frm != self.peer_call:
            self.stats["foreign_ndas"] += 1
            log.info("NDAS traffic from %s, who is not this link's peer; "
                     "ignored", d.frm)
            return
        self._inbox.append(d)

    def _pump(self, timeout: float = 0.0) -> None:
        msg = self.client.poll(timeout)
        while msg is not None:
            self._process(msg, self._clock())
            msg = self.client.poll()

    # --------------------------------------------------------- turn-taking

    def _tx_pending(self, now: float) -> bool:
        if self._sub_at is None:
            return False
        if self._ptt_on:
            return True
        if not self._ptt_seen:
            # Completion not observed: the fallback of "Slot Discipline".
            if now < self._sub_done:
                return True
            log.warning("no RIG.PTT seen for the message submitted %.0f s "
                        "ago; assuming it has been sent", now - self._sub_at)
        elif now - self._ptt_off_at <= self.period:
            return True        # a further frame of the message may follow
        self._sub_at = self._sub_done = None
        self.client.tx_complete()
        return False

    def _turn_block(self, now: float) -> Optional[str]:
        if self._tx_pending(now):
            return "own previous message is still being transmitted"
        if self._peer_since is not None:
            if now - self._peer_last <= self.t_burst:
                return f"receiving a message from {self.peer_call}"
            self._peer_end = self._peer_last + self.t_burst
            self._peer_since = None
        if self._peer_end is not None and now < self._peer_end + self.period:
            return (f"guard of one slot period after {self.peer_call}'s "
                    f"message")
        return None

    def busy_reason(self) -> Optional[str]:
        """Why the station must not submit now, or None.  The observation
        for T_lbt itself is the engine's channel access, which polls this
        throughout."""
        if not self._started:
            self.start()
        self._pump()
        now = self._clock()
        r = self._turn_block(now)
        if r is None and self._other_last is not None \
                and now - self._other_last < self.t_lbt:
            r = "channel acquisition: another station in the passband"
        self.last_busy_reason = r
        return r

    def is_busy(self) -> bool:
        return self.busy_reason() is not None

    # ---------------------------------------------------------- transmit

    def send(self, wire: bytes) -> float:
        if not self._started:
            self.start()
        self.timeref.check(self.speed)
        self._pump()
        now = self._clock()
        reason = self._turn_block(now)
        if reason is not None:
            self.stats["refused_turn"] += 1
            raise Js8Refused(f"J-API turn-taking: {reason}")
        text = self.codec.encode(wire)
        if not self.client.send_directed(self.peer_call, text):
            self.stats["refused_queue"] += 1
            raise Js8Refused(
                "JS8Call already has a message outstanding; the queue is "
                "bounded to one because it cannot be flow controlled or "
                "easily cancelled by the operator")
        self._sub_at = now
        # Fallback completion: (F + 2) slot periods after the start of the
        # slot in which the message was submitted, on this clock.
        utc = self.timeref.now()
        into = utc - slots.slot_start(utc, self.speed)
        f = burst.api_frames_bound(len(text))
        self._sub_done = now - into + (f + 2) * self.period
        self._ptt_seen = False
        self.stats["sent"] += 1
        return self.airtime(len(wire))

    # ----------------------------------------------------------- receive

    def recv(self, timeout: float = 0.0) -> Optional[Received]:
        if not self._started:
            self.start()
        deadline = time.monotonic() + timeout
        while True:
            if self._inbox:
                d = self._inbox.pop(0)
                try:
                    wire = self.codec.decode(d.text)
                except Base32Error as exc:
                    self.stats["non_ndas"] += 1
                    self.operator_messages.append(d)
                    log.warning("message from %s is not NDAS traffic (%s): "
                                "%r", d.frm, exc, d.text[:60])
                    continue
                self.stats["received"] += 1
                return Received(wire, True,
                                float(d.snr) if d.snr is not None else None)
            left = deadline - time.monotonic()
            if left <= 0:
                self._pump()
                if not self._inbox:
                    return None
                continue
            self._pump(left)

    def identify(self, callsign: str) -> float:
        """"Station Identification": automatic in J-API, because JS8Call puts
        the call sign in every directed message it sends.  This verifies one
        is configured."""
        if not self._started:
            self.start()
        if callsign.upper() != self.callsign:
            log.warning("JS8Call is configured as %s but the station call "
                        "sign is %s; JS8Call's is what goes on the air",
                        self.callsign, callsign.upper())
        log.info("identification is implicit in J-API: JS8Call includes %s "
                 "in every directed message", self.callsign)
        return 0.0


class Js8ApiFcsBearer(Js8ApiBearer):
    """J-API-FCS: J-API with the NDAS frame check sequence retained, the
    RECOMMENDED choice where the channel is believed to be contested."""

    name = "js8-api-fcs"
    profile = PROFILE_J_API_FCS
    supported_profiles = frozenset({PROFILE_J_API_FCS})
    fcs = FcsMode.REQUIRED


# =========================================================================
# J-NATIVE
# =========================================================================

class Js8NativeBearer(Bearer):
    """The J-NATIVE profile.

    Everything above the LDPC code is here: burst segmentation, the 87-bit
    frame with its check XORed with JS8-NDAS-MASK, even/odd slot allocation,
    the split listen-before-transmit, the time-error bound, and
    identification by ordinary JS8 frames.

    *modem* supplies what is not: ``transmit(codeword, at)`` sends an 87-bit
    codeword (75 information bits and the 12-bit check) at UTC *at*, and
    ``heartbeat(callsign)`` returns the 75 information bits of a standard
    JS8 heartbeat carrying the call sign, packed exactly as JS8Call does.
    The modem's receiver calls :meth:`receive` with every codeword its LDPC
    decoder produces and :meth:`observe_energy` for energy it cannot decode.

    Whoever owns the slot clock calls :meth:`on_slot` at every slot
    boundary; :meth:`send` only queues.
    """

    name = "js8-native"
    profile = PROFILE_J_NATIVE
    supported_profiles = frozenset({PROFILE_J_NATIVE})
    fcs = FcsMode.OMITTED
    max_pdu = burst.MAX_PDU_OCTETS

    def __init__(self, callsign: str, peer_call: str,
                 mask: Optional[int] = frame.JS8_NDAS_MASK,
                 speed: str = burst.DEFAULT_SPEED, modem=None,
                 timeref: Optional[TimeReference] = None,
                 t_lbt: float = T_LBT_DEFAULT,
                 offset: Optional[float] = None,
                 offset_tolerance: Optional[float] = None,
                 t_id: float = T_ID_DEFAULT,
                 rng: Optional[random.Random] = None) -> None:
        _warn_speed(speed)
        self.mask = frame.check_mask(mask)
        if modem is not None and not callable(getattr(modem, "heartbeat", None)):
            raise ValueError("a J-NATIVE modem must supply heartbeat(): "
                             "identification is an ordinary JS8 frame, not "
                             "an NDAS ID PDU")
        self.callsign = callsign.strip().upper()
        self.peer_call = peer_call.strip().upper()
        self.parity = slots.parity(self.callsign, self.peer_call)
        self.speed = speed
        self.modem = modem
        self.offset = offset
        self._tol = offset_tolerance
        self.t_id = t_id
        self.timeref = timeref or TimeReference()
        self.monitor = ChannelMonitor(t_lbt, speed, now=self.timeref.now)
        self.reasm = burst.Reassembler(t_burst=burst.t_burst(speed),
                                       clock=self.timeref.now)
        self._rng = rng or random.Random()
        self._bid = 0
        self._txq: List[Tuple[int, str]] = []
        self._want_since: Optional[float] = None
        self._defer_until: Optional[float] = None
        self._deferrals = 0
        self._first_tx: Optional[float] = None
        self._last_id: Optional[float] = None
        self.inbox: List[Received] = []
        self.sent_frames: List[bytes] = []
        self.transmitted: List[Tuple[float, int, str]] = []
        #: Ordinary JS8 frames decoded: (UTC, information bits, sender).
        self.ordinary: List[Tuple[float, int, Optional[str]]] = []
        self.stats = {"frames_sent": 0, "ids_sent": 0, "deferred_slots": 0,
                      "time_refused": 0, "abandoned": 0, "frames_rx": 0,
                      "other_link": 0, "ordinary_rx": 0, "noise": 0}
        log.info("J-NATIVE %s <-> %s at %s, %s slots; %s", self.callsign,
                 self.peer_call, speed, "even" if self.parity == 0 else "odd",
                 self.timeref.describe())

    # ------------------------------------------------------------- rates

    @property
    def period(self) -> float:
        return burst.SPEEDS[self.speed].slot

    @property
    def rate_bps(self) -> float:
        return burst.frame_rate(self.speed) / 2

    def airtime(self, wire_octets: int) -> float:
        """Seconds of transmission, which is what the duty cycle is charged.
        The wall-clock time is :meth:`wallclock`."""
        return burst.burst_airtime(wire_octets, self.speed)

    def wallclock(self, wire_octets: int) -> float:
        return burst.burst_seconds(wire_octets, self.speed, 2)

    # ---------------------------------------------------------- transmit

    def send(self, wire: bytes) -> float:
        self.timeref.check(self.speed)
        frames = burst.build(wire, self._bid)
        self._bid = (self._bid + 1) & 3
        self.sent_frames.extend(f.payload for f in frames)
        if self.modem is None:
            raise NotImplementedError(
                "J-NATIVE needs a JS8 modem implementing LDPC(174,87), whose "
                "parity table is in the JS8Call source (JS8.cpp). The burst, "
                "frame and slot layers are complete and testable: see "
                "ipjs8.nativesim.")
        for f in frames:
            self._txq.append((frame.encode(f.payload, self.mask, f.ttype),
                              "ndas"))
        if self._want_since is None:
            self._want_since = self.timeref.now()
        return self.airtime(len(wire))

    def pending(self) -> int:
        return len(self._txq)

    def _id_due(self, now: float) -> bool:
        if self._first_tx is None:
            return False
        since = self._last_id if self._last_id is not None else self._first_tx
        return now - since >= self.t_id - 2 * self.period

    def _queue_id(self, at_end: bool = False) -> None:
        if any(k == "id" for _, k in self._txq):
            return
        info = self.modem.heartbeat(self.callsign)
        item = (frame.encode_info(info, frame.JS8_CONSTANT), "id")
        if at_end:
            self._txq.append(item)
        else:
            self._txq.insert(0, item)
        if self._want_since is None:
            self._want_since = self.timeref.now()

    def on_slot(self, boundary: Optional[float] = None) -> Optional[int]:
        """Called at each slot boundary.  Transmits at most one frame, in this
        station's own slots only, and returns its codeword."""
        if boundary is None:
            boundary = slots.slot_start(self.timeref.now() + 1e-6, self.speed)
        self.reasm.expire()
        if not slots.is_own_slot(boundary + 1e-6, self.callsign,
                                 self.peer_call, self.speed):
            return None
        if self.modem is not None and self._id_due(boundary):
            self._queue_id()
        if not self._txq:
            return None
        if self._defer_until is not None and boundary < self._defer_until:
            return None
        try:
            self.timeref.check(self.speed)
        except Js8TimeError:
            self.stats["time_refused"] += 1
            return None
        reason = self.monitor.busy(boundary, since=self._want_since)
        if reason is not None:
            self._defer(boundary, reason)
            return None
        self._deferrals = 0
        self._defer_until = None
        cw, kind = self._txq.pop(0)
        at = slots.tx_start(boundary, self.speed)
        self.modem.transmit(cw, at)
        self.monitor.note_tx(at + burst.SPEEDS[self.speed].tx)
        self.transmitted.append((at, cw, kind))
        if kind == "id":
            self._last_id = boundary
            self._first_tx = None
            self.stats["ids_sent"] += 1
        else:
            if self._first_tx is None:
                self._first_tx = boundary
            self.stats["frames_sent"] += 1
        if not self._txq:
            self._want_since = None
        return cw

    def _defer(self, boundary: float, reason: str) -> None:
        """Defer as the Morse draft's "Channel Access" specifies, rounded up
        to whole slot periods."""
        self._deferrals += 1
        self.stats["deferred_slots"] += 1
        if self._deferrals > MAX_DEFERRALS:
            dropped = sum(1 for _, k in self._txq if k == "ndas")
            self._txq = [x for x in self._txq if x[1] == "id"]
            self._deferrals = 0
            self._defer_until = None
            self.stats["abandoned"] += dropped
            log.error("channel busy after %d deferrals (%s); %d queued "
                      "frames abandoned -- change frequency, band, or stop",
                      MAX_DEFERRALS, reason, dropped)
            return
        t_lbt = self.monitor.t_lbt
        wait = self._rng.uniform(t_lbt, 4.0 * t_lbt)
        wait = -(-wait // self.period) * self.period
        self._defer_until = boundary + wait
        log.info("slot busy (%s); deferring %.0f s", reason, wait)

    def identify(self, callsign: str) -> float:
        """"Station Identification": a standard JS8 heartbeat carrying the
        call sign, with the ordinary check constant 42, so any JS8 station can
        decode it.  Queued ahead of NDAS frames for the next own slot."""
        if self.modem is None:
            raise NotImplementedError("J-NATIVE identification needs a modem")
        if callsign.strip().upper() != self.callsign:
            raise ValueError(f"bearer is configured for {self.callsign}")
        self._queue_id()
        return burst.SPEEDS[self.speed].tx

    def end_communication(self) -> bool:
        """Queue the identification required at the end of a communication,
        after any frames still queued.  Returns True if one was needed."""
        if self.modem is None:
            return False
        if self._first_tx is None and not any(k == "ndas"
                                              for _, k in self._txq):
            return False
        self._queue_id(at_end=True)
        return True

    def close(self) -> None:
        if self.end_communication():
            log.warning("closing with the end-of-communication "
                        "identification queued; keep calling on_slot() "
                        "until pending() is 0 so that it is sent")

    # ----------------------------------------------------------- receive

    def _in_passband(self, offset) -> bool:
        if offset is None or self.offset is None:
            return True
        return abs(offset - self.offset) < burst.SPEEDS[self.speed].bandwidth

    def _at_peer(self, offset) -> bool:
        if offset is None or self.offset is None:
            return True
        tol = self._tol if self._tol is not None else \
            burst.SPEEDS[self.speed].bandwidth / 2
        return abs(offset - self.offset) <= tol

    def receive(self, codeword: int, at: Optional[float] = None,
                offset: Optional[float] = None, snr: Optional[float] = None,
                frm: Optional[str] = None) -> None:
        """A codeword from the modem's LDPC decoder.

        Tested against both check constants.  An NDAS frame is attributed to
        the peer if it arrived in one of the peer's slots at the link's
        offset; otherwise it belongs to another link.  An ordinary JS8 frame
        is the peer's only if the modem says so (*frm*).
        """
        at = self.timeref.now() if at is None else at
        kind, info = frame.classify(codeword, self.mask)
        if kind is None:
            self.stats["noise"] += 1
            if self._in_passband(offset):
                self.monitor.observe(slots.ENERGY, at)
            return
        if kind == frame.JS8:
            self.stats["ordinary_rx"] += 1
            self.ordinary.append((at, info, frm))
            log.info("ordinary JS8 frame from %s", frm or "unknown station")
            if frm is not None and frm.upper() == self.peer_call:
                self.monitor.observe(slots.PEER, at)
            elif self._in_passband(offset):
                self.monitor.observe(slots.OTHER, at)
            return
        peer_slot = slots.slot_index(at, self.speed) % 2 != self.parity
        if not (peer_slot and self._at_peer(offset)):
            self.stats["other_link"] += 1
            if self._in_passband(offset):
                self.monitor.observe(slots.OTHER, at)
            return
        self.monitor.observe(slots.PEER, at)
        self.stats["frames_rx"] += 1
        try:
            out = self.reasm.feed(frame.payload_of(info),
                                  frame.ttype_of(info))
        except burst.BurstError as exc:
            log.info("discarding frame: %s", exc)
            return
        if out is not None:
            self.inbox.append(Received(out, True, snr))

    def observe_energy(self, at: Optional[float] = None,
                       offset: Optional[float] = None) -> None:
        """Energy in the passband that could not be decoded."""
        if self._in_passband(offset):
            self.monitor.observe(slots.ENERGY,
                                 self.timeref.now() if at is None else at)

    def is_busy(self) -> bool:
        return self.monitor.busy(self.timeref.now(),
                                 since=self._want_since) is not None

    def recv(self, timeout: float = 0.0) -> Optional[Received]:
        return self.inbox.pop(0) if self.inbox else None

    def feed_frames(self, frames: List[burst.BurstFrame]) -> None:
        """Offer burst frames directly to the reassembler, bypassing the
        frame and slot layers."""
        for f in frames:
            out = self.reasm.feed(f.payload, f.ttype)
            if out is not None:
                self.inbox.append(Received(out, True))
