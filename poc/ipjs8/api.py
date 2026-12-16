"""JS8Call JSON API client.

draft-pesce-ndas-js8-00, "J-API" ("Interface").

JS8Call offers a newline-delimited JSON interface over TCP and UDP.  In the
source of both JS8Call and JS8Call-improved the default ports are 2442 for
TCP and 2242 for UDP, though some documentation gives 2242 for the interface
as a whole; the specification therefore requires the port and transport to be
configurable and forbids assuming either default.  This client speaks TCP.

The configured call sign, speed and dial frequency are read from JS8Call
(STATION.GET_CALLSIGN, MODE.GET_SPEED, RIG.GET_FREQ) rather than configured
separately, so the two cannot disagree.

"The JS8Call API Is Unauthenticated": any process that can connect can make
the station transmit over the operator's call sign.  This client refuses to
connect to anything but a loopback address unless explicitly overridden, and
warns loudly when overridden.

"Interface" also bounds the number of queued messages to one, because
JS8Call's transmit queue cannot be flow controlled from the API and cannot
easily be cancelled by the operator ("Transmit Queue Exhaustion").  That is a
safety requirement.  A queued message stays outstanding until the caller --
which watches RIG.PTT -- calls :meth:`Js8CallClient.tx_complete`, since one
message can span several frames and several keyings of the transmitter.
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

from .burst import SPEED_BY_SUBMODE, SPEEDS

log = logging.getLogger("ndas.js8")

#: Default ports in the source of JS8Call and JS8Call-improved alike.
PORT_TCP = 2442
PORT_UDP = 2242

#: "Interface": at most this many messages outstanding to JS8Call.
MAX_QUEUED = 1

#: JS8Call's end-of-message marker, which may trail decoded directed text.
EOM = "\u2662"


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

    def __init__(self, host: str = "127.0.0.1", port: int = PORT_TCP,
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
        self._replies: Dict[str, Dict[str, Any]] = {}
        self._cv = threading.Condition()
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
                f"unauthenticated, so the draft's security considerations "
                f"require it to listen only on a loopback address. If the "
                f"JS8Call instance is on another host, tunnel the connection "
                f"over SSH and point this client at 127.0.0.1. Pass "
                f"allow_remote=True to override.")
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
                f"Reporting, and check the port (by default {PORT_TCP} for "
                f"TCP and {PORT_UDP} for UDP).") from None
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
        params = msg.get("params", {}) or {}
        if kind == "STATION.STATUS":
            # Unprompted on changes of state; carries frequency and speed,
            # not the call sign.
            self.station.update(params)
        elif kind == "STATION.CALLSIGN":
            self.station["CALLSIGN"] = str(msg.get("value", "")).upper()
        elif kind == "MODE.SPEED":
            self.station["SPEED"] = params.get("SPEED")
        elif kind == "RIG.FREQ":
            self.station.update(params)
        with self._cv:
            self._replies[kind] = msg
            self._cv.notify_all()
        self._rx.put(msg)

    def ensure_connected(self) -> None:
        """Reconnect if the connection or its reader has gone away."""
        if self.sock is not None and self._thread is not None \
                and self._thread.is_alive():
            return
        self.stats["reconnects"] += 1
        log.warning("reconnecting to JS8Call at %s:%d", self.host, self.port)
        self.connect()

    def _request(self, kind: str, reply: str, wait: float) -> Optional[Dict[str, Any]]:
        with self._cv:
            self._replies.pop(reply, None)
        self._send(kind)
        deadline = time.monotonic() + wait
        with self._cv:
            while reply not in self._replies:
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._cv.wait(left)
            return self._replies[reply]

    # ---------------------------------------------------------------- send

    def _send(self, kind: str, value: str = "",
              params: Optional[Dict[str, Any]] = None) -> None:
        self.ensure_connected()
        payload = json.dumps({"type": kind, "value": value,
                              "params": params or {}}) + "\n"
        try:
            self.sock.sendall(payload.encode())
        except OSError as exc:
            # Unreliable local transport: drop the connection so the next
            # call reconnects, and report this one as failed.
            self.close()
            raise Js8Error(f"send failed: {exc}") from None
        self.stats["sent"] += 1

    def send_directed(self, peer: str, body: str) -> bool:
        """Queue a directed message.  Returns False if the queue bound of
        "Interface" would be exceeded, which the caller must respect rather
        than retrying immediately.

        The text submitted is ``<peercall> <body>``, with a space and no
        colon; JS8Call adds the sender's call sign itself.
        """
        with self._lock:
            if self._outstanding >= MAX_QUEUED:
                self.stats["dropped_full"] += 1
                log.info("not queueing: %d message(s) already outstanding",
                         self._outstanding)
                return False
            self._outstanding += 1
        try:
            self._send("TX.SEND_MESSAGE", f"{peer.upper()} {body}")
        except Js8Error:
            self.tx_complete()
            raise
        return True

    @property
    def outstanding(self) -> int:
        return self._outstanding

    def tx_complete(self) -> None:
        """The caller has seen the outstanding message finish (or given up
        on it); release its place in the queue bound."""
        with self._lock:
            self._outstanding = max(0, self._outstanding - 1)

    def get_status(self) -> None:
        """Ask for STATION.STATUS.  Not a source of the call sign: that
        message does not carry it."""
        self._send("STATION.GET_STATUS")

    def get_callsign(self, wait: float = 3.0) -> Optional[str]:
        """Read the configured call sign from JS8Call via
        STATION.GET_CALLSIGN.

        "Station Identification" requires verifying at startup that one is
        configured, and "Interface" requires reading it from JS8Call rather
        than configuring it separately.
        """
        msg = self._request("STATION.GET_CALLSIGN", "STATION.CALLSIGN", wait)
        if msg is not None:
            call = str(msg.get("value", "")).strip().upper()
            return call or None
        return self.station.get("CALLSIGN") or None

    def get_speed(self, wait: float = 3.0) -> Optional[str]:
        """The configured speed, as a name in ipjs8.burst.SPEEDS, via
        MODE.GET_SPEED."""
        msg = self._request("MODE.GET_SPEED", "MODE.SPEED", wait)
        raw = (msg or {}).get("params", {}).get("SPEED",
                                                self.station.get("SPEED"))
        return speed_name(raw)

    def get_freq(self, wait: float = 3.0) -> Optional[Dict[str, int]]:
        """Dial frequency and audio offset via RIG.GET_FREQ:
        {"DIAL": Hz, "FREQ": Hz, "OFFSET": Hz}."""
        msg = self._request("RIG.GET_FREQ", "RIG.FREQ", wait)
        if msg is None:
            return None
        p = msg.get("params", {})
        return {k: int(p[k]) for k in ("DIAL", "FREQ", "OFFSET") if k in p}

    def set_freq(self, dial_hz: int, offset_hz: int = 1500) -> None:
        self._send("RIG.SET_FREQ", params={"DIAL": int(dial_hz),
                                           "OFFSET": int(offset_hz)})

    def set_speed(self, speed: str) -> None:
        """*speed* is one of the names in ipjs8.burst.SPEEDS; JS8Call takes
        its numeric speed."""
        self._send("MODE.SET_SPEED",
                   params={"SPEED": SPEEDS[speed].submode})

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
                return decode_directed(msg)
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


# ------------------------------------------------------------------ helpers

def speed_name(raw: Any) -> Optional[str]:
    """JS8Call's numeric speed (or a name) to a name in SPEEDS."""
    if raw is None:
        return None
    try:
        return SPEED_BY_SUBMODE[int(raw)]
    except (ValueError, TypeError, KeyError):
        name = str(raw).strip().lower().replace(" ", "-")
        name = {"turbo": "js8-40", "ultra": "js8-60"}.get(name, name)
        return name if name in SPEEDS else None


def directed_body(text: str, frm: str = "", to: str = "") -> str:
    """The body of a decoded directed message.

    JS8Call reports it as ``<sendercall>: <peercall> <body>``, possibly with
    its end-of-message marker; strip the sender, the addressee and the
    marker, leaving ``ND...`` for NDAS traffic.
    """
    t = text.strip()
    if t.endswith(EOM):
        t = t[:-len(EOM)].rstrip()
    head, sep, rest = t.partition(":")
    if sep and (not frm or head.strip().upper() == frm.upper()) \
            and " " not in head.strip():
        t = rest.strip()
    first, _, rest = t.partition(" ")
    if to and first.upper() == to.upper():
        t = rest.strip()
    return t


def decode_directed(msg: Dict[str, Any]) -> Decode:
    p = msg.get("params", {}) or {}
    frm = str(p.get("FROM", "")).upper()
    to = str(p.get("TO", "")).upper()
    raw_text = p.get("TEXT") or msg.get("value", "")
    return Decode(frm=frm, to=to, text=directed_body(str(raw_text), frm, to),
                  snr=p.get("SNR"), freq=p.get("DIAL"),
                  offset=p.get("OFFSET"), utc_ms=p.get("UTC"), raw=msg)


def ptt_state(msg: Dict[str, Any]) -> Optional[bool]:
    """True/False for a RIG.PTT event keying/unkeying, else None."""
    if msg.get("type") != "RIG.PTT":
        return None
    p = msg.get("params", {}) or {}
    if "PTT" in p:
        return bool(p["PTT"])
    return str(msg.get("value", "")).strip().lower() in ("on", "true", "1")
