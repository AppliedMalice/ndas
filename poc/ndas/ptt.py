"""Push-to-talk and keying back ends.

draft-pesce-ndas-morse-00, "Keying" and "Reference Implementation".

Four back ends cover the hardware in the proof of concept:

  serial     RTS or DTR on a USB serial adapter.  This is how a DigiRig
             Mobile and most home-built interfaces key a transceiver, and how
             a Baofeng UV-5R is keyed through a Kenwood two-pin cable.
  cm108      The GPIO pin of a CM108-class USB audio codec, as used by a
             DigiRig Lite and an All-In-One-Cable.  GPIO 3 is the common
             choice for push-to-talk.
  gpio       A Raspberry Pi GPIO pin, for a directly keyed transmitter.
  rigctld    Hamlib's network daemon, which covers any rig with CAT control.
  null       Logs only.  The default, so that nothing transmits by accident.

Every back end implements the same two-method interface and the same safety
rule from "Channel Access": :meth:`Ptt.inhibit` stops transmission
immediately and cannot be overridden except by :meth:`release`.
"""

from __future__ import annotations

import logging
import os
import struct
import time
from typing import Optional

log = logging.getLogger("ndas.ptt")


class PttError(OSError):
    pass


class Ptt:
    """Base class.  Enforces the transmit inhibit of "Channel Access"."""

    name = "null"

    def __init__(self) -> None:
        self._on = False
        self._inhibited = False
        self.transmitted_seconds = 0.0
        self._since: Optional[float] = None

    # ------------------------------------------------------------- override

    def _set(self, on: bool) -> None:
        """Back ends implement this."""
        log.debug("ptt %s -> %s", self.name, "ON" if on else "OFF")

    # ---------------------------------------------------------------- public

    def key(self, on: bool) -> None:
        """Assert or release push-to-talk.

        A keying request while inhibited is refused, not queued: "Channel
        Access" requires the station to cease transmitting within one
        character of the inhibit being asserted, and an implementation that
        resumed on its own afterwards would violate the operator's control of
        the station.
        """
        if on and self._inhibited:
            raise PttError("transmit is inhibited by the operator")
        if on == self._on:
            return
        self._set(on)
        self._on = on
        now = time.monotonic()
        if on:
            self._since = now
        elif self._since is not None:
            self.transmitted_seconds += now - self._since
            self._since = None

    def inhibit(self) -> None:
        """Stop transmitting now and refuse further keying."""
        self._inhibited = True
        if self._on:
            try:
                self._set(False)
            finally:
                self._on = False
                if self._since is not None:
                    self.transmitted_seconds += time.monotonic() - self._since
                    self._since = None
        log.warning("ptt %s inhibited", self.name)

    def release(self) -> None:
        self._inhibited = False
        log.info("ptt %s inhibit released", self.name)

    @property
    def keyed(self) -> bool:
        return self._on

    @property
    def inhibited(self) -> bool:
        return self._inhibited

    def close(self) -> None:
        try:
            self.key(False)
        except PttError:
            pass

    def __enter__(self) -> "Ptt":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class NullPtt(Ptt):
    """Logs without touching hardware.  The default."""
    name = "null"


class SerialPtt(Ptt):
    """RTS or DTR on a serial port.

    Used by the DigiRig Mobile, which Hamlib configures as
    ``PTT /dev/ttyUSB0 RTS``.  Requires pyserial.
    """

    name = "serial"

    def __init__(self, device: str = "/dev/ttyUSB0", line: str = "rts",
                 invert: bool = False) -> None:
        super().__init__()
        try:
            import serial
        except ImportError:
            raise PttError("the serial back end needs pyserial "
                           "(pip install pyserial)") from None
        if line not in ("rts", "dtr"):
            raise PttError("line must be rts or dtr")
        self.line, self.invert = line, invert
        try:
            self.port = serial.Serial(device)
        except Exception as exc:
            raise PttError(f"cannot open {device}: {exc}") from None
        self._set(False)

    def _set(self, on: bool) -> None:
        v = (not on) if self.invert else on
        if self.line == "rts":
            self.port.rts = v
        else:
            self.port.dtr = v

    def close(self) -> None:
        super().close()
        try:
            self.port.close()
        except Exception:
            pass


class Cm108Ptt(Ptt):
    """A GPIO pin on a CM108-class USB audio codec.

    The DigiRig Lite and several all-in-one cables key this way.  The codec
    exposes a HID device; a four-octet report sets the GPIO state.  GPIO 3 is
    the usual push-to-talk pin, which is why it is the default here and in
    Hamlib's ``--ptt cm108`` option.
    """

    name = "cm108"

    def __init__(self, device: str = "/dev/hidraw0", gpio: int = 3) -> None:
        super().__init__()
        if not 1 <= gpio <= 8:
            raise PttError("CM108 GPIO is 1 to 8")
        self.gpio = gpio
        try:
            self.fd = os.open(device, os.O_WRONLY)
        except FileNotFoundError:
            raise PttError(f"{device} is missing") from None
        except PermissionError:
            raise PttError(
                f"{device} needs write permission; add a udev rule such as\n"
                f'  SUBSYSTEM=="hidraw", ATTRS{{idVendor}}=="0d8c", '
                f'MODE="0666"') from None
        self._set(False)

    def _set(self, on: bool) -> None:
        mask = 1 << (self.gpio - 1)
        # CM108 HID output report: [0, mask, state, 0]
        report = struct.pack("BBBB", 0, mask, mask if on else 0, 0)
        os.write(self.fd, report)

    def close(self) -> None:
        super().close()
        try:
            os.close(self.fd)
        except OSError:
            pass


class GpioPtt(Ptt):
    """A Raspberry Pi GPIO pin, via the libgpiod sysfs successor.

    Uses the character device interface through the ``gpiod`` Python module
    where available, since sysfs GPIO is deprecated.
    """

    name = "gpio"

    def __init__(self, pin: int = 17, chip: str = "gpiochip0",
                 active_low: bool = False) -> None:
        super().__init__()
        self.pin, self.active_low = pin, active_low
        try:
            import gpiod
        except ImportError:
            raise PttError("the gpio back end needs python3-libgpiod "
                           "(apt install python3-libgpiod)") from None
        self._gpiod = gpiod
        try:
            self.chip = gpiod.Chip(chip)
            self.line = self.chip.get_line(pin)
            self.line.request(consumer="ndas",
                              type=gpiod.LINE_REQ_DIR_OUT,
                              default_vals=[1 if active_low else 0])
        except Exception as exc:
            raise PttError(f"cannot claim {chip} line {pin}: {exc}") from None

    def _set(self, on: bool) -> None:
        self.line.set_value(int(on != self.active_low))

    def close(self) -> None:
        super().close()
        try:
            self.line.release()
        except Exception:
            pass


class RigctldPtt(Ptt):
    """Push-to-talk through Hamlib's rigctld.

    Covers any transceiver Hamlib supports, which is the right choice where
    the rig has CAT control.  See :mod:`ndas.rig` for frequency and mode
    control over the same connection.
    """

    name = "rigctld"

    def __init__(self, host: str = "127.0.0.1", port: int = 4532,
                 timeout: float = 2.0) -> None:
        super().__init__()
        from .rig import Rigctld
        self.rig = Rigctld(host, port, timeout)
        self._set(False)

    def _set(self, on: bool) -> None:
        self.rig.set_ptt(on)

    def close(self) -> None:
        super().close()
        self.rig.close()


BACKENDS = {
    "null": NullPtt,
    "serial": SerialPtt,
    "cm108": Cm108Ptt,
    "gpio": GpioPtt,
    "rigctld": RigctldPtt,
}


def open_ptt(spec: str = "null", **kw) -> Ptt:
    """Open a back end by name.

    >>> open_ptt("null").name
    'null'
    """
    try:
        cls = BACKENDS[spec]
    except KeyError:
        raise PttError(f"unknown PTT back end {spec!r}; "
                       f"choose from {', '.join(BACKENDS)}") from None
    return cls(**kw)
