# NDAS reference implementation

IP over Morse code, JS8 and JTTY. Proof of concept for the three
Internet-Drafts in `../drafts`:

| document | what it specifies |
|---|---|
| `draft-pesce-ndas-morse-00` | NDAS, the adaptation sublayer, **plus** the Morse mapping |
| `draft-pesce-ndas-js8-00` | the JS8 mapping |
| `draft-pesce-ndas-jtty-00` | the JTTY mapping |

Where the code and the drafts disagree, the drafts govern — except about
JTTY itself, where WSJT-X governs.

## Status

Everything below runs today, on this machine, with no radio:

```
python3 tests/run_tests.py        # 23 tests
python3 tools/loopback.py         # two stations, real DSP, end to end
```

| component | state |
|---|---|
| NDAS framing, FCS, fragmentation, reassembly | complete, tested |
| Static-context header compression, rules 1–4 | complete, tested, exact round trip |
| Channel access, duty cycle, station identification | complete, tested |
| Authentication extension (HMAC-SHA-256/32) | complete, tested |
| Morse codec, alphabets, mapping | complete, tested |
| Morse modem (shaped CW tx, Goertzel rx, adaptive speed) | complete, tested with noise |
| JTTY source encoding (TEXT5, 34-bit payload) | complete, **matches both published golden vectors** |
| JTTY CRC-12, tail-biting R=1/2 K=10 codec | complete, tested |
| JTTY 4-GFSK modulator and demodulator | complete, measured to −11.9 dB |
| JS8 burst segmentation, base-32 codec | complete, tested |
| JS8Call JSON API client + simulator | complete, tested |
| JS8 J-NATIVE modem (LDPC 174,87) | **not implemented** — see drafts, JS8 Appendix A |
| TUN interface, PTT back ends, rigctld, HackRF | written, **untested on hardware** |

Nothing here has been on the air. See `docs/HARDWARE.md` for what to check
first when it is.

## Layout

```
ndas/          the bearer-independent sublayer (standard library only)
  bits.py      big-endian bit packing
  crc.py       CRC-16/CCITT, CRC-8/AUTOSAR, CRC-12/0x80F
  pdu.py       PDU formats and the control PDUs
  frag.py      fragmentation and reassembly
  compress.py  static-context header compression, rules 1-4
  inet.py      minimal IPv4/IPv6/UDP/TCP/ICMPv6 handling
  access.py    listen-before-transmit, duty cycle, identification
  auth.py      the authentication extension
  bearer.py    the bearer interface, plus a loopback bearer
  engine.py    the state machine and the traffic policy
  tun.py       Linux TUN interface
  ptt.py       null / serial RTS-DTR / CM108 / Pi GPIO / rigctld
  rig.py       Hamlib rigctld client
  audio.py     WAV, sound card, HackRF

ipmorse/       codec.py  mapping.py  modem.py  bearer.py
ipjtty/        source.py tbcc.py     modem.py  bearer.py
ipjs8/         burst.py  base32.py   api.py    fakejs8call.py  bearer.py

ndasd.py       the station daemon
tools/         loopback.py  alphabet_report.py  capacity.py
               jtty_snr.py  morse_snr.py
tests/         run_tests.py
docs/          HARDWARE.md  OPERATING.md
setup/         install-raspi.sh  ndasd@.service  99-ndas.rules
```

## Install

Only numpy is needed, and only for the modems.

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install numpy
pip install pyserial sounddevice     # optional: serial PTT, sound card
```

On a Raspberry Pi, `setup/install-raspi.sh` does this and the system packages.

## Try it

```sh
# the whole stack, both bearers, real modulation and demodulation
python3 tools/loopback.py -v

# add noise (SNR in a 2500 Hz reference bandwidth)
python3 tools/loopback.py --snr 6

# JTTY at its latent 50 baud rate: 25.4 bit/s
python3 tools/loopback.py --bearer jtty --nsps 240

# the Morse tables that appear in the draft's appendices
python3 tools/alphabet_report.py
python3 tools/capacity.py

# measured sensitivity
python3 tools/jtty_snr.py
python3 tools/morse_snr.py

# a station, transmitting nothing
python3 ndasd.py --call WB1FTL --peer W1AW --bearer morse --dry-run
```

`ndasd.py` refuses to transmit without `--i-am-licensed`. That is deliberate:
every emission is the operator's legal responsibility.

## Measured results

From `tools/jtty_snr.py` and `tools/morse_snr.py` on this implementation.
SNR is in a 2500 Hz reference bandwidth.

| bearer | rate | measured threshold |
|---|---|---|
| Morse, M-OPT16, 20 WPM | 7.11 bit/s | ≈ 0 dB for a 32-octet PDU; 90% at 0 dB for 2 octets |
| JTTY, 31.25 baud | 15.89 bit/s | −11.9 dB per frame (50%) |
| JTTY, 50 baud (latent) | 25.42 bit/s | not measured |
| JS8 Normal (published) | 4.27 bit/s | −24 dB |

Two things to take from that table. First, Morse has no forward error
correction, so a PDU succeeds only if every symbol does, and the success rate
falls off exponentially with PDU length — which is the quantitative argument
for a small MTU on a Morse link. Second, this JTTY demodulator is non-coherent
and simple; WSJT-X uses coherent block metrics, a list decoder and signal
subtraction, and should do several dB better.

## What is deliberately missing

- **Confidentiality.** Prohibited in the amateur service by most
  administrations. See the Morse draft, Sections 9.5 and 10.2.
- **Routing.** An NDAS link is point-to-point. Carry Bundle Protocol
  (RFC 9171) over it rather than routing IP across a mesh of them.
- **Working TCP.** It will not work well. The drafts explain why at length and
  recommend delay-tolerant networking instead.
