"""A simulated JS8Call.

draft-pesce-ndas-js8-00, "Reference Implementation Notes".

Speaks the same newline-delimited JSON interface as JS8Call over TCP, and
models the parts of its behaviour that matter to the mapping:

  * slot timing, so transmissions begin on a slot boundary;
  * frame counting from the message text, so the cost of the text path is
    visible;
  * independent per-frame loss, so the burst reassembly rules are exercised;
  * the RX.DIRECTED event, which is how an NDAS PDU arrives, preceded by an
    RX.ACTIVITY per frame at the sender's offset;
  * RIG.PTT on and off and TX.FRAME for each frame transmitted;
  * STATION.GET_CALLSIGN, MODE.GET_SPEED and RIG.GET_FREQ, answered by
    STATION.CALLSIGN, MODE.SPEED and RIG.FREQ, and an unprompted
    STATION.STATUS (frequency and speed, no call sign) on connection.

Directed text is submitted as ``<peercall> <body>`` with a space and no
colon, and delivered to the peer as ``<sendercall>: <peercall> <body>``.

Two instances can be peered so that what one transmits the other receives,
which is what lets the JS8 mapping be tested end to end without JS8Call,
without a radio and without a licence.

The frame-count model does not embed JS8Call's text encoder or its tables.
It charges one directed frame for the call signs and then a fixed number of
characters per data frame, per speed (``burst.api_frames``): figures computed
with JS8Call v2.3.1's encoder for the default alphabet, rounded so that they
never undercount ("The Cost of J-API").  A real JS8Call will often use one
frame fewer.
"""

from __future__ import annotations

import json
import logging
import random
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .api import EOM
from .burst import SPEED_BY_SUBMODE, SPEEDS, api_frames

log = logging.getLogger("ndas.fakejs8")


@dataclass
class Sent:
    text: str
    frm: str
    to: str
    frames: int
    at: float


class FakeJs8Call:
    """A JS8Call stand-in listening on a TCP port."""

    def __init__(self, callsign: str, port: int = 0, speed: str = "normal",
                 chars_per_frame: Optional[int] = None,
                 frame_loss: float = 0.0, time_scale: float = 0.0,
                 seed: Optional[int] = None, dial: int = 14078000,
                 offset: int = 1500) -> None:
        self.callsign = callsign.upper()
        self.speed = speed
        self.dial = dial
        self.offset = offset
        self.status_text = ""
        #: Characters per data frame; None is the per-speed default.
        self.chars_per_frame = chars_per_frame
        self.frame_loss = frame_loss
        #: Seconds of real time per simulated slot.  0 means no delay at all,
        #: which is what the test suite wants.
        self.time_scale = time_scale
        self.rng = random.Random(seed)
        self.peers: List["FakeJs8Call"] = []
        self.sent: List[Sent] = []
        self.stats = {"transmitted": 0, "frames": 0, "lost_frames": 0,
                      "delivered": 0}

        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", port))
        self._srv.listen(4)
        self.port = self._srv.getsockname()[1]
        self._clients: List[socket.socket] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True,
                                        name=f"fakejs8-{self.callsign}")
        self._thread.start()

    # ---------------------------------------------------------------- server

    def _serve(self) -> None:
        self._srv.settimeout(0.3)
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.settimeout(0.3)
            self._clients.append(conn)
            threading.Thread(target=self._client, args=(conn,), daemon=True,
                             name="fakejs8-client").start()

    def _client(self, conn: socket.socket) -> None:
        buf = b""
        self._emit_to(conn, "STATION.STATUS", params=self._status())
        while not self._stop.is_set():
            try:
                data = conn.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                break
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if line.strip():
                    try:
                        self._handle(conn, json.loads(line))
                    except json.JSONDecodeError:
                        pass

    def _status(self) -> dict:
        """The unprompted STATION.STATUS: frequency and speed, no call sign."""
        return {"DIAL": self.dial, "FREQ": self.dial + self.offset,
                "OFFSET": self.offset, "SPEED": SPEEDS[self.speed].submode,
                "SELECTED": ""}

    def _handle(self, conn: socket.socket, msg: dict) -> None:
        kind = msg.get("type", "")
        params = msg.get("params", {}) or {}
        if kind == "STATION.GET_CALLSIGN":
            self._emit_to(conn, "STATION.CALLSIGN", value=self.callsign)
        elif kind == "STATION.GET_STATUS":
            # The operator's free-text status message, nothing more.
            self._emit_to(conn, "STATION.STATUS", value=self.status_text)
        elif kind == "MODE.GET_SPEED":
            self._emit_to(conn, "MODE.SPEED",
                          params={"SPEED": SPEEDS[self.speed].submode})
        elif kind == "RIG.GET_FREQ":
            self._emit_to(conn, "RIG.FREQ",
                          params={"DIAL": self.dial,
                                  "FREQ": self.dial + self.offset,
                                  "OFFSET": self.offset})
        elif kind == "TX.SEND_MESSAGE":
            self._transmit(str(msg.get("value", "")))
        elif kind == "MODE.SET_SPEED":
            try:
                sp = SPEED_BY_SUBMODE[int(params.get("SPEED"))]
            except (TypeError, ValueError, KeyError):
                return
            self.speed = sp
            self._emit("STATION.STATUS", params=self._status())
        elif kind == "RIG.SET_FREQ":
            if "DIAL" in params:
                self.dial = int(params["DIAL"])
            if "OFFSET" in params:
                self.offset = int(params["OFFSET"])
            self._emit("STATION.STATUS", params=self._status())

    def _emit_to(self, conn: socket.socket, kind: str, value: str = "",
                 params: Optional[dict] = None) -> None:
        line = json.dumps({"type": kind, "value": value,
                           "params": params or {}}) + "\n"
        try:
            conn.sendall(line.encode())
        except OSError:
            pass

    def _emit(self, kind: str, value: str = "",
              params: Optional[dict] = None) -> None:
        for conn in list(self._clients):
            self._emit_to(conn, kind, value, params)

    # ------------------------------------------------------------- transmit

    def frames_for(self, text: str) -> int:
        """How many JS8 frames the simulator charges for the body *text* of
        a directed message: one directed frame, then the data frames."""
        if self.chars_per_frame:
            return 1 + -(-len(text) // self.chars_per_frame)
        return api_frames(len(text), self.speed)

    def _transmit(self, value: str) -> None:
        # JS8Call reads the first word as the addressee; a trailing colon
        # makes it a different (and wrong) call sign.
        to, _, body = value.strip().partition(" ")
        to, body = to.strip().upper(), body.strip()
        frames = self.frames_for(body)
        self.stats["transmitted"] += 1
        self.stats["frames"] += frames
        self.sent.append(Sent(body, self.callsign, to, frames,
                              time.monotonic()))

        received = []
        for i in range(frames):
            self._emit("RIG.PTT", value="on", params={"PTT": True})
            self._emit("TX.FRAME", params={"FRAME": i})
            if self.time_scale:
                time.sleep(SPEEDS[self.speed].slot * self.time_scale)
            self._emit("RIG.PTT", value="off", params={"PTT": False})
            received.append(self.rng.random() >= self.frame_loss)

        for peer in self.peers:
            for ok in received:
                if ok:
                    peer.activity(self.offset)
        lost = received.count(False)
        if lost:
            self.stats["lost_frames"] += lost
            log.info("%s -> %s: %d of %d frames lost, message dropped",
                     self.callsign, to, lost, frames)
            return

        for peer in self.peers:
            if to in (peer.callsign, "@ALLCALL"):
                peer.deliver(self.callsign, to, body, offset=self.offset)

    def activity(self, offset: int, snr: int = -12, text: str = "") -> None:
        """Inject an RX.ACTIVITY, one decoded frame of band activity."""
        self._emit("RX.ACTIVITY", value=text,
                   params={"OFFSET": offset, "SNR": snr, "DIAL": self.dial,
                           "FREQ": self.dial + offset,
                           "UTC": int(time.time() * 1000)})

    def spot(self, call: str, offset: int, snr: int = -12) -> None:
        self._emit("RX.SPOT", params={"CALL": call.upper(), "OFFSET": offset,
                                      "SNR": snr, "DIAL": self.dial,
                                      "FREQ": self.dial + offset})

    def deliver(self, frm: str, to: str, body: str, snr: int = -12,
                offset: Optional[int] = None) -> None:
        """Inject an RX.DIRECTED as if the radio had decoded it."""
        self.stats["delivered"] += 1
        off = self.offset if offset is None else offset
        self._emit("RX.DIRECTED", value=f"{frm}: {to} {body} {EOM}",
                   params={"FROM": frm, "TO": to, "SNR": snr,
                           "OFFSET": off, "DIAL": self.dial,
                           "FREQ": self.dial + off,
                           "UTC": int(time.time() * 1000)})

    def peer_with(self, other: "FakeJs8Call") -> None:
        if other not in self.peers:
            self.peers.append(other)
        if self not in other.peers:
            other.peers.append(self)

    def close(self) -> None:
        self._stop.set()
        for conn in self._clients:
            try:
                conn.close()
            except OSError:
                pass
        try:
            self._srv.close()
        except OSError:
            pass

    def __enter__(self) -> "FakeJs8Call":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
