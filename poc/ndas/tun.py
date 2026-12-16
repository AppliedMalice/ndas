"""Linux TUN interface.

Presents the NDAS link to the host as a point-to-point network interface.
draft-pesce-ndas-morse-00 Section 4.1 and 5.10.

Section 4.8 forbids running ARP or IPv6 Neighbor Discovery over an NDAS
link, so a TUN (layer 3) device is used rather than a TAP, and the peer's
addresses are configured statically.  :meth:`Tun.configure` additionally
disables the kernel's Neighbor Discovery behaviour on the interface, because
Neighbor Unreachability Detection would otherwise tear down a working link
during an ionospheric fade.
"""

from __future__ import annotations

import fcntl
import os
import struct
import subprocess
import sys
from typing import List, Optional

# <linux/if_tun.h>
TUNSETIFF = 0x400454CA
IFF_TUN = 0x0001
IFF_NO_PI = 0x1000


class TunError(OSError):
    pass


class Tun:
    """A TUN device.

    Reading returns one IP datagram; writing injects one.  With IFF_NO_PI
    there is no 4-octet packet-information prefix, so what is read is exactly
    the datagram.
    """

    def __init__(self, name: str = "ndas0", mtu: int = 128) -> None:
        if not sys.platform.startswith("linux"):
            raise TunError(
                f"TUN is Linux-only; this is {sys.platform}. "
                f"Use the loopback harness (tools/loopback.py) to test the "
                f"protocol without a TUN device.")
        self.name = name
        self.mtu = mtu
        try:
            self.fd = os.open("/dev/net/tun", os.O_RDWR)
        except FileNotFoundError:
            raise TunError("/dev/net/tun is missing; load the tun module "
                           "(modprobe tun)") from None
        except PermissionError:
            raise TunError("/dev/net/tun needs CAP_NET_ADMIN; run as root or "
                           "grant the capability") from None
        ifr = struct.pack("16sH22s", name.encode(), IFF_TUN | IFF_NO_PI, b"")
        try:
            got = fcntl.ioctl(self.fd, TUNSETIFF, ifr)
        except OSError as exc:
            os.close(self.fd)
            raise TunError(f"TUNSETIFF failed for {name}: {exc}") from None
        self.name = got[:16].rstrip(b"\x00").decode()

    # ------------------------------------------------------------ plumbing

    def _ip(self, *args: str) -> None:
        cmd = ["ip", *args]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode:
            raise TunError(f"{' '.join(cmd)}: {r.stderr.strip()}")

    def configure(self, local: Optional[str] = None, peer: Optional[str] = None,
                  local6: Optional[str] = None, peer6: Optional[str] = None,
                  routes: Optional[List[str]] = None) -> None:
        """Bring the interface up with static addressing.

        *local* and *peer* are IPv4 addresses without a prefix length;
        *local6* and *peer6* their IPv6 equivalents.  *routes* are extra
        prefixes to point at the interface, which a gateway needs and a host
        does not.
        """
        self._ip("link", "set", "dev", self.name, "mtu", str(self.mtu))
        if local and peer:
            self._ip("addr", "add", f"{local}/32", "peer", f"{peer}/32",
                     "dev", self.name)
        if local6 and peer6:
            self._ip("-6", "addr", "add", f"{local6}/128", "dev", self.name)
        self._ip("link", "set", "dev", self.name, "up")
        if local6 and peer6:
            self._ip("-6", "route", "add", f"{peer6}/128", "dev", self.name)
        for r in routes or []:
            self._ip("route", "add", r, "dev", self.name)
        self.harden()

    def harden(self) -> None:
        """Turn off the kernel behaviour that an NDAS link cannot tolerate.

        Section 4.8 and 5.12: Neighbor Discovery must not run, and link state
        must survive an outage of hours.  Forwarding is left off; Section 8.6
        requires it to be enabled only deliberately.
        """
        settings = {
            f"net.ipv6.conf.{self.name}.accept_ra": "0",
            f"net.ipv6.conf.{self.name}.autoconf": "0",
            f"net.ipv6.conf.{self.name}.accept_dad": "0",
            f"net.ipv6.conf.{self.name}.router_solicitations": "0",
            f"net.ipv4.conf.{self.name}.arp_ignore": "8",
            f"net.ipv4.conf.{self.name}.arp_announce": "2",
            f"net.ipv4.conf.{self.name}.forwarding": "0",
            f"net.ipv6.conf.{self.name}.forwarding": "0",
        }
        for key, value in settings.items():
            subprocess.run(["sysctl", "-wq", f"{key}={value}"],
                           capture_output=True)

    # ------------------------------------------------------------------ io

    def read(self) -> bytes:
        """One IP datagram.  Blocks."""
        return os.read(self.fd, max(self.mtu, 2048))

    def write(self, pkt: bytes) -> int:
        return os.write(self.fd, pkt)

    def fileno(self) -> int:
        return self.fd

    def close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass

    def __enter__(self) -> "Tun":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class LoopbackTun:
    """A TUN stand-in for testing on any platform.

    Datagrams written to one end are readable from the other, so two NDAS
    instances can be wired together without kernel support or privileges.
    """

    def __init__(self, name: str = "loop0", mtu: int = 128) -> None:
        self.name, self.mtu = name, mtu
        self.inbox: List[bytes] = []
        self.outbox: List[bytes] = []

    def read(self) -> bytes:
        return self.inbox.pop(0) if self.inbox else b""

    def write(self, pkt: bytes) -> int:
        self.outbox.append(pkt)
        return len(pkt)

    def pending(self) -> bool:
        return bool(self.inbox)

    def inject(self, pkt: bytes) -> None:
        """Offer a datagram as if the host had sent it."""
        self.inbox.append(pkt)

    def close(self) -> None:
        pass
