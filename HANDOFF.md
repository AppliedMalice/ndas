# Session handoff

Written 2026-10-22; revised 2026-12-16 after a pre-submission review (see
section 12). Everything below was produced in one working session
(2026-10-07) plus follow-ups. This file is the session record: what exists,
every decision and why, what was measured, and what is still open. It is
written so a fresh session on a different machine can pick up without the
conversation history.

**State: all three drafts build clean with zero warnings and pass idnits with
0 errors; 106/105 tests pass; the end-to-end loopback passes on all three
bearers. The drafts are ready to post but have not been posted.**

---

## 1. What this is

Three IETF Internet-Drafts specifying IP over three narrowband amateur radio
bearers, plus a complete reference implementation. The framing is a practical
answer to the question RFC 1149 asked as a joke: what would it actually take
to run IP over a few bits per second, intercontinentally, with no
infrastructure?

| draft | status | content |
|---|---|---|
| `draft-pesce-ndas-morse-00` | Experimental | **NDAS** (the shared adaptation sublayer) **plus** the Morse mapping. 59 pages. The anchor document. |
| `draft-pesce-ndas-js8-00` | Experimental | JS8 mapping. 21 pages. |
| `draft-pesce-ndas-jtty-00` | Experimental | JTTY mapping (WSJT-X 3.2). 23 pages. |

Author: Larry Pesce, callsign **WB1FTL**. The callsign appears in the PoC
only, never in the drafts — see decision D8.

---

## 2. Reconstructing the environment on a new machine

Nothing in the tree depends on this machine. `.venv/` is gitignored and must
be recreated (79 MB, not worth moving).

```sh
cd <wherever you put this>
python3 -m venv .venv
.venv/bin/pip install numpy xml2rfc

# verify everything
cd drafts && make check      # 3 drafts, pre-submission sanity check
cd ../poc  && make test      # 105 tests
cd poc && ../.venv/bin/python tools/loopback.py    # end to end, all bearers
```

Requires Python 3.9+. numpy is needed only by the modems; the protocol layers
are standard-library only and will run anywhere.

Optional, per back end: `pyserial` (serial PTT), `sounddevice` (sound card),
`gpiod` (Pi GPIO), `hamlib-utils` (rigctld), `hackrf` (SDR). On a Raspberry Pi,
`poc/setup/install-raspi.sh` does all of it.

**Not installed, deliberately:** kramdown-rfc. See decision D2.

---

## 3. File map

```
README.md                     project overview, the four headline results
HANDOFF.md                    this file
notes/
  ietf-process-and-format.md  how IETF submission works (research, session 1)
  radio-modes-research.md     every mode parameter + sources (research)
drafts/
  draft-pesce-ndas-{morse,js8,jtty}-00.xml   SOURCE OF TRUTH
  draft-pesce-ndas-{morse,js8,jtty}-00.txt   generated
  Makefile                    make txt / html / check / clean
poc/
  README.md                   layout, status table, measured results
  docs/HARDWARE.md            read before connecting a radio
  docs/OPERATING.md           read before transmitting
  ndas/                       bearer-independent sublayer (14 modules)
  ipmorse/ ipjtty/ ipjs8/     the three mappings
  ndasd.py                    the station daemon
  tools/                      loopback, capacity, alphabet, SNR measurement
  tests/run_tests.py          test runner, no framework dependency; also
                              loads tests/tests_{core,js8,jtty}.py (105 tests)
  setup/                      raspi installer, udev rules, systemd unit
```

**The XML is the source of truth.** The `.txt` files are generated; never edit
them.

---

## 4. Decisions, and why

These are the things a fresh session would otherwise re-litigate.

**D1 — One sublayer, three documents.** NDAS (framing, compression,
fragmentation, channel access, regulatory and security analysis) lives in the
Morse document; the other two reference it. The alternative — four documents,
one per concern — is cleaner on paper but makes the Morse document depend on
an abstraction nobody can test alone. Consequence: an implementer of the JTTY
mapping must read the Morse document. This is recorded as an open issue in the
Morse draft, deliberately.

**D2 — Authored in xml2rfc v3 XML, not kramdown-rfc.** Reasons that hold: XML
is the Datatracker submission format, so there is no translation step;
`xml2rfc` installed immediately and caught real errors; the documents are
structural (40+ cross-references, 20 tables, a dozen bit diagrams) and
kramdown-rfc's own docs say you drop into XML for that anyway. A reason that
does *not* hold, and which an earlier session gave: "macOS ships Ruby 2.6 and
kramdown needs 3.2" — true, but `brew install ruby` is non-destructive, so the
Ruby version was never the real argument. Counterpoint on the record: Markdown
source would be ~40% the size, far nicer to hand-edit, and better for diffs.
**If you want to switch, know that no reliable XML→Markdown converter exists**;
it means hand-rewriting 4,875 lines that currently validate. Not recommended
without a concrete reason.

**D3 — Experimental, all three.** Honest: these are experimental link layers.

**D4 — IETF stream assumed, not committed.** The Morse draft requests three
IANA registries (NDAS PDU Types, Compression Rule IDs, Bearer Mappings), which
the Independent Submission stream does not normally create. **But the stream is
not chosen at filing time** — posting an I-D is stream-neutral. File, raise it
on a list, see what happens. If no working group adopts it, go Independent and
delete the IANA section, hard-coding the values in prose. The Morse draft's
IANA section says exactly this so the decision is documented in the document
itself. No obvious WG fits; LPWAN concluded; INTAREA is the usual venue for
individual Internet-area submissions.

**D5 — J-NATIVE is kept out of JS8Call's sight by a check mask, not a frame
type.** (Revised 2026-12-16.) The original plan, a new JS8 frame type (TBD1),
was wrong: checked against the JS8Call source (v2.3.1, and JS8Call-improved
v3.0.3), every frame-type value is in use and JS8Call displays frames it cannot
parse rather than dropping them. Instead, J-NATIVE XORs the 12-bit frame check
with a different constant, `JS8-NDAS-MASK` = 0x5A5, in place of JS8's 42,
so an unmodified JS8Call sees a failed check and drops the frame silently. It
costs no payload. (Assigned 2026-12-16 instead of left as a placeholder: any
12-bit value other than 0 and 42 serves equally.) J-API is unaffected. The
three transmission-type bits of the frame bearing E carry the final segment
length minus one, because without an FCS the PDU end cannot otherwise be found.

**D6 — NDAS MTU defaults to 128 octets, minimum 68.** (Revised 2026-12-16.)
Fragmentation sits below IP, as in RFC 4944. An MTU above 576 is refused
without an explicit override because one such datagram monopolizes a Morse
link for many minutes. RFC 791's 576-octet receive requirement is met end to
end by IP fragmentation, not by NDAS.

**D7 — No confidentiality, ever, and this is stated plainly.** Most
administrations prohibit obscuring the meaning of an amateur transmission. The
drafts specify integrity plus optional authentication and say a deployment
needing confidentiality must use a different radio service.

**D8 — Example call signs in the drafts are `QA1ABC` and `QB2DEF`; WB1FTL
appears only in the PoC.** The drafts should be generic. The Q-series is
provably safe: ITU does not allocate QAA–QZZ to any administration (reserved
for the Q-code), so no amateur call sign begins with Q — the amateur equivalent
of `example.com`. The drafts also warn that `N0CALL`, the usual placeholder in
ham software, is *not* safe: it is a well-formed US call sign and must never be
transmitted. `drafts/make check` fails if a real call sign leaks into a draft.

**D10 — IPv4 only.** (2026-12-16.) IPv6 requires every link to carry
1280-octet packets (RFC 8200): about 24 minutes of Morse keying per datagram,
48 at a 50% duty cycle, and beyond what JS8 or JTTY can reassemble from eight
fragments. Rather than meet it "virtually" and contradict RFC 8200, the set
scopes IPv6 out, stated once in the Morse draft's "Scope and Non-Goals".
Consequences: compression rule 2 is now IPv4 + ICMP Echo (was IPv6 + UDP),
rule 4 (IPv6 + ICMPv6) is gone, rules 1 and 3 keep their numbers.

**D11 — JTTY keeps the NDAS FCS.** (2026-12-16.) JTTY marks the end of a
transmission but not its start, so a lost first frame would otherwise go
undetected. With the FCS on, a full JTTY PDU carries 56 octets of datagram and
the reassembly ceiling is 448 octets. JS8's default profiles still omit it.

**D12 — US Morse stations run under local or remote control, never automatic
control.** (2026-12-16.) 47 CFR 97.221 covers only RTTY and data emissions,
and needs both "responding to interrogation" *and* ≤ 500 Hz. Morse (CW) is not
among the stations 97.109(d) allows to be automatically controlled. The daemon
refuses to transmit unattended unless given `--unattended`.

**D9 — The reference implementation is Python, and the protocol layers have no
dependencies.** numpy is needed only for the modems. This keeps the protocol
testable on a bare install and on a Pi Zero.

---

## 5. What was measured

All figures from `poc/tools/`. SNR is in a 2500 Hz reference bandwidth, the
convention JS8 and JTTY sensitivities are quoted in.

| bearer | rate | measured sensitivity |
|---|---|---|
| Morse M-OPT16 @ 20 WPM | 7.11 bit/s | ≈ 0 dB for a 32-octet PDU |
| Morse M-HEX @ 20 WPM | 4.64 bit/s | — |
| JS8 Normal | 4.27 bit/s | −24 dB (published, not measured) |
| JS8 40 | 10.67 bit/s | −18 dB (published) |
| JTTY 31.25 baud | 15.89 bit/s | **−15.9 dB measured with WSJT-X 3.2.0-rc1's decoder, 50% per frame** (this poc's demodulator: −11.9 dB) |
| JTTY 50 baud (latent) | 25.42 bit/s | −13.8 dB (WSJT-X decoder) |

Rates are while transmitting; halve for one direction of a symmetric link.
For JS8 the even/odd slot allocation *is* that halving; do not halve twice.

**Four results worth keeping:**

1. **Hexadecimal is the wrong encoding for Morse.** It discards a third of the
   channel's capacity before any coding inefficiency, because six of its
   sixteen characters are digits and digits are the most expensive characters
   in the code. The sixteen *cheapest* characters are 35% faster for the same
   four bits per symbol. (`tools/alphabet_report.py`)
2. **A fifth bit per symbol is net-negative.** 32 cheapest = 2.3875 u/bit
   against 2.3438 for the 16 cheapest. Capacity bound is 0.50886 bit/u; the
   simple fixed-length 16-character alphabet reaches 83.8% of it, a Varn code
   87.1% — not worth the complexity. (`tools/capacity.py`)
3. **Morse's lack of FEC sets the MTU.** A PDU succeeds only if every symbol
   does. At 0 dB: 2-octet PDU 90%, 32-octet PDU 30%. Halving the PDU size raises
   the success rate to roughly its square root. (`tools/morse_snr.py`)
4. **TCP fails structurally.** RTT 60–120 s against a 1 s minimum RTO, and fade
   loss reads as congestion. The drafts recommend BPv7 (RFC 9171).

---

## 6. Four spec bugs the implementation found

Listed because they suggest where to look for more — all were in the
interaction between features, and all are fixed in both the drafts and the
code.

1. **Fragment ordering contradicted the anti-DoS rule.** §5.6 said "accept
   fragments in any order"; §10.5 forbade allocating state on a MORE with no
   FIRST. Kept the security rule, narrowed the ordering text.
2. **Compression rule 3 was unimplementable for a SYN.** A delta cannot convey
   an absolute initial sequence number. SYNs now go uncompressed and both ends
   baseline from them.
3. **The authenticator's verification order was unstated.** The FCS covers the
   authenticator, so the FCS must be verified *first*, then the tag stripped.
   Getting this backwards makes every authenticated PDU fail. I made the
   mistake in code, then specified it.
4. **JTTY needed an explicit 2-bit pad count.** Morse does not, because a Morse
   symbol (4–5 bits) is narrower than an octet while a JTTY frame (30 bits) is
   wider, so JTTY's padding can run to three whole octets and the PDU length is
   not recoverable from the frame count.

One implementation trap worth repeating: **JTTY's `i2` atom-type selector is at
bits 31–32**, the two least significant bits of the 32-bit source word, not
leading it. Confirmed against both published WSJT-X golden vectors
(`TEXT5 HELLO = 0x11395558D`, `CQ K1ABC CQ = 0x026F78D41`). An implementation
that assumes i2 leads the word produces frames WSJT-X rejects.

---

## 7. Implementation status

| component | state |
|---|---|
| NDAS framing, FCS, fragmentation, reassembly | complete, tested |
| Static-context header compression, rules 1–4 | complete, exact round trip |
| Channel access, duty cycle, identification | complete, tested |
| Authentication extension (HMAC-SHA-256/32) | complete, tested |
| Morse codec, alphabets, mapping | complete, tested |
| Morse modem (shaped CW tx, Goertzel rx, adaptive timing) | complete, tested with noise |
| JTTY source encoding (TEXT5, 34-bit payload) | complete, **matches both golden vectors** |
| JTTY CRC-12, tail-biting R=1/2 K=10 codec | complete, tested |
| JTTY 4-GFSK modulator + demodulator | complete; tones match WSJT-X on 2,038 payloads; −11.9 dB |
| JS8 burst segmentation, base-32 codec | complete, tested |
| JS8Call JSON API client + simulator | complete, tested |
| **JS8 J-NATIVE modem (LDPC 174,87)** | **not implemented** — generator matrix exists only as a table in the WSJT-X source |
| **TUN, PTT, rigctld, HackRF** | **written, never touched hardware** |

Nothing has been transmitted on the air.

---

## 8. What is open

As of 2026-12-16 all three drafts' Open Issues sections read "There are no open
issues in this revision." What remains is testing, recorded in each draft's
Implementation Status section:

- No interoperability testing between independent implementations. One
  implementation exists.
- Nothing has been on the air. `poc/docs/HARDWARE.md` has an ordered bring-up
  checklist starting with a dummy load.
- J-NATIVE has never met a real JS8Call; its LDPC modem is not implemented.
- J-API throughput is computed with JS8Call v2.3.1's own text encoder (ported
  to a scratch script, not to the repo), not measured on air: about 77% of
  J-NATIVE at Normal, 63% at the other speeds, for 128-octet PDUs.
- JTTY is verified against WSJT-X 3.2.0-rc1 (tones, waveform, decode both
  ways, thresholds, latent rates, T-TEXT). No general release with JTTY exists
  yet; re-verify when one does (3.3.0 betas have changed `gen_jttywave`).

---

## 9. Suggested next steps, in order

1. **Post the three drafts to the Datatracker.** Costs nothing, establishes the
   record, and is stream-neutral. Needs a Datatracker account.
2. **Raise them on a mailing list** and see whether anyone bites. That answers
   the stream question (D4) better than deciding in advance.
3. **Re-verify JTTY** against the first WSJT-X general release that has it.
4. **Measure J-API on air** against a real JS8Call, to confirm the computed figures.
5. **Bench bring-up** when hardware arrives, following `docs/HARDWARE.md`:
   tests → loopback → WAV inspection → PTT alone → one station to itself into a
   dummy load → two stations across a room → only then an antenna.

---

## 10. Version control

The first commit was made on `main` on 2026-12-16, at the author's request.
There is no remote. The standing instruction in this project is to commit
only when asked. The repository's commit email is set locally (not globally)
to the author's work address.

`.gitignore` excludes `.venv/`, `__pycache__/`, generated audio, and
`drafts/*.html` (~270 KB per draft, fully regenerable). It **tracks** the draft
XML and the rendered text, so a fresh clone is both buildable and readable
without xml2rfc installed. 58 files, all of them source.

One trap worth recording: the first version of `.gitignore` in this project
excluded `drafts/*.xml`. It was written before the decision to author in XML
(D2), when the XML was going to be a generated artifact. Left in place it would
have silently dropped all three drafts from any commit or clone. Fixed
2026-10-22. If you add build products, check `git check-ignore` against the
source of truth before trusting it.

---

## 11. Resuming in a new session

Paste something like this:

> I'm continuing work on three IETF Internet-Drafts for IP over Morse code,
> JS8 and JTTY, with a Python reference implementation. Everything is in this
> directory. Read `HANDOFF.md` first — it has the full session record,
> decisions and open items — then `README.md` and the per-draft Open Issues
> sections. Current state: all three drafts build clean, 106/105 tests pass.
> My callsign is WB1FTL; it belongs in the PoC only, never in the drafts.

Useful facts a fresh session will otherwise rediscover the hard way:

- Build drafts with `cd drafts && make`; `make check` is the pre-submission
  sanity check. The XML is the source of truth.
- `cd poc && make test` is 105 tests. `tools/loopback.py` is the
  end-to-end demonstration and takes ~15 s.
- The JTTY Viterbi decoder is bounded to 32 candidate start states
  (`MAX_STARTS`); without that bound it is ~700× slower and SNR sweeps become
  impractical.
- Cross-document section references use section *names*, not numbers, because
  the numbers shift whenever a section is added. Keep it that way.
- `tools/alphabet_report.py` and `tools/capacity.py` regenerate the tables that
  appear in the Morse draft's appendices. If you change the cost model,
  regenerate and paste.

---

## 12. Pre-submission review, 2026-12-15/16

A full review of the three drafts against their own text, each other, the
reference implementation and the IETF requirements found several dozen errors,
all fixed in both the drafts and the code. The ones worth knowing about:

- Morse prosign costs were wrong (`<CT>` is 18 u, `<AR>` 16 u, not 14), so
  framing is at most 56 u; the worked example is 350 u / 21.0 s, not 347 / 20.8.
- MSE profile 3 (no FCS) contradicted a MUST NOT and was removed.
- The worked example used real AMPRNet addresses; it now uses 192.0.2.1/2.
- Link IDs are negotiated (initiator proposes, responder confirms or
  overrides; ABORT reason 4 on conflict). The authenticator's MAC input now
  begins with the sender's call sign, which stops reflection.
- T_reasm is max(900 s, 24 × T_pdu of the largest fragment); the old 12×
  could expire before eight fragments arrived at a 50% duty cycle.
- JS8: slot parity counts from 00:00 UTC (counting from the minute broke at
  JS8 60); even/odd slots apply to J-NATIVE only; listen-before-transmit on an
  active slotted link ignores the peer; JS8 60 transmits for 2.53 s, not 3.00.
- JTTY: "bits 1 and 2" of the i2 trap was written backwards in one place
  (it is bits 31–32); the JTTY draft had allowed a shorter
  listen-before-transmit, contradicting the Morse MUST NOT.
- Section numbers were cited across documents in two places, and wrongly;
  all cross-document citations are now by name.
- The FCC 23-93 2.8 kHz limit *was* adopted (47 CFR 97.307(f)(3)); the
  original text was right.

Tooling notes: `.venv/` from the original machine does not survive a move
(its interpreter path is baked in); recreate it. idnits is not a pip package:
it is a gawk script from https://github.com/ietf-tools/idnits, or use
https://author-tools.ietf.org/idnits. The drafts' `<date/>` is empty on
purpose so xml2rfc stamps the build date; the Datatracker rejects a document
date far from the submission date.

Second round, same day: every remaining open issue was fixed or decided, so all
three Open Issues sections are empty.

- Rule 3 (TCP) is now stateless: sequence, acknowledgement and window sent in
  full, 40 → 11 octets. This removed the baseline-drift and handshake-ACK
  defects and the SYN special case.
- HELLO's PROPLID is a bitmap of usable LIDs; the responder picks one, or
  answers ABORT 4 on LID 0, which cancels only the pending HELLO. No
  third-station teardown is possible.
- Authentication moved into the NDAS section; keys and counters are per call
  sign, with a broadcast key for BEACON/ID; MAP is refused on LID 0 when
  authentication is on.
- ARQ is implemented and tested; SHOULD be on for Morse above 10% PDU loss,
  RECOMMENDED off for JS8 and JTTY. A lost ACK means a duplicate delivery
  (no datagram identifier), which IP tolerates.
- T_reasm text recomputed (floor governs up to a 30-octet PDU at 20 WPM).
- JS8: mask 0x5A5; final-segment length in the three flag bits; no slot
  yielding; duty cap enforced by skipping own slots (max 42% at Slow/Normal);
  J-API completion fallback when PTT events are not seen.
- JTTY: the poc's convolutional encoder register was mirrored (every tone wrong
  except all-zero), found by comparing with WSJT-X, fixed in code and draft.
  Ceiling 448, or 416 with the authenticator. Contiguity tolerances 0.1 s and
  10 Hz (from WSJT-X). Adaptive PDU sizing algorithm, ARQ only. RFC 4838
  reference dropped.
- To build WSJT-X's JTTY tools only `gfortran` was installed (apt).
