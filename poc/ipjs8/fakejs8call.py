"""A simulated JS8Call.

draft-pesce-ndas-js8-00 Appendix A.

Speaks the same newline-delimited JSON interface as JS8Call over TCP, and
models the parts of its behaviour that matter to the mapping:

  * slot timing, so transmissions begin on a slot boundary;
  * frame counting from the message text, so the cost of the text path is
    visible;
  * independent per-frame loss, so the burst reassembly rules are exercised;
  * the RX.DIRECTED event, which is how an NDAS PDU arrives.

Two instances can be peered so that what one transmits the other receives,
which is what lets the JS8 mapping be tested end to end without JS8Call,
without a radio and without a licence.

The frame-count model is deliberately crude: JS8's text encoder is a
frequency-weighted variable-length code whose table this simulator does not
have, so it charges a fixed number of bits per character, configurable, and
reports which assumption it used.  Section 6.2.4's throughput figures are
estimates for exactly this reason, and replacing them with measurements
against real JS8Call is an open issue.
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

from .burst import SPEEDS

log = logging.getLogger("ndas.fakejs8")

#: Bits of frame budget charged per text character.  JS8's Huffman codes run
#: from 2.5 bits for a space to 14 bits for an uncommon punctuation mark; 6.0
#: is a mid-range guess for uppercase letters and digits.
DEFAULT_BITS_PER_CHAR = 6.0
FRAME_BITS = 72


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
                 bits_per_char: float = DEFAULT_BITS_PER_CHAR,
                 frame_loss: float = 0.0, time_scale: float = 0.0,
                 seed: Optional[int] = None) -> None:
        self.callsign = callsign.upper()
        self.speed = speed
        self.bits_per_char = bits_per_char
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
        self._emit_to(conn, "STATION.STATUS",
                      params={"CALLSIGN": self.callsign,
                              "SPEED": self.speed.upper(),
                              "GRID": "FN42"})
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

    def _handle(self, conn: socket.socket, msg: dict) -> None:
        kind = msg.get("type", "")
        if kind == "STATION.GET_STATUS":
            self._emit_to(conn, "STATION.STATUS",
                          params={"CALLSIGN": self.callsign,
                                  "SPEED": self.speed.upper(),
                                  "GRID": "FN42"})
        elif kind == "TX.SEND_MESSAGE":
            self._transmit(str(msg.get("value", "")))
            self._emit_to(conn, "RIG.PTT", value="off")
        elif kind == "MODE.SET_SPEED":
            sp = str(msg.get("params", {}).get("SPEED", "")).lower()
            if sp in SPEEDS:
                self.speed = sp
        elif kind == "RIG.SET_FREQ":
            pass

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
        """How many JS8 frames the simulator charges for *text*."""
        bits = len(text) * self.bits_per_char
        return max(1, int(-(-bits // FRAME_BITS)))

    def _transmit(self, value: str) -> None:
        to, _, body = value.partition(":")
        to, body = to.strip().upper(), body.strip()
        frames = self.frames_for(body)
        self.stats["transmitted"] += 1
        self.stats["frames"] += frames
        self.sent.append(Sent(body, self.callsign, to, frames,
                              time.monotonic()))

        if self.time_scale:
            time.sleep(frames * SPEEDS[self.speed][0] * self.time_scale)

        lost = sum(1 for _ in range(frames)
                   if self.rng.random() < self.frame_loss)
        if lost:
            self.stats["lost_frames"] += lost
            log.info("%s -> %s: %d of %d frames lost, message dropped",
                     self.callsign, to, lost, frames)
            return

        for peer in self.peers:
            if to in (peer.callsign, "@ALLCALL"):
                peer.deliver(self.callsign, to, body)

    def deliver(self, frm: str, to: str, body: str, snr: int = -12) -> None:
        """Inject an RX.DIRECTED as if the radio had decoded it."""
        self.stats["delivered"] += 1
        self._emit("RX.DIRECTED", value=body,
                   params={"FROM": frm, "TO": to, "SNR": snr,
                           "OFFSET": 1500, "DIAL": 14078000,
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
