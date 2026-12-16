"""JTTY tests against the revised draft-pesce-ndas-jtty-00.

Loaded by tests/run_tests.py, which puts ``test``, ``Skip`` and
``need_numpy`` in scope.
"""


def _frames_for(pdu: bytes):
    from ipjtty.source import pdu_to_frames
    return pdu_to_frames(pdu)


# ------------------------------------------------------- FCS and PDU sizes

@test("jtty.profile.fcs")
def t_jtty_fcs():
    # "Profiles": every JTTY profile carries the NDAS frame check sequence.
    from ipjtty import bearer as jb
    from ndas.pdu import Cont, FcsMode, Pdu, Type
    assert jb.JttyBearer.fcs is FcsMode.REQUIRED
    b = jb.JttyBearer(dry_run=True)
    assert b.fcs is FcsMode.REQUIRED and b.max_pdu == 59
    # "Principle": 56 octets of datagram behind a short header, or 55 of
    # compressed residue behind a long header, fill the 59-octet maximum.
    assert jb.fragment_payload() == 56
    assert jb.fragment_payload(compressed=True) == 55
    full = Pdu(lid=0, cont=Cont.SOLE, payload=b"\x45" + bytes(55))
    wire = full.encode(b.fcs)
    assert len(wire) == 59
    b.send(wire)
    assert len(b.sent_frames[-1]) == 16
    comp = Pdu(lid=0, type=Type.CSOLE, param=1, payload=bytes(55))
    assert len(comp.encode(b.fcs)) == 59
    # The FCS survives the mapping and verifies on the far side.
    from ipjtty.source import frames_to_pdu
    assert Pdu.decode(frames_to_pdu(b.sent_frames[-1]), b.fcs) == full


@test("jtty.mtu")
def t_jtty_mtu():
    from ipjtty import bearer as jb
    assert not hasattr(jb, "RECOMMENDED_MTU"), "RECOMMENDED_MTU is gone"
    assert jb.REASSEMBLY_CEILING == 448 and jb.COMPRESSED_CEILING == 440
    assert jb.DEFAULT_MTU == 128 and jb.MIN_MTU == 68
    for ok in (68, 128, 448):
        assert jb.check_mtu(ok) == ok
    for bad in (67, 449, 1280):
        try:
            jb.check_mtu(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"MTU {bad} accepted")
    # A sender limiting its PDU size lowers the ceiling with it: four-frame
    # transmissions (14 octets) leave 11 octets a fragment, 88 a datagram.
    b = jb.JttyBearer(max_pdu=14)
    assert b.mtu_ceiling == 88
    b.check_mtu(88)
    try:
        b.check_mtu(128)
    except ValueError:
        pass
    else:
        raise AssertionError("MTU above a reduced ceiling accepted")
    # Below 12 octets no MTU of 68 is reachable.
    assert jb.MIN_PDU_LIMIT == 12
    for bad in (11, 60):
        try:
            jb.JttyBearer(max_pdu=bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"max_pdu {bad} accepted")


@test("jtty.rates")
def t_jtty_rates():
    # "Principle": 15.89 bit/s for the bit string; 56 octets of datagram in a
    # sixteen-frame, 30.2 s transmission is 14.83 bit/s.
    from ipjtty.bearer import JttyBearer
    from ipjtty.source import frames_for_octets
    b = JttyBearer()
    assert round(b.rate_bps, 2) == 15.89
    assert round(b.datagram_rate_bps, 2) == 14.83
    assert round(b.airtime(59), 1) == 30.2
    # Table 3 of the draft: frames per PDU size.
    table = [(1, 3, 1), (4, 7, 2), (8, 11, 3), (12, 14, 4), (15, 18, 5),
             (19, 22, 6), (23, 26, 7), (27, 29, 8), (30, 33, 9), (34, 37, 10),
             (38, 41, 11), (42, 44, 12), (45, 48, 13), (49, 52, 14),
             (53, 56, 15), (57, 59, 16)]
    for lo, hi, n in table:
        for octets in range(lo, hi + 1):
            assert frames_for_octets(octets) == n, (octets, n)


# ---------------------------------------------------------- WSJT-X version

@test("jtty.wsjtx_version")
def t_jtty_wsjtx_version():
    # "The Mode Is a Release Candidate": statically configured, identical at
    # both ends, and an unverified version refused until confirmed.
    from ipjtty import bearer as jb
    assert jb.VERIFIED_WSJTX_VERSION == "3.2.0-rc1"
    assert jb.JttyBearer().wsjtx_version == "3.2.0-rc1"
    try:
        jb.JttyBearer(wsjtx_version="3.2.0-rc2")
    except jb.WsjtxVersionError:
        pass
    else:
        raise AssertionError("unverified WSJT-X version accepted")
    b = jb.JttyBearer(wsjtx_version="3.2.0-rc2", wsjtx_version_confirmed=True)
    assert b.wsjtx_version == "3.2.0-rc2"


@test("jtty.lbt")
def t_jtty_lbt():
    # "Turnaround": the Morse T_lbt applies unchanged; the bearer must not
    # carry a shortened interval of its own.
    from ipjtty.bearer import JttyBearer
    from ndas.access import T_LBT_DEFAULT
    assert T_LBT_DEFAULT == 5.0
    assert not [n for n in vars(JttyBearer) if "lbt" in n.lower()]


# ------------------------------------------------- coding conventions

@test("jtty.coding.convention")
def t_jtty_convention():
    """The CRC-12 and encoder conventions of "Waveform and Frame", computed
    here independently from the draft's words, applied to the appendix
    "Worked Frame Construction"."""
    from ipjtty import source, tbcc
    from ndas.bits import bits_to_int
    from ndas.crc import crc12_jtty

    frames = source.pdu_to_frames(b"\x00\x45\x00")
    assert len(frames) == 1
    payload = frames[0]
    assert bits_to_int(payload) == 0x00045000D
    assert source.text5_text(payload[:30]) == "01500"

    # CRC-12: x^12 + x^11 + x^3 + x^2 + x + 1, init 0, no final XOR, MSB
    # first over bits 1..34 -- here as plain polynomial long division.
    g = [1, 1, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1]
    r = list(payload) + [0] * 12
    for i in range(len(payload)):
        if r[i]:
            for j in range(13):
                r[i + j] ^= g[j]
    crc = r[-12:]
    assert bits_to_int(crc) == crc12_jtty(payload) == 0xD97

    # Encoder, as WSJT-X's tbcc_encode: register bit 0 newest, bit 8
    # oldest; word = (reg << 1 | b) & 0x3FF; generator 1167 first; register
    # = word & 0x1FF; tail-biting start state is bit 38 in register bit 8
    # down to bit 46 in register bit 0.
    info = list(payload) + crc
    reg = 0
    for b in info[37:]:
        reg = ((reg << 1) | b) & 0x1FF
    coded = []
    for b in info:
        w = ((reg << 1) | b) & 0x3FF
        coded += [bin(w & 0o1167).count("1") & 1,
                  bin(w & 0o1545).count("1") & 1]
        reg = w & 0x1FF
    # Coded bits 2i-1, 2i are b0, b1 of data symbol i; tone = 2*b0 + (b0^b1).
    data = [2 * coded[2 * i] + (coded[2 * i] ^ coded[2 * i + 1])
            for i in range(46)]
    want = [0, 2, 2, 3, 0, 0, 3, 2, 1, 3, 1, 2, 0] + data
    assert tbcc.encode_frame(payload) == want
    # Pinned to the tones WSJT-X 3.2.0-rc1's tbcc_encode produces for this
    # payload, as the appendix "Worked Frame Construction" gives them.
    assert "".join(map(str, want)) == (
        "0223003213120" "0112233320023201123001232120002110221111021311")
    assert tbcc.decode_frame_hard(want) == payload


#: Tones WSJT-X 3.2.0-rc1's own encoder (lib/jtty/tbcc.f90, tbcc_encode with
#: the 1167/1545/80F profile) produces for published golden payloads and the
#: worked frame.  Generated by running WSJT-X, not by this implementation.
WSJTX_TONES = {
    0x00045000D: "02230032131200112233320023201123001232120002110221111021311",
    0x11395558D: "02230032131202323311103331220002310303011201011120221221220",
    0x026F78D41: "02230032131202032033023223100122300300333333201300310213223",
    0x20007B009: "02230032131201123211212000002133212232230130322213331132103",
    0x000000049: "02230032131201212313320000000000000000002322000220003033020",
}


@test("jtty.coding.wsjtx")
def t_jtty_wsjtx_tones():
    """CRC-12, encoder register convention and Gray map agree with tones
    generated by WSJT-X, and the decoder inverts them."""
    from ipjtty import tbcc
    from ndas.bits import int_to_bits
    for value, tones in WSJTX_TONES.items():
        payload = int_to_bits(value, 34)
        got = tbcc.encode_frame(payload)
        assert "".join(map(str, got)) == tones, hex(value)
        assert tbcc.decode_frame_hard([int(t) for t in tones]) == payload


@test("jtty.modem.phase")
def t_jtty_modem_phase():
    # As in WSJT-X's gen_jttywave, sample k has the phase accumulated over
    # the k increments before it, so the first sample has phase 0.
    need_numpy()
    import numpy as np
    from ipjtty.modem import Params, modulate
    p = Params()
    f0 = 1500.0
    c = modulate([0] * 59, f0=f0, p=p, amplitude=1.0, complex_out=True)
    k = np.arange(p.nsps, 2 * p.nsps)
    want = np.exp(1j * 2 * np.pi * f0 * k / p.fs)
    assert np.max(np.abs(c[k] - want)) < 1e-6


# ------------------------------------------- missing frames: bookkeeping

P = 1000            # a frame period, in arbitrary sample units
TOL = 50


def _asm():
    from ipjtty.assemble import FrameAssembler
    return FrameAssembler(P, TOL, 3.0)


def _pdu_frames(n_frames: int):
    from ipjtty.source import avail_octets
    frames = _frames_for(bytes(range(1, avail_octets(n_frames) + 1)))
    assert len(frames) == n_frames
    return frames


@test("jtty.contiguity.complete")
def t_jtty_contig_complete():
    a = _asm()
    fr = _pdu_frames(3)
    assert a.frame(0, 1500.0, fr[0]) is None
    assert a.expecting() == (P, 1500.0)
    assert a.frame(P + 10, 1501.0, fr[1]) is None      # within tolerance
    assert a.frame(2 * P + 10, 1501.0, fr[2]) == fr
    assert a.expecting() is None and a.stats["completed"] == 1


@test("jtty.contiguity.crc_fail")
def t_jtty_contig_crc_fail():
    # Sync detected where the next frame was due, CRC-12 fails: abandon, and
    # the rest of the transmission is not taken as a new one.
    a = _asm()
    fr = _pdu_frames(4)
    a.frame(0, 1500.0, fr[0])
    a.failed(P, 1500.0)
    assert a.expecting() is None and a.stats["abandoned"] == 1
    assert a.frame(2 * P, 1500.0, fr[2]) is None
    assert a.frame(3 * P, 1500.0, fr[3]) is None
    assert a.stats["not_first"] == 2 and a.stats["completed"] == 0


@test("jtty.contiguity.native_fail")
def t_jtty_contig_native_fail():
    # A frame that passes the CRC but fails the T-NATIVE checks abandons too.
    from ipjtty.source import build_payload
    a = _asm()
    fr = _pdu_frames(3)
    a.frame(0, 1500.0, fr[0])
    foreign = build_payload(fr[1][:30], eom=False, i2=0)    # a call28 atom
    assert a.frame(P, 1500.0, foreign) is None
    assert a.stats["abandoned"] == 1
    assert a.frame(2 * P, 1500.0, fr[2]) is None
    assert a.stats["not_first"] == 1 and a.stats["completed"] == 0
    # Reserved bit set: the same.
    a = _asm()
    a.frame(0, 1500.0, fr[0])
    bad = list(fr[1])
    bad[32] = 1
    a.frame(P, 1500.0, bad)
    assert a.stats["abandoned"] == 1 and a.expecting() is None


@test("jtty.contiguity.gap")
def t_jtty_contig_gap():
    # Nothing where the next frame was due: abandon; a frame that arrives a
    # period late is not appended to the abandoned transmission.
    a = _asm()
    fr = _pdu_frames(3)
    a.frame(0, 1500.0, fr[0])
    a.absent()
    assert a.expecting() is None and a.stats["abandoned"] == 1
    got = a.frame(2 * P, 1500.0, fr[2])
    assert got != fr and got != [fr[0], fr[2]]
    # The same, discovered only when the late frame turns up.
    a = _asm()
    a.frame(0, 1500.0, fr[0])
    a.frame(P, 1500.0, fr[1])
    got = a.frame(3 * P, 1500.0, fr[2])
    assert a.stats["abandoned"] == 1 and got == [fr[2]]
    from ipjtty.source import SourceError, frames_to_pdu
    try:
        out = frames_to_pdu(got)
    except SourceError:
        out = None
    assert out != bytes(range(1, 12))


@test("jtty.contiguity.seventeen")
def t_jtty_contig_seventeen():
    # Sixteen frames without end-of-message: a seventeenth would be needed.
    from ipjtty.source import build_payload
    a = _asm()
    field = [0] * 29 + [1]
    for i in range(16):
        assert a.frame(i * P, 1500.0, build_payload(field, eom=False)) is None
    assert a.stats["abandoned"] == 1 and a.expecting() is None
    assert a.frame(16 * P, 1500.0, build_payload(field, eom=True)) is None
    assert a.stats["not_first"] == 1 and a.stats["completed"] == 0


@test("jtty.contiguity.failed_sync")
def t_jtty_contig_failed_sync():
    # A detected sync whose frame fails to decode: the transmission whose
    # next frame begins one period later is discarded, all of it.
    a = _asm()
    fr = _pdu_frames(3)
    a.failed(0, 1500.0)
    for i, f in enumerate(fr):
        assert a.frame((i + 1) * P, 1500.0, f) is None
    assert a.stats["not_first"] == 3 and a.stats["completed"] == 0
    # One that begins elsewhere, or on another frequency, is unaffected.
    a = _asm()
    a.failed(0, 1500.0)
    assert a.frame(P + 3 * TOL, 1500.0, fr[0]) is None
    assert a.frame(2 * P + 3 * TOL, 1500.0, fr[1]) is None
    assert a.frame(3 * P + 3 * TOL, 1500.0, fr[2]) == fr
    a = _asm()
    a.failed(0, 1500.0)
    one = _pdu_frames(1)
    assert a.frame(P, 1520.0, one[0]) == one


# ------------------------------------------------ missing frames: audio

def _tx(n_octets=37, seed=5):
    """A real NDAS PDU with FCS, its frames, and the bearer that sent it."""
    from ipjtty.bearer import JttyBearer
    from ndas.pdu import Cont, Pdu
    b = JttyBearer(dry_run=True)
    pdu = Pdu(lid=1, cont=Cont.SOLE,
              payload=bytes([0x45]) + bytes(range(n_octets - 4)))
    wire = pdu.encode(b.fcs)
    assert len(wire) == n_octets
    b.send(wire)
    return b, wire, b.sent_frames[-1]


def _waves(b, frames, corrupt=(), silent=()):
    import numpy as np
    from ipjtty.modem import modulate, modulate_payload
    from ipjtty.tbcc import encode_frame
    rng = np.random.default_rng(7)
    out = []
    for i, f in enumerate(frames):
        if i in silent:
            out.append(np.zeros(b.params.frame_samples))
        elif i in corrupt:
            # Sync intact, data tones scrambled: the sync is detected and the
            # frame fails the CRC.
            tones = encode_frame(f)
            tones[13:] = [int(t) for t in rng.integers(0, 4, 46)]
            out.append(modulate(tones, f0=b.f0, p=b.params))
        else:
            out.append(modulate_payload(f, f0=b.f0, p=b.params))
    return out


def _receive(b, waves, lead=0, snr=None, chunk=None):
    import numpy as np
    from ipjtty.bearer import JttyBearer
    from ipjtty.modem import awgn
    rx = JttyBearer(dry_run=True)
    x = np.concatenate([np.zeros(lead)] + list(waves)
                       + [np.zeros(b.params.nsps)])
    if snr is not None:
        x = awgn(x, snr, p=b.params, rng=np.random.default_rng(3))
    step = chunk or len(x)
    for i in range(0, len(x), step):
        rx.feed_audio(x[i:i + step])
    rx.flush()
    got = []
    while True:
        r = rx.recv()
        if r is None:
            break
        got.append(r.wire)
    return rx, got


@test("jtty.rx.stream")
def t_jtty_rx_stream():
    # Leading noise, audio arriving in uneven pieces, and two transmissions
    # back to back: both delivered intact.
    need_numpy()
    b, wire, frames = _tx(12)
    b2, wire2, frames2 = _tx(9)
    w = _waves(b, frames) + _waves(b2, frames2)
    rx, got = _receive(b, w, lead=3000, snr=-6.0, chunk=7001)
    assert got == [wire, wire2], (got, rx.assembler.stats)


@test("jtty.rx.missing_frame")
def t_jtty_rx_missing():
    need_numpy()
    from ndas.pdu import Pdu, PduError
    b, wire, frames = _tx(12)          # four frames
    assert len(frames) == 4
    # A middle frame that fails the CRC under a detected sync: abandoned, and
    # the remainder is discarded rather than taken as a new transmission.
    rx, got = _receive(b, _waves(b, frames, corrupt={1}))
    assert got == [], got
    assert rx.assembler.stats["abandoned"] == 1
    assert rx.assembler.stats["not_first"] == 2
    # A middle frame missing altogether: abandoned; nothing intact delivered.
    rx, got = _receive(b, _waves(b, frames, silent={2}))
    assert wire not in got and rx.assembler.stats["abandoned"] == 1
    # The first frame failing under a detected sync: the rest is discarded.
    rx, got = _receive(b, _waves(b, frames, corrupt={0}))
    assert got == [] and rx.assembler.stats["not_first"] == 3
    # The first frame lost without trace: the case nothing in JTTY framing
    # can detect.  Whatever the receiver assembles, the NDAS FCS rejects it.
    rx, got = _receive(b, _waves(b, frames, silent={0}))
    for g in got:
        try:
            Pdu.decode(g, b.fcs)
        except PduError:
            continue
        raise AssertionError("a PDU missing its first frame passed the FCS")


@test("jtty.rx.truncated")
def t_jtty_rx_truncated():
    # Audio that ends mid-transmission: nothing is delivered on flush.
    need_numpy()
    import numpy as np
    from ipjtty.bearer import JttyBearer
    b, wire, frames = _tx(12)
    x = np.concatenate(_waves(b, frames)[:3])
    rx = JttyBearer(dry_run=True)
    rx.feed_audio(x)
    assert rx.recv() is None and rx.assembler.expecting() is not None
    rx.flush()
    assert rx.recv() is None and rx.assembler.stats["abandoned"] == 1


# --------------------------------------------- authenticator and ceilings

@test("jtty.mtu.auth")
def t_jtty_mtu_auth():
    # "Principle": with the 4-octet authenticator a 59-octet PDU carries 52
    # octets of datagram (51 of compressed residue), so the reassembly
    # ceiling is 8 x 52 = 416 octets (8 x 51 = 408).
    from ipjtty import bearer as jb
    assert jb.fragment_payload(authenticated=True) == 52
    assert jb.fragment_payload(compressed=True, authenticated=True) == 51
    assert jb.AUTH_REASSEMBLY_CEILING == 416
    assert jb.AUTH_COMPRESSED_CEILING == 408
    assert jb.check_mtu(416, authenticated=True) == 416
    try:
        jb.check_mtu(448, authenticated=True)
    except ValueError as exc:
        assert "authenticator" in str(exc)
    else:
        raise AssertionError("MTU 448 accepted with the authenticator")
    b = jb.JttyBearer(authenticated=True)
    assert b.mtu_ceiling == 416
    b.check_mtu(416)
    # The PDU-size floor rises by the authenticator: ceil(68/8) + 1 + 2 + 4.
    assert jb.min_pdu_limit(authenticated=True) == 16
    jb.JttyBearer(authenticated=True, max_pdu=16)
    try:
        jb.JttyBearer(authenticated=True, max_pdu=15)
    except ValueError:
        pass
    else:
        raise AssertionError("max_pdu below the authenticated floor accepted")
    # The engine agrees: its own bound is eight fragments of the same size.
    from ndas.engine import check_mtu as engine_check
    engine_check(416, b.max_pdu - 1 - 2 - 4)


# ------------------------------------------------- contiguity tolerances

@test("jtty.contiguity.tolerance")
def t_jtty_contig_tolerance():
    # "Frame Contiguity": a receiver MUST NOT accept as the next frame one
    # more than 0.1 s or 10 Hz away; tighter tolerances are allowed.
    from ipjtty import assemble, bearer as jb
    assert assemble.CONTIGUITY_T_MAX_S == 0.1
    assert assemble.CONTIGUITY_F_MAX_HZ == 10.0
    for nsps in (480, 384, 320, 240):
        b = jb.JttyBearer(nsps=nsps)
        assert b.assembler.t_tol / b.params.fs <= 0.1
        assert b.assembler.f_tol <= 10.0

    class Wide(jb.JttyBearer):
        CONTIGUITY_F_TOL_HZ = 12.0
    try:
        Wide()
    except ValueError:
        pass
    else:
        raise AssertionError("a tolerance above 10 Hz was accepted")


# --------------------------------------------------- adaptive PDU sizing

@test("jtty.sizing")
def t_jtty_sizing():
    from ipjtty.sizing import PduSizer
    from ipjtty.source import frames_for_octets
    s = PduSizer(max_pdu=59, min_pdu=12, overhead=3)
    assert s.pdu_octets == 59 and s.p_hat() == 1.0
    # Fewer than eight outcomes: no change, however bad.
    for _ in range(7):
        assert s.record(16, False) == 59
    # Nothing delivered: the floor.
    assert s.record(16, False) == 12
    # A clean path climbs back to fifteen frames, 56 octets, which carry
    # more datagram per frame than sixteen (53/15 > 56/16).
    for _ in range(32):
        s.record(frames_for_octets(s.pdu_octets), True)
    assert s.pdu_octets == 56
    # The choice maximizes (A(F) - H) p^F / F.  At p = 0.95 that is six
    # frames (22 octets); at 0.99, eleven; at 0.999, fifteen; and the draft's
    # "about 0.98" crossover of four frames against sixteen holds.
    assert max(range(1, 17), key=lambda f: (s.goodput(f, 0.95), f)) == 6
    assert max(range(1, 17), key=lambda f: (s.goodput(f, 0.99), f)) == 11
    assert max(range(1, 17), key=lambda f: (s.goodput(f, 0.999), f)) == 15
    assert s.goodput(16, 0.981) > s.goodput(4, 0.981)
    assert s.goodput(16, 0.979) < s.goodput(4, 0.979)
    # The estimate: 16 of 32 four-frame PDUs delivered gives p = 0.5^(1/4).
    t = PduSizer()
    for i in range(32):
        t.record(4, i % 2 == 0)
    assert abs(t.p_hat() - 0.5 ** 0.25) < 1e-12
    # The floor holds: with MTU 128, eight fragments of 16 octets need 19.
    u = PduSizer(max_pdu=59, min_pdu=19, overhead=3)
    for _ in range(32):
        u.record(16, False)
    assert u.pdu_octets == 19


@test("jtty.sizing.bearer")
def t_jtty_sizing_bearer():
    from ipjtty.bearer import JttyBearer
    b = JttyBearer()
    assert b.report_pdu(59, False) == 59          # not enabled: no effect
    b.enable_adaptive_sizing(mtu=128)
    assert b.sizer.min_pdu == 19 and b.max_pdu == 59
    for _ in range(8):
        b.report_pdu(59, False)
    assert b.max_pdu == 19 and b.mtu_ceiling >= 128
    a = JttyBearer(authenticated=True)
    a.enable_adaptive_sizing(mtu=128)
    assert a.sizer.min_pdu == 23 and a.sizer.overhead == 7


# ------------------------------------------------------------------ T-TEXT

@test("jtty.ttext.codec")
def t_jtty_ttext_codec():
    import random
    from ipjtty import ttext
    assert ttext.MAX_PDU_OCTETS == 49
    rng = random.Random(7)
    for n in (1, 2, 3, 4, 30, 48, 49):
        pdu = bytes(rng.randrange(256) for _ in range(n))
        text = ttext.encode(pdu)
        assert len(text) % 5 == 0 and len(text) <= 80
        assert set(text) <= set(ttext.ALPHABET)
        assert ttext.decode(text) == pdu
    assert len(ttext.encode(bytes(49))) == 80
    for bad in ("", "ABCD", "ABCD1", "A" * 85, ttext.encode(b"\x01")[:-1] + "B"):
        try:
            ttext.decode(bad)
        except ttext.TextError:
            pass
        else:
            raise AssertionError(f"{bad!r} accepted")


@test("jtty.ttext.verify")
def t_jtty_ttext_verify():
    from ipjtty import ttext
    groups = ttext.verification_groups(["WAIT", "QSL TU"], n_random=50)
    assert "WAITA" in groups and "AQSLA" in groups and len(groups) > 50

    def faithful(texts):
        return [(len(t) // 5, "3" * (len(t) // 5), t) for t in texts]

    def control(texts):              # packs WAIT as a CONTROL atom
        return [(len(t) // 5, "2" if "WAIT" in t else "3" * (len(t) // 5), t)
                for t in texts]
    assert ttext.verify(faithful, groups, n_messages=20) == []
    bad = ttext.verify(control, groups)
    assert bad and all("WAIT" in g for g in bad)


@test("jtty.ndasd.auth")
def t_jtty_ndasd_auth():
    # ndasd tells the JTTY bearer whether the authenticator is in use, so
    # its MTU check applies the 416-octet ceiling.
    import ndasd
    from ndas.ptt import open_ptt
    p = ndasd.build_parser()
    base = ["--call", "QA1ABC", "--peer", "QB2DEF", "--dry-run",
            "--bearer", "jtty"]
    plain = ndasd.make_bearer(p.parse_args(base), open_ptt("null"))
    assert not plain.authenticated and plain.mtu_ceiling == 448
    auth = ndasd.make_bearer(p.parse_args(base + ["--psk", "00" * 16]),
                             open_ptt("null"))
    assert auth.authenticated and auth.mtu_ceiling == 416
    try:
        auth.check_mtu(440)
    except ValueError:
        pass
    else:
        raise AssertionError("MTU 440 accepted with the authenticator")
