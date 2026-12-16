#!/bin/sh
# Install the NDAS proof of concept's dependencies on Raspberry Pi OS.
#
# Usage:  sudo sh setup/install-raspi.sh
#
# Installs only what the implementation actually uses.  Everything except
# numpy is optional and is needed for one specific back end.
set -eu

if [ "$(id -u)" != 0 ]; then
    echo "run this with sudo" >&2
    exit 1
fi

HERE=$(cd "$(dirname "$0")/.." && pwd)
echo "installing for $HERE"

apt-get update
apt-get install -y \
    python3 python3-venv python3-pip \
    python3-numpy \
    python3-serial \
    python3-libgpiod \
    libportaudio2 \
    hamlib-utils \
    hackrf

# sounddevice is not packaged on every release, so take it from pip into a
# virtual environment that can still see the system numpy.
python3 -m venv --system-site-packages "$HERE/.venv"
"$HERE/.venv/bin/pip" install --quiet --upgrade pip
"$HERE/.venv/bin/pip" install --quiet sounddevice || \
    echo "warning: sounddevice not installed; the sound-card back ends will not work"

# The TUN module, needed for the network interface.
modprobe tun || true
grep -q '^tun$' /etc/modules 2>/dev/null || echo tun >> /etc/modules

# CM108 PTT writes to a hidraw device, which is root-only by default.
install -m 0644 "$HERE/setup/99-ndas.rules" /etc/udev/rules.d/99-ndas.rules
udevadm control --reload-rules
udevadm trigger

cat <<'MSG'

Installed.  Next:

  cd $HERE
  .venv/bin/python tests/run_tests.py
  .venv/bin/python tools/loopback.py

Add your user to the groups the back ends need, then log out and in:

  sudo usermod -aG dialout,audio,plugdev,gpio $SUDO_USER

Read docs/HARDWARE.md before connecting a radio.  In particular: a HackRF
needs a 30 MHz low-pass filter and an amplifier for HF, and a transmitter
must never be keyed directly from a GPIO pin.
MSG
