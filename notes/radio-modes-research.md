# Radio mode research notes

Gathered 2026-10-07. These are the parameters the three drafts depend on.
Re-verify the JTTY ones before trusting them: the mode is new and still in a
release candidate.

## Morse — ITU-R M.1677-1 (10/2009)

26 letters, 10 figures, 16 punctuation marks, procedure signals.

| interval | dot units |
|---|---|
| dot | 1 |
| dash | 3 |
| gap between elements | 1 |
| gap between characters | 3 |
| gap between words | 7 |

Speed is calibrated on "PARIS" plus its trailing word gap = exactly 50 units,
so one unit = 1200/WPM milliseconds. Character cost including the following
inter-character gap is `2n + 2d + 2` for n elements of which d are dashes:
4 u for E, 22 u for the figure 0.

Capacity (Shannon 1948, unequal symbol costs): the root of
`sum r^-c_i = 1` gives 0.50886 bit/u over the 36 letters and figures, i.e.
8.48 bit/s at 20 WPM. Computed by `poc/tools/capacity.py`.

Ambiguous patterns that matter for framing: `.-.-.` is both `<AR>` and `+`;
`-.-.-` is both `<CT>` and `<KA>`; `-...-` is both `<BT>` and `=`.

## JS8 — JS8Call (Jordan Sherer, KN4CRD)

Same waveform construction as FT8: 79 symbols of 8-FSK, three 7-symbol Costas
sync arrays at symbols 1–7, 37–43 and 73–79, leaving 58 data symbols carrying
3 bits each = 174.

Information content 75 bits. CRC-12 (polynomial 0xC06, final XOR 42) then
LDPC(174,87). FT8 differs: CRC-14 with LDPC(174,91).

| speed | slot | tx time | bandwidth | duty | sensitivity | 72 bit/slot |
|---|---|---|---|---|---|---|
| Slow | 30 s | 25.28 s | 25 Hz | 84% | −28 dB | 2.40 bit/s |
| Normal | 15 s | 12.64 s | 50 Hz | 84% | −24 dB | 4.80 bit/s |
| Fast | 10 s | 7.90 s | 80 Hz | 79% | −20 dB | 7.20 bit/s |
| JS8 40 (was Turbo) | 6 s | 3.95 s | 160 Hz | 65% | −18 dB | 12.00 bit/s |
| JS8 60 (experimental) | 4 s | 3.00 s | 250 Hz | 75% | −16 dB | 18.00 bit/s |

Free text uses a modified Huffman varicode — space is about 2.5 bits, E is 3,
an uncommon punctuation mark up to 14 — or an (s,c)-dense code at the word
level. Roughly 13–22 characters per frame. The character set is printable
uppercase ASCII plus a Latin-1 subset.

API: newline-delimited JSON over TCP and UDP. Port 2442 in JS8Call, 2242 in
JS8Call-improved. Message types used here: `TX.SEND_MESSAGE`, `RX.DIRECTED`,
`RX.ACTIVITY`, `RX.SPOT`, `STATION.GET_STATUS`, `STATION.STATUS`,
`RIG.SET_FREQ`. No authentication.

Needs UTC to about one second.

## JTTY — WSJT-X 3.2.0-rc1, announced 2026-09-23

Non-slotted: a transmission may start at any instant; the receiver runs
continuously. 1 to 16 frames per transmission.

| item | value |
|---|---|
| modulation | 4-GFSK, BT 2.0, modulation index h = 1 so tone spacing = baud |
| symbol rate | 31.25 baud (384 samples/symbol at 12 kHz) |
| frame | 13 sync + 46 data = 59 symbols = 1.888 s |
| sync vector | 0,2,2,3,0,0,3,2,1,3,1,2,0 (peak ACF sidelobe 2/13) |
| bandwidth | ~127 Hz at 99% power |
| payload | 34 bits = 32-bit source word + reserved zero + EOM |
| outer check | CRC-12, generator 0x80F, over the 34 bits → 46 |
| FEC | tail-biting convolutional, R=1/2, K=10 (512 states), generators octal 1167/1545 → 92 bits |
| symbol map | Gray: tone = 2·b0 + (b0 XOR b1), so 00/01/11/10 → 0/1/2/3 |
| envelope | ramped over nsps/8 |

**i2, the atom type selector, is at bits 31–32** — the two least significant
bits of the 32-bit source word, not the front. Confirmed by both published
golden vectors:

```
CQ K1ABC CQ  = 0x026F78D41   i2 = 0  (call28 + action)
TEXT5 HELLO  = 0x11395558D   i2 = 3  (five 6-bit characters)
```

Atom types: 0 and 1 call28 + action; 2 STRUCT30 (27-bit body + 3-bit family);
3 TEXT5.

**TEXT5's alphabet has exactly 64 entries**, so every 6-bit value is legal and
30 bits per frame are usable with no escaping:

```
0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ +-./?!"#$%,&*()_'=[]{}<>|:;
```

Validity is part of decoding: after FEC and CRC the word must also have bit 33
zero, no unassigned type or family, in-range fields, and must not be all zero
(the all-zero payload is the decoder's list sentinel). An invalid word is
dropped before display, EOM handling and signal subtraction.

Latent symbol rates: the receiver core accepts 240/320/384/480 samples per
symbol (50/37.5/31.25/25 baud) but every GUI call site hard-codes 384.

Transmit-side packing upper-cases, normalizes whitespace, maps unsupported
characters to `#`, and runs a dynamic program choosing the minimum-frame
sequence of atoms, preferring structured atoms. Structured atoms gain an
implicit separator on assembly — which is why the T-TEXT profile's alphabet
excludes digits and space, since every structured atom family except the
control phrases needs one.

## Regulatory

US, 47 CFR Part 97:

- §97.119(a) — identify at least every 10 minutes and at the end of a
  communication.
- §97.221 — an automatically controlled digital station on HF is confined to
  specified sub-bands, *or* may operate anywhere if responding to a station
  under local/remote control, *or* if the emission occupies **500 Hz or less**.
  All three bearers here are well inside 500 Hz, which is a significant
  practical advantage.
- §97.309(a) — a digital code must be one the rules specify or one "whose
  technical characteristics have been documented publicly". This is the
  regulatory reason to publish these specifications rather than deploy them
  privately.
- §97.113(a)(4) — no messages encoded to obscure their meaning. Compression
  with a published rule set is not obscuring; encryption is.
- §97.113(a)(2), (a)(3), (a)(5) and §97.115 — no pecuniary interest, no
  broadcasting, restricted third-party traffic. This is the hard problem for a
  content-agnostic IP tunnel.
- §97.219 — message forwarding accountability, with a safe harbour.
- §97.307(f) — since 2024-01-08 (FCC 23-93) the HF symbol-rate limit is
  replaced by a 2.8 kHz bandwidth limit. Not a constraint here.

ITU Radio Regulations No. 25.2A makes the no-obscuring rule international, so
the encryption conclusion is not US-specific.

## Hardware

**HackRF One / Pro.** One: ~1 MHz–6 GHz usable, no TCXO. Pro: 100 kHz–6 GHz
(tunable to 7.1 GHz), USB-C, TCXO, FPGA, 16-bit extended-precision mode, DC
spike removed. Both: up to 20 Msps 8-bit I/Q over USB, half duplex, about
−10 dBm out. For HF you need a 30 MHz low-pass filter and an amplifier.
`hackrf_transfer` will not run below about 2 Msps.

**Baofeng UV-5R.** No CAT. Keyed through a Kenwood two-pin (K1) cable:
DigiRig Mobile uses the serial port's RTS; DigiRig Lite uses GPIO 3 of its
CM108 audio codec. Hamlib's equivalents are `PTT /dev/ttyUSB0 RTS` and
`--ptt cm108[:3]`.

**Hamlib rigctld** on TCP 4532 for any CAT-capable rig. `rigctld -m 1 -t 4532`
gives a dummy rig for testing.

## Sources

- https://www.itu.int/rec/R-REC-M.1677/en
- https://js8call.com/ — JS8Call User Guide v4.0
- https://wsjt.sourceforge.io/ — WSJT-X, and FT4_FT8_QEX.pdf for the waveform
- https://github.com/jl1nie/mfsk-core/blob/main/docs/notes/JTTY_UPSTREAM.md —
  a reading of WSJT-X v3.2.0-rc1's JTTY implementation, with the golden vectors
- https://www.dxzone.com/jtty-digital-mode-wsjt-x/
- https://www.ecfr.gov/current/title-47/chapter-I/subchapter-D/part-97
- https://docs.fcc.gov/public/attachments/FCC-23-93A1.pdf
- https://greatscottgadgets.com/2025/06-26-meet-hackrf-pro/
