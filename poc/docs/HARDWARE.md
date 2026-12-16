# Hardware notes

Nothing in this implementation has been on the air. This is what to check
first, and the reasoning behind the choices, so that the first real test is a
short one.

## The two stations

The drafts assume a pair, so that both directions can be exercised.

### Station A — HackRF One or HackRF Pro

| | |
|---|---|
| Frequency | HackRF One 1 MHz–6 GHz usable; HackRF Pro 100 kHz–6 GHz, tunable to 7.1 GHz |
| Sample rate | up to 20 Msps, 8-bit I/Q over USB (Pro adds a 16-bit extended-precision mode) |
| Reference | HackRF Pro has a TCXO; HackRF One does not |
| Output | roughly −10 dBm. **Not** a transmitter on its own. |
| Duplex | half duplex. Transmit and receive cannot overlap. |

Three things matter for HF work and none of them is optional:

1. **A low-pass filter.** The HackRF's output is not harmonically clean.
   Transmitting on 20 m without a filter puts energy on 10 m, 6 m and above.
   A 30 MHz low-pass filter costs little and is a condition of lawful
   operation under the spurious-emission limits.
2. **An amplifier.** −10 dBm is 0.1 mW. A 1 W HF amplifier makes the link
   possible; the HackRF alone will not cross a room at HF.
3. **The sample-rate floor.** `hackrf_transfer` will not run below about
   2 Msps, so `ndas/audio.py` upsamples the audio-rate baseband by an integer
   factor. That is wasteful and works.

The HackRF Pro's TCXO matters for JS8, which needs UTC to about a second, and
not at all for Morse or JTTY, which need no shared clock.

### Station B — Baofeng UV-5R with a control cable

A UV-5R has no CAT control, so frequency and mode are set by hand and the
software only keys it. Two ways:

- **DigiRig Mobile** with the Kenwood two-pin (K1) cable. PTT is the serial
  port's RTS line: `--ptt serial --ptt-device /dev/ttyUSB0 --ptt-line rts`.
  The DigiRig also provides the audio codec, so one USB cable carries audio
  both ways and PTT.
- **DigiRig Lite** or an all-in-one cable, which has no serial port and keys
  through GPIO 3 of its CM108 audio codec:
  `--ptt cm108 --ptt-device /dev/hidraw0 --ptt-gpio 3`.

The UV-5R is a VHF/UHF radio, so this station tests the protocol over a short
path, not the intercontinental propagation the drafts are about. That is still
the right first test: it exercises PTT timing, audio levels and turnaround
with no propagation variable.

**Morse on a UV-5R is emission J2A, not A1A** — an audio tone through an FM or
SSB transmitter, not a keyed carrier. The drafts prefer a true CW mode where
one exists (Morse draft, Section 6.4). On FM the tone is fine; the throughput
is the same and the weak-signal advantage of CW is lost.

### Station C — any rig with CAT control

`--ptt rigctld --rigctld 127.0.0.1:4532`, with `rigctld` started separately:

```sh
rigctld -m 1 -t 4532                        # dummy rig, for testing
rigctld -m 2028 -r /dev/ttyUSB0 -s 38400    # a real transceiver
rigctl -m 1 -t 4532 f                       # check it answers
```

`ndasd.py --rigctld ... --freq 14078000 --mode CW` sets frequency and mode at
startup. Use `CW` for Morse and `PKTUSB` for JTTY and JS8.

## Raspberry Pi

A Pi 4 or 5 is comfortable. A Pi Zero 2 W will run the Morse and JS8 paths;
the JTTY Viterbi decoder is about 2 ms per frame on a laptop and will be
several times that on a Zero, which is still far inside the 1.888 s frame.

`setup/install-raspi.sh` installs the packages and the udev rule. The udev rule
matters: `/dev/hidraw*` is root-only by default, so CM108 PTT fails with a
permission error until it is in place.

For a directly keyed transmitter, `--ptt gpio --ptt-gpio 17` drives a GPIO pin
through libgpiod. **Do not key a transmitter directly from a GPIO pin.** Use an
optoisolator or a small relay; a Pi GPIO pin is 3.3 V at a few milliamps and
the keying line of a transceiver is not.

## Things to check in order

1. `python3 tests/run_tests.py` — 23 tests, no hardware.
2. `python3 tools/loopback.py` — the whole stack, no hardware.
3. **Audio into a dummy load.** `--audio-out ./tx` writes WAV files. Look at
   one. The envelope should have 6 ms edges and no clicks.
4. **PTT alone.** `--dry-run` with a real PTT back end will not key; instead
   use a two-line Python script calling `open_ptt(...)` and `key(True)`,
   and confirm the radio transmits and then stops.
5. **One station to itself**, receiver tuned to the transmitter, lowest power,
   dummy load, filter fitted. This catches level and turnaround problems with
   no propagation variable.
6. **Two stations across a room.**
7. **Only then, an antenna.**

## Audio levels

The single most common cause of a mode not decoding is transmit audio driving
the radio into compression. Set the level so the radio's ALC is barely moving.
For JTTY and JS8 the waveform is constant-amplitude, so any compression is
pure distortion with no benefit.

On receive, the Goertzel detector in `ipmorse/modem.py` and the correlators in
`ipjtty/modem.py` both expect a signal well inside the sound card's range.
Clipping destroys the timing estimate the Morse decoder depends on.
