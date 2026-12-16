"""Hamlib rigctld client.

A minimal client for the text protocol Hamlib's ``rigctld`` speaks on TCP port
4532.  Only what an NDAS station needs: push-to-talk, frequency, mode, and the
signal strength reading that the bearer-selection advice of
draft-pesce-ndas-jtty-00, "Choosing Among the Three Bearers", depends on.

Start the daemon separately, for example:

    rigctld -m 1 -t 4532                      # dummy rig, for testing
    rigctld -m 2028 -r /dev/ttyUSB0 -s 38400  # a real transceiver
"""

from __future__ import annotations

import logging
import socket
from typing import Optional

log = logging.getLogger("ndas.rig")


class RigError(OSError):
    pass


class Rigctld:
    """A connection to rigctld.  Reconnects on demand."""

    def __init__(self, host: str = "127.0.0.1", port: int = 4532,
                 timeout: float = 2.0) -> None:
        self.host, self.port, self.timeout = host, port, timeout
        self.sock: Optional[socket.socket] = None
        self._connect()

    def _connect(self) -> None:
        try:
            self.sock = socket.create_connection((self.host, self.port),
                                                 self.timeout)
            self.sock.settimeout(self.timeout)
        except OSError as exc:
            self.sock = None
            raise RigError(
                f"cannot reach rigctld at {self.host}:{self.port}: {exc}. "
                f"Start it with 'rigctld -m 1 -t 4532' for a dummy rig."
            ) from None

    def _cmd(self, text: str) -> str:
        """Send a command and return its reply, reconnecting once on failure."""
        for attempt in (0, 1):
            if self.sock is None:
                self._connect()
            try:
                self.sock.sendall((text + "\n").encode())
                data = self.sock.recv(4096).decode(errors="replace")
                return data.strip()
            except OSError as exc:
                self.sock = None
                if attempt:
                    raise RigError(f"rigctld command {text!r} failed: {exc}") \
                        from None
        return ""

    @staticmethod
    def _check(reply: str, what: str) -> None:
        # rigctld answers a 'set' with "RPRT n"; n == 0 means success.
        if reply.startswith("RPRT "):
            code = reply.split()[1]
            if code != "0":
                raise RigError(f"{what}: rigctld returned RPRT {code}")

    # ----------------------------------------------------------------- ptt

    def set_ptt(self, on: bool) -> None:
        self._check(self._cmd(f"T {1 if on else 0}"), "set_ptt")

    def get_ptt(self) -> bool:
        return self._cmd("t").splitlines()[0].strip() == "1"

    # ----------------------------------------------------------- frequency

    def set_freq(self, hz: float) -> None:
        self._check(self._cmd(f"F {int(hz)}"), "set_freq")

    def get_freq(self) -> float:
        return float(self._cmd("f").splitlines()[0].strip())

    def set_mode(self, mode: str = "CW", passband: int = 0) -> None:
        """*mode* is a Hamlib name: CW, USB, LSB, PKTUSB, RTTY, and so on.

        The Morse draft's "Keying" prefers a true CW mode over an audio tone
        through SSB,
        which is why the Morse mapping defaults to CW and the JS8 and JTTY
        mappings to PKTUSB.
        """
        self._check(self._cmd(f"M {mode} {passband}"), "set_mode")

    def get_mode(self) -> tuple[str, int]:
        lines = self._cmd("m").splitlines()
        return (lines[0].strip(), int(lines[1].strip()) if len(lines) > 1 else 0)

    # -------------------------------------------------------------- levels

    def get_strength(self) -> Optional[int]:
        """Received signal strength in dB relative to S9, or None.

        Used for the measured-conditions bearer selection of
        draft-pesce-ndas-jtty-00, "Choosing Among the Three Bearers".
        """
        try:
            return int(self._cmd("l STRENGTH").splitlines()[0].strip())
        except (RigError, ValueError, IndexError):
            return None

    def set_power(self, fraction: float) -> None:
        """Transmit power as a fraction of maximum, 0.0 to 1.0."""
        if not 0.0 <= fraction <= 1.0:
            raise RigError("power fraction must be 0.0 to 1.0")
        self._check(self._cmd(f"L RFPOWER {fraction:.3f}"), "set_power")

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None
