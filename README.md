# IP over Morse code, JS8 and JTTY

Three Internet-Drafts for the IETF, and a working reference implementation.

A practical answer to the question RFC 1149 asked as a joke: what would it
actually take to run IP over a bearer delivering a few bits per second, over
intercontinental distances, with no infrastructure of any kind?

The drafts cover IPv4 only. IPv6 requires every link to carry 1280-octet
packets, which is about 24 minutes of Morse per datagram; the Morse draft's
"Scope and Non-Goals" section explains why IPv6 is left to future work.

**Picking this up cold?** Read [`HANDOFF.md`](HANDOFF.md) first — it is the
session record: every decision and why, what was measured, what is still open,
and how to rebuild the environment on a new machine.

## The documents

| draft | intended status | what it specifies |
|---|---|---|
| [`draft-pesce-ndas-morse-00`](drafts/draft-pesce-ndas-morse-00.txt) | Experimental | **NDAS**, the Narrowband Datagram Adaptation Sublayer — framing, compression, fragmentation, channel access, regulatory and security analysis — **plus** the Morse mapping |
| [`draft-pesce-ndas-js8-00`](drafts/draft-pesce-ndas-js8-00.txt) | Experimental | the JS8 mapping |
| [`draft-pesce-ndas-jtty-00`](drafts/draft-pesce-ndas-jtty-00.txt) | Experimental | the JTTY mapping (WSJT-X 3.2) |

The Morse document is the anchor: it holds the terminology, the sublayer and
the IANA registries the other two draw from. They are intended to advance as a
cluster.

```sh
cd drafts && make        # build .txt and .html with xml2rfc
cd drafts && make check  # pre-submission sanity check
```

## The implementation

`poc/` is a complete, tested reference implementation in Python. It needs
numpy, and only for the modems.

```sh
python3 -m venv .venv && .venv/bin/pip install numpy
cd poc
../.venv/bin/python tests/run_tests.py     # 105 tests
../.venv/bin/python tools/loopback.py      # two stations, real DSP, end to end
```

The loopback harness carries a real IP datagram between two stations through
the whole stack — header compression, fragmentation, framing, the frame check
sequence, actual modulation, additive noise, actual demodulation — and checks
that what arrives is byte-for-byte what was sent. On all three bearers. With
no radio and no licence.

See [`poc/README.md`](poc/README.md) for the layout and what is and is not
implemented, [`poc/docs/HARDWARE.md`](poc/docs/HARDWARE.md) before connecting
a radio, and [`poc/docs/OPERATING.md`](poc/docs/OPERATING.md) before
transmitting.

## What the numbers look like

Rates are while transmitting; halve for one direction of a symmetric link.
Sensitivity is in a 2500 Hz reference bandwidth.

| bearer | rate | needs a clock? | sensitivity |
|---|---|---|---|
| Morse, M-OPT16, 20 WPM | 7.11 bit/s | no | ≈ 0 dB measured, 32-octet PDU |
| Morse, hexadecimal, 20 WPM | 4.64 bit/s | no | — |
| JS8 Normal | 4.27 bit/s | **yes, to ~1 s** | −24 dB published |
| JS8 40 | 10.67 bit/s | yes | −18 dB published |
| JTTY, 31.25 baud | 15.89 bit/s | no | −15.9 dB measured (WSJT-X decoder) |
| JTTY, 50 baud (latent) | 25.42 bit/s | no | not measured |

A 43-octet UDP datagram, compressed by rule 1 and sent over Morse at 20 WPM,
takes **21.0 seconds**. Uncompressed it takes 41.8.

## Four results worth the reading time

**Hexadecimal is the wrong encoding for Morse.** It is the obvious choice and
the one RFC 1149 used, and it discards a third of the channel's capacity before
any coding inefficiency: six of its sixteen characters are digits, and digits
are the most expensive characters in the code. Choosing the sixteen *cheapest*
characters instead cuts keying time by 35% for the same four bits per symbol.

**More bits per symbol does not help.** The thirty-two cheapest characters
cost 2.3875 dot units per bit against 2.3438 for the sixteen cheapest — the
characters you must add to reach thirty-two cost slightly more than the fifth
bit is worth. The information-theoretic ceiling for standard Morse is 0.50886
bit per dot unit, and a plain fixed-length sixteen-character alphabet reaches
83.8% of it. A variable-length Varn code gets to 87.1% and is not worth the
complexity.

**Morse's lack of forward error correction sets the MTU.** A PDU succeeds only
if every symbol does, so the success rate falls off exponentially with length:
at 0 dB a 2-octet PDU gets through 90% of the time and a 32-octet PDU 30%.
Halving the PDU size raises the success rate to roughly its square root
(30% becomes about 55%). This is measured, not
assumed.

**TCP will not work, and that is structural.** The round-trip time is 60–120
seconds against a one-second minimum retransmission timeout, so the first
segment is retransmitted before the original finishes sending; and loss from
an ionospheric fade is read as congestion. The right answer is Bundle Protocol
version 7 (RFC 9171), where a twelve-hour propagation outage is an ordinary
scheduled contact rather than a failure.

## The parts that are not about radio

Two problems turned out to matter more than the signal processing.

**An IP tunnel is content-agnostic; amateur radio is not.** Put an NDAS
interface in a general routing table and within minutes it carries
operating-system telemetry, update checks and certificate revocation traffic —
all third-party communications in which a commercial party has a pecuniary
interest, all prohibited. The operator is in violation without having done
anything deliberately. So the drafts require an allow-list traffic policy and
logging sufficient to answer a regulatory enquiry, and the implementation
defaults to forwarding nothing.

**There is no confidentiality and there must not be.** Most administrations
prohibit obscuring the meaning of an amateur transmission, so the drafts
specify integrity and optional authentication and no encryption at all, and
say plainly that a deployment needing confidentiality must use a different
radio service. Everything that crosses one of these links — every address,
hostname and payload — is public to anyone within propagation range.

## Before any of this goes on the air

Nothing here has been transmitted. You need an amateur licence with privileges
for the band and emission; the daemon refuses to transmit without an explicit
assertion of one, and refuses to start with an example call sign. A HackRF
needs a 30 MHz low-pass filter and an amplifier for HF. A transmitter must
never be keyed directly from a Raspberry Pi GPIO pin.

## Status and what is next

The drafts are individual submissions, not adopted by any IETF working group.
As of 2026-12-16 all three Open Issues sections are empty. What remains is
testing, recorded in each draft's Implementation Status section: only one
implementation exists, nothing has been on the air, J-NATIVE has not met a
real JS8Call (its LDPC modem is not implemented), J-API throughput is computed
from JS8Call's encoder rather than measured, and the JTTY parameters are
verified against the WSJT-X 3.2.0-rc1 release candidate, there being no
general release with JTTY yet.

`notes/ietf-process-and-format.md` records how IETF submission works and
`notes/radio-modes-research.md` has every mode parameter with its source.
[`HANDOFF.md`](HANDOFF.md) has the decisions, the measurements and the open
items in one place.

## License

The reference implementation and the other files in this repository are
licensed under the Apache License, Version 2.0; see [`LICENSE`](LICENSE).
The Internet-Drafts in `drafts/` are submitted to the IETF and are subject to
the IETF Trust's Legal Provisions (BCP 78 and BCP 79), as stated in each draft.
