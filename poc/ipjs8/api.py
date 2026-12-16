"""JS8Call JSON API client.

draft-pesce-ndas-js8-00 Section 5.2.2.

JS8Call offers a newline-delimited JSON interface over TCP and UDP.  The
default port is 2442 in JS8Call and 2242 in the JS8Call-improved fork, so the
specification requires the port to be configurable and forbids assuming either
default.

Section 11.2: the interface has no authentication, so any process that can
connect can make the station transmit over the operator's call sign.  This
client refuses to connect to anything but a loopback address unless explicitly
overridden, and warns loudly when overridden.

Section 5.2.2 also bounds the number of queued messages to one, because
JS8Call's transmit queue cannot be flow controlled from the API and cannot
easily be cancelled by the operator.  That is a safety requirement.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import queue
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

log = logging.getLogger("ndas.js8")

PORT_JS8CALL = 2442
PORT_IMPROVED = 2242

#: Section 5.2.2: at most this many messages outstanding to JS8Call.
MAX_QUEUED = 1


class Js8Error(OSError):
    pass


@dataclass
class Decode:
    """An RX.DIRECTED event: a directed message addressed to this station."""
    frm: str
    to: str
    text: str
    snr: Optional[int] = None
    freq: Optional[int] = None
    offset: Optional[int] = None
    utc_ms: Optional[int] = None
    raw: Dict[str, Any] = field(default_factory=dict)


class Js8CallClient:
    """A reconnecting client for the JS8Call TCP JSON interface."""

    def __init__(self, host: str = "127.0.0.1", port: int = PORT_JS8CALL,
                 timeout: float = 5.0, allow_remote: bool = False) -> None:
        self._check_host(host, allow_remote)
        self.host, self.port, self.timeout = host, port, timeout
        self.sock: Optional[socket.socket] = None
        self._rx: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self._buf = b""
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._outstanding = 0
        self._lock = threading.Lock()
        self.station: Dict[str, Any] = {}
        self.stats = {"sent": 0, "received": 0, "reconnects": 0,
                      "dropped_full": 0, "non_ndas": 0}

    @staticmethod
    def _check_host(host: str, allow_remote: bool) -> None:
        try:
            is_loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            is_loopback = host in ("localhost", "localhost.localdomain")
        if is_loopback:
            return
        if not allow_remote:
            raise Js8Error(
                f"refusing to connect to {host}: the JS8Call API is "
                f"unauthenticated, so Section 11.2 requires it to listen only "
                f"on a loopback address. If the JS8Call instance is on another "
                f"host, tunnel the connection over SSH and point this client at "
                f"127.0.0.1. Pass allow_remote=True to override.")
        log.warning("connecting to a non-loopback JS8Call at %s: the API is "
                    "unauthenticated and anyone who can reach it can transmit "
                    "over your call sign", host)

    # ------------------------------------------------------------- connect

    def connect(self) -> None:
        self.close()
        try:
            self.sock = socket.create_connection((self.host, self.port),
                                                 self.timeout)
            self.sock.settimeout(0.5)
        except OSError as exc:
            self.sock = None
            raise Js8Error(
                f"cannot reach JS8Call at {self.host}:{self.port}: {exc}. "
                f"Enable the TCP API in JS8Call under File > Settings > "
                f"Reporting, and check the port ({PORT_JS8CALL} in JS8Call, "
                f"{PORT_IMPROVED} in JS8Call-improved).") from None
        self._buf = b""
        self._stop.clear()
        self._thread = threading.Thread(target=self._reader, daemon=True,
                                        name="js8-reader")
        self._thread.start()
        log.info("connected to JS8Call at %s:%d", self.host, self.port)

    def _reader(self) -> None:
        while not self._stop.is_set():
            try:
                data = self.sock.recv(8192)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                break
            self._buf += data
            while b"\n" in self._buf:
                line, self._buf = self._buf.split(b"\n", 1)
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    log.warning("unparseable line from JS8Call: %r", line[:120])
                    continue
                self.stats["received"] += 1
                self._dispatch(msg)
        log.info("JS8Call reader stopped")

    def _dispatch(self, msg: Dict[str, Any]) -> None:
        kind = msg.get("type", "")
        if kind == "STATION.STATUS":
            self.station.update(msg.get("params", {}))
            self.station["dial"] = msg.get("value", self.station.get("dial"))
        if kind in ("TX.FRAME", "TX.TEXT"):
            pass
        if kind == "RIG.PTT" and msg.get("value") == "off":
            with self._lock:
                self._outstanding = max(0, self._outstanding - 1)
        self._rx.put(msg)

    # ---------------------------------------------------------------- send

    def _send(self, kind: str, value: str = "",
              params: Optional[Dict[str, Any]] = None) -> None:
        if self.sock is None:
            raise Js8Error("not connected")
        payload = json.dumps({"type": kind, "value": value,
                              "params": params or {}}) + "\n"
        try:
            self.sock.sendall(payload.encode())
        except OSError as exc:
            raise Js8Error(f"send failed: {exc}") from None
        self.stats["sent"] += 1

    def send_directed(self, peer: str, body: str) -> bool:
        """Queue a directed message.  Returns False if the queue bound of
        Section 5.2.2 would be exceeded, which the caller must respect rather
        than retrying immediately."""
        with self._lock:
            if self._outstanding >= MAX_QUEUED:
                self.stats["dropped_full"] += 1
                log.info("not queueing: %d message(s) already outstanding",
                         self._outstanding)
                return False
            self._outstanding += 1
        self._send("TX.SEND_MESSAGE", f"{peer.upper()}: {body}")
        return True

    def get_status(self) -> None:
        self._send("STATION.GET_STATUS")

    def get_callsign(self, wait: float = 3.0) -> Optional[str]:
        """Read the configured call sign from JS8Call.

        Section 8 requires this rather than configuring a call sign
        separately, so the two cannot disagree, and Section 8 also requires
        verifying at startup that one is configured at all.
        """
        self.get_status()
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            msg = self.poll(timeout=0.25)
            if msg and msg.get("type") == "STATION.STATUS":
                call = msg.get("params", {}).get("CALLSIGN")
                if call:
                    return str(call).upper()
        return self.station.get("CALLSIGN")

    def set_freq(self, dial_hz: int, offset_hz: int = 1500) -> None:
        self._send("RIG.SET_FREQ", params={"DIAL": int(dial_hz),
                                           "OFFSET": int(offset_hz)})

    def set_speed(self, speed: str) -> None:
        """*speed* is one of the names in ipjs8.burst.SPEEDS."""
        self._send("MODE.SET_SPEED", params={"SPEED": speed.upper()})

    # ------------------------------------------------------------- receive

    def poll(self, timeout: float = 0.0) -> Optional[Dict[str, Any]]:
        """Next event, or None.  *timeout* of 0 does not block."""
        try:
            if timeout > 0:
                return self._rx.get(timeout=timeout)
            return self._rx.get_nowait()
        except queue.Empty:
            return None

    def poll_directed(self, timeout: float = 0.0) -> Optional[Decode]:
        """Return the next RX.DIRECTED event as a :class:`Decode`.

        Waits up to *timeout* in total, discarding the other event types that
        share the queue, rather than giving up as soon as one of them arrives
        first -- which it usually does, since JS8Call emits a STATION.STATUS on
        connection.
        """
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            msg = self.poll(max(0.0, remaining)) if timeout else self.poll()
            if msg is None:
                if timeout and remaining > 0:
                    continue
                return None
            if msg.get("type") == "RX.DIRECTED":
                p = msg.get("params", {})
                return Decode(frm=str(p.get("FROM", "")).upper(),
                              to=str(p.get("TO", "")).upper(),
                              text=str(msg.get("value", "")),
                              snr=p.get("SNR"), freq=p.get("DIAL"),
                              offset=p.get("OFFSET"), utc_ms=p.get("UTC"),
                              raw=msg)
            if timeout and remaining <= 0:
                return None

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def __enter__(self) -> "Js8CallClient":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()
