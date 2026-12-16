#!/usr/bin/env python3
"""The whole test suite, with no third-party test framework.

    python3 tests/run_tests.py            # everything
    python3 tests/run_tests.py -k morse   # just the matching tests

Tests that need numpy are skipped, not failed, when it is absent, so the
protocol layers can be checked on a bare Python install.
"""
from __future__ import annotations

import argparse
import os
import sys
import traceback

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import logging
logging.disable(logging.CRITICAL)      # the modules log deliberately; be quiet

TESTS = []


def test(name):
    def deco(fn):
        TESTS.append((name, fn))
        return fn
    return deco


class Skip(Exception):
    pass


def need_numpy():
    try:
        import numpy  # noqa: F401
    except ImportError:
        raise Skip("numpy not installed")


# ------------------------------------------------------------------ ndas core

@test("ndas.crc")
def t_crc():
    from ndas import crc
    crc.self_test()
    assert crc.crc16_ccitt(b"123456789") == 0x29B1
    assert crc.crc8_autosar(b"123456789") == 0xDF
    from ndas.bits import int_to_bits, octets_to_bits
    m = octets_to_bits(b"\xde\xad\xbe\xef")
    c = crc.crc12_jtty(m)
    assert crc.crc12_jtty(m + int_to_bits(c, 12)) == 0, "CRC-12 codeword check"


@test("ndas.bits")
def t_bits():
    from ndas.bits import (BitReader, BitWriter, bits_to_octets,
                           bits_to_octets_lossy, octets_to_bits)
    assert octets_to_bits(b"\x81") == [1, 0, 0, 0, 0, 0, 0, 1]
    for n in range(1, 40):
        data = bytes((i * 13 + n) % 256 for i in range(n))
        assert bits_to_octets(octets_to_bits(data)) == data
    whole, pad = bits_to_octets_lossy(octets_to_bits(b"\xff") + [0, 0, 0])
    assert whole == b"\xff" and pad == [0, 0, 0]
    w = BitWriter().add(5, 4).add(3, 2).add(1, 1)
    r = BitReader(w.octets())
    assert (r.read(4), r.read(2), r.read(1)) == (5, 3, 1)


@test("ndas.pdu.roundtrip")
def t_pdu():
    from ndas import pdu as P
    from ndas.pdu import Cont, FcsMode, Pdu, PduError, Type
    p = Pdu(lid=1, cont=Cont.SOLE, payload=b"\x45\x00\x00\x14")
    assert p.header() == bytes([0x08])
    assert Pdu.decode(p.encode()).payload == p.payload
    a = P.ack(2, 0b11100000)
    assert a.fcs_width == 1
    assert Pdu.decode(a.encode()).payload == a.payload
    # SOLE with SEQ != 0 is a specification violation.
    try:
        Pdu(lid=0, cont=Cont.SOLE, seq=1)
        raise AssertionError("SOLE seq!=0 accepted")
    except PduError:
        pass
    # Every single-bit corruption must be caught by the FCS.
    wire = bytearray(p.encode())
    caught = 0
    for i in range(len(wire)):
        for b in range(8):
            w = bytearray(wire)
            w[i] ^= (1 << b)
            try:
                Pdu.decode(bytes(w))
            except PduError:
                caught += 1
    assert caught == len(wire) * 8, f"only {caught} of {len(wire) * 8} caught"


@test("ndas.pdu.control")
def t_control():
    from ndas import pdu as P
    from ndas.pdu import Pdu
    h = P.hello(1, "qa1abc", 128, profile=1)
    assert P.parse_hello(Pdu.decode(h.encode())) == (1, "QA1ABC", 128)
    b = P.beacon("qa1abc", "FN42", 0b1010)
    assert P.parse_beacon(Pdu.decode(b.encode())) == ("QA1ABC", "FN42", 10)
    m = P.mapping(1, [(4, 24, bytes([192, 0, 2])), (4, 32, bytes([192, 0, 2, 1]))])
    got = P.parse_mapping(Pdu.decode(m.encode()))
    assert got[0][:2] == (4, 24) and got[1] == (4, 32, bytes([192, 0, 2, 1]))


@test("ndas.frag")
def t_frag():
    from ndas.frag import MAX_FRAGMENTS, Reassembler, fragment
    from ndas.pdu import PduError
    dg = bytes(range(100))
    fr = fragment(dg, 16, lid=1)
    R = Reassembler(mtu=128)
    out = None
    for p in fr:
        out = R.feed(p) or out
    assert out == dg
    # Reordered after the FIRST.
    R.reset()
    out = None
    for p in [fr[0]] + list(reversed(fr[1:])):
        out = R.feed(p) or out
    assert out == dg
    # A lost FIRST must not allocate state (Section 10.5).
    R.reset()
    for p in fr[1:]:
        assert R.feed(p) is None
    assert R.pending(1) is None
    # More than eight fragments is refused, not truncated.
    try:
        fragment(bytes(200), 16, lid=0)
        raise AssertionError("oversize accepted")
    except PduError:
        pass
    # MTU is enforced against the sender's indices.
    R2 = Reassembler(mtu=32)
    out = None
    for p in fr:
        out = R2.feed(p) or out
    assert out is None and R2.stats["oversize"] == 1


@test("ndas.compress")
def t_compress():
    from ndas import inet
    from ndas.compress import Compressor, Context
    from ndas.inet import (PROTO_ICMP, PROTO_TCP, PROTO_UDP, ICMPEcho, IPv4,
                           TCP, UDP, ipv4_pseudo_header)
    ctx = Context(v4_src=inet.addr("192.0.2.1"), v4_dst=inet.addr("192.0.2.2"),
                  udp_sport=5000, udp_dport=5000, tcp_sport=1234,
                  tcp_dport=80)
    C = Compressor(ctx)                     # the sender
    RX = Compressor(ctx.mirror())           # the receiver: rx_ctx == ctx

    pay = b"hello narrowband"
    ps = ipv4_pseudo_header(ctx.v4_src, ctx.v4_dst, PROTO_UDP, 8 + len(pay))
    pkt = (IPv4(0, 28 + len(pay), 0, 0, 64, PROTO_UDP, ctx.v4_src,
                ctx.v4_dst).build()
           + UDP(5000, 5000, 8 + len(pay), pay).build(ps))
    rid, res = C.compress(pkt)
    assert rid == 1 and len(res) == len(pay), (rid, len(res))
    assert RX.decompress(rid, res) == pkt

    # Rule 2: IPv4 + ICMP Echo, a 5-octet residue then the Echo data.
    msg = ICMPEcho(8, 0x1234, 7, b"12345678").build()
    pktE = IPv4(0, 20 + len(msg), 0, 0, 64, PROTO_ICMP, ctx.v4_src,
                ctx.v4_dst).build() + msg
    rid, res = C.compress(pktE)
    assert rid == 2 and len(res) == 5 + 8, (rid, len(res))
    assert RX.decompress(rid, res) == pktE

    # Rule 3: stateless, an 11-octet residue; a SYN without options qualifies.
    def tcp(seq, ack, flags, data=b""):
        t = TCP(1234, 80, seq, ack, flags, 1024, 0, data)
        p = ipv4_pseudo_header(ctx.v4_src, ctx.v4_dst, PROTO_TCP, 20 + len(data))
        return (IPv4(0, 40 + len(data), 0, 0, 64, PROTO_TCP, ctx.v4_src,
                     ctx.v4_dst).build() + t.build(p))
    for seg in (tcp(0xDEAD1000, 0, 0x02),
                tcp(0xDEAD1001, 1, 0x18, b"GET /")):
        rid, res = C.compress(seg)
        assert rid == 3 and len(res) == 11 + len(seg) - 40, (rid, len(res))
        assert RX.decompress(rid, res) == seg

    # A packet matching nothing falls back cleanly.
    odd = IPv4(0, 28, 0, 0, 64, PROTO_UDP, inet.addr("10.1.1.1"),
               ctx.v4_dst).build() + UDP(1, 2, 8, b"").build(
        ipv4_pseudo_header(inet.addr("10.1.1.1"), ctx.v4_dst, PROTO_UDP, 8))
    assert C.compress(odd) == (None, odd)


@test("ndas.access")
def t_access():
    import random

    from ndas.access import (ChannelAccess, ChannelBusy, DutyCycle,
                             DutyExhausted, Identifier)
    t = [0.0]
    clk = lambda: t[0]

    def adv(s):
        t[0] += s
    d = DutyCycle(percent=50.0, clock=clk)
    assert d.budget == 300.0
    d.charge(300.0)
    t[0] = 300.0
    assert d.budget == 0.0 and not d.permits(1.0)
    t[0] = 901.0
    assert d.budget == 300.0

    t[0] = 0.0
    a = ChannelAccess(lambda: True, t_lbt=1.0, duty=DutyCycle(clock=clk),
                      sleep=adv, clock=clk, rng=random.Random(1))
    try:
        a.acquire(5.0)
        raise AssertionError("transmitted on a busy channel")
    except ChannelBusy:
        pass
    assert a.stats["deferrals"] == 8

    a2 = ChannelAccess(lambda: False, t_lbt=0.01,
                       duty=DutyCycle(percent=1.0, clock=clk), clock=clk,
                       sleep=adv)
    try:
        a2.acquire(100.0)
        raise AssertionError("ignored the duty cycle")
    except DutyExhausted:
        pass
    a2.acquire(100.0, is_identification=True)   # Section 9.2 exemption

    for bad in ("", "N0CALL", "MYCALL"):
        try:
            Identifier(bad)
            raise AssertionError(f"accepted {bad!r}")
        except ValueError:
            pass
    i = Identifier("W1AW", t_id=540.0, clock=clk)
    assert not i.due()
    i.note_transmission()
    assert i.due()
    i.note_identification()
    assert not i.due()


@test("ndas.auth")
def t_auth():
    from ndas.auth import AuthError, Authenticator
    key = b"0123456789abcdef"
    A, B = Authenticator(key), Authenticator(key)
    body = b"\x08\x45\x00\x00\x1c"
    s1 = A.sign(body, "QA1ABC", "QB2DEF")
    assert len(s1) == len(body) + 4
    assert B.verify(s1, "QA1ABC") == body
    s2 = A.sign(body, "QA1ABC", "QB2DEF")
    assert B.verify(s2, "QA1ABC") == body
    try:
        B.verify(s1, "QA1ABC")
        raise AssertionError("replay accepted")
    except AuthError:
        pass
    bad = s2[:-1] + bytes([s2[-1] ^ 1])
    try:
        B.verify(bad, "QA1ABC")
        raise AssertionError("forgery accepted")
    except AuthError:
        pass
    try:
        Authenticator(b"short")
        raise AssertionError("short key accepted")
    except AuthError:
        pass


@test("ndas.engine")
def t_engine():
    from ndas import inet
    from ndas.bearer import loopback_pair
    from ndas.compress import Context
    from ndas.engine import Engine, Policy
    from ndas.inet import PROTO_UDP, IPv4, UDP, ipv4_pseudo_header

    def ctx(sender=True):
        """A's transmit context, or (sender=False) B's."""
        c = Context(v4_src=inet.addr("192.0.2.1"),
                    v4_dst=inet.addr("192.0.2.2"),
                    udp_sport=5000, udp_dport=5000, v4_ttl=64)
        return c if sender else c.mirror()
    ba, bb = loopback_pair(max_pdu=128, rate_bps=7.11)
    got = []
    pol = Policy([(PROTO_UDP, 5000)])
    A = Engine("W1AW", ba, ctx(), policy=pol)
    B = Engine("K1ABC", bb, ctx(False), policy=pol, deliver=got.append)
    A.add_link(1, "K1ABC")
    B.add_link(1, "W1AW")

    pay = b"EMERGENCY QRU QTH FN42"
    ps = ipv4_pseudo_header(inet.addr("192.0.2.1"), inet.addr("192.0.2.2"),
                            PROTO_UDP, 8 + len(pay))
    pkt = (IPv4(0, 28 + len(pay), 0, 0, 64, PROTO_UDP, inet.addr("192.0.2.1"),
                inet.addr("192.0.2.2")).build()
           + UDP(5000, 5000, 8 + len(pay), pay).build(ps))
    assert A.send_datagram(pkt, 1)
    B.poll()
    assert got and got[0] == pkt, "datagram did not survive the engine"
    assert A.stats["octets_saved"] == 28

    # Fragmentation across several PDUs.
    big = pkt + bytes(60)
    big = (IPv4(0, 28 + len(pay) + 60, 0, 0, 64, PROTO_UDP,
                inet.addr("192.0.2.1"), inet.addr("192.0.2.2")).build()
           + UDP(5000, 5000, 8 + len(pay) + 60, pay + bytes(60)).build(
               ipv4_pseudo_header(inet.addr("192.0.2.1"),
                                  inet.addr("192.0.2.2"), PROTO_UDP,
                                  8 + len(pay) + 60)))
    ba2, bb2 = loopback_pair(max_pdu=24, rate_bps=7.11)
    got2 = []
    A2 = Engine("W1AW", ba2, ctx(), policy=pol)
    B2 = Engine("K1ABC", bb2, ctx(False), policy=pol, deliver=got2.append)
    A2.add_link(1, "K1ABC")
    B2.add_link(1, "W1AW")
    assert A2.send_datagram(big, 1)
    assert A2.stats["tx_pdus"] >= 4, A2.stats
    B2.poll()
    assert got2 and got2[0] == big, "fragmented datagram did not survive"

    # The traffic policy refuses what it does not permit.
    pol2 = Policy([(PROTO_UDP, 9999)])
    A3 = Engine("W1AW", loopback_pair()[0], ctx(), policy=pol2)
    A3.add_link(1, "K1ABC")
    assert not A3.send_datagram(pkt, 1)
    assert A3.stats["policy_refused"] == 1


@test("ndas.engine.auth")
def t_engine_auth():
    from ndas import inet
    from ndas.auth import Authenticator
    from ndas.bearer import loopback_pair
    from ndas.compress import Context
    from ndas.engine import Engine, Policy
    from ndas.inet import PROTO_UDP, IPv4, UDP, ipv4_pseudo_header
    key = b"0123456789abcdef"

    def ctx(sender=True):
        """A's transmit context, or (sender=False) B's."""
        c = Context(v4_src=inet.addr("192.0.2.1"),
                    v4_dst=inet.addr("192.0.2.2"),
                    udp_sport=5000, udp_dport=5000, v4_ttl=64)
        return c if sender else c.mirror()
    ba, bb = loopback_pair(max_pdu=128)
    got = []
    pol = Policy([(PROTO_UDP, 5000)])
    A = Engine("W1AW", ba, ctx(), auth=Authenticator(key), policy=pol)
    B = Engine("K1ABC", bb, ctx(False), auth=Authenticator(key), policy=pol,
               deliver=got.append)
    A.add_link(1, "K1ABC")
    B.add_link(1, "W1AW")
    pay = b"AUTHENTICATED"
    ps = ipv4_pseudo_header(inet.addr("192.0.2.1"), inet.addr("192.0.2.2"),
                            PROTO_UDP, 8 + len(pay))
    pkt = (IPv4(0, 28 + len(pay), 0, 0, 64, PROTO_UDP, inet.addr("192.0.2.1"),
                inet.addr("192.0.2.2")).build()
           + UDP(5000, 5000, 8 + len(pay), pay).build(ps))
    assert A.send_datagram(pkt, 1)
    B.poll()
    assert got and got[0] == pkt

    # A station with the wrong key must reject everything.
    ba2, bb2 = loopback_pair(max_pdu=128)
    got2 = []
    A2 = Engine("W1AW", ba2, ctx(), auth=Authenticator(key), policy=pol)
    B2 = Engine("K1ABC", bb2, ctx(False), auth=Authenticator(b"f" * 16),
                policy=pol, deliver=got2.append)
    A2.add_link(1, "K1ABC")
    B2.add_link(1, "W1AW")
    A2.send_datagram(pkt, 1)
    B2.poll()
    assert not got2 and B2.stats["bad_auth"] == 1


# ----------------------------------------------------------------- ipmorse

@test("morse.codec")
def t_morse_codec():
    from ipmorse import codec
    assert codec.text_units("PARIS") == 43           # plus a 7 u word gap = 50
    assert codec.unit_seconds(20) == 0.06
    assert codec.COSTS["E"] == 4 and codec.COSTS["0"] == 22
    assert codec.ALPHABET_OPT16[:3] == ["E", "I", "T"]
    assert abs(codec.alphabet_cost(codec.ALPHABET_OPT16) - 9.375) < 1e-9
    assert abs(codec.alphabet_cost(codec.ALPHABET_HEX) - 14.375) < 1e-9
    assert abs(codec.bits_per_second(codec.ALPHABET_OPT16, 20) - 7.1111) < 1e-3
    for a in (codec.M_HEX, codec.M_OPT16, codec.M_OPT32):
        for n in range(1, 40):
            data = bytes((i * 11 + n) % 256 for i in range(n))
            assert a.decode_octets(a.encode_octets(data), n) == data


@test("morse.mapping")
def t_morse_mapping():
    from ipmorse import mapping
    mapping.self_test()


@test("morse.modem")
def t_morse_modem():
    need_numpy()
    from ipmorse.modem import self_test
    self_test()


@test("morse.bearer.loopback")
def t_morse_bearer():
    need_numpy()
    import numpy as np

    from ipmorse.bearer import MorseBearer
    from ipmorse.modem import demodulate, modulate_audio
    from ndas.pdu import Cont, Pdu
    b = MorseBearer(wpm=25.0, profile=1, dry_run=True)
    wire = Pdu(lid=1, cont=Cont.SOLE,
               payload=bytes(range(0x45, 0x45 + 20))).encode(b.fcs)
    b.send(wire)
    text = b.sent_text[0]
    # Through real audio and back.
    audio = modulate_audio(text, wpm=25.0)
    b.feed_audio(audio)
    got = b.recv()
    assert got is not None and got.wire == wire, "audio round trip failed"


# ------------------------------------------------------------------- ipjtty

@test("jtty.source.golden")
def t_jtty_source():
    from ipjtty import source
    source.self_test()
    # The published golden vectors, explicitly.
    from ndas.bits import bits_to_int
    w = source.build_payload(source.text5_bits("HELLO"), eom=True)
    assert bits_to_int(w) == 0x11395558D, "TEXT5 HELLO golden vector"
    assert len(source.TEXT5_ALPHABET) == 64


@test("jtty.tbcc")
def t_jtty_tbcc():
    need_numpy()
    from ipjtty import tbcc
    tbcc.self_test()
    assert tbcc.G0 == 0o1167 and tbcc.G1 == 0o1545
    assert tbcc.FRAME_SYMBOLS == 59 and len(tbcc.SYNC) == 13


@test("jtty.modem")
def t_jtty_modem():
    need_numpy()
    from ipjtty.modem import self_test
    self_test()


@test("jtty.bearer.loopback")
def t_jtty_bearer():
    need_numpy()
    import numpy as np

    from ipjtty.bearer import JttyBearer
    from ipjtty.modem import modulate_payload
    from ndas.pdu import Cont, Pdu
    b = JttyBearer(dry_run=True)
    wire = Pdu(lid=1, cont=Cont.SOLE,
               payload=bytes(range(0x45, 0x45 + 20))).encode(b.fcs)
    b.send(wire)
    frames = b.sent_frames[0]
    wave = np.concatenate([modulate_payload(p, f0=b.f0, p=b.params)
                           for p in frames])
    b.feed_audio(wave)
    got = b.recv()
    assert got is not None and got.wire == wire, "JTTY audio round trip failed"


@test("jtty.noise")
def t_jtty_noise():
    need_numpy()
    import numpy as np

    from ipjtty.modem import (Detection, Params, awgn, demodulate, find_frame,
                              modulate_payload)
    from ipjtty.source import build_payload, pdu_to_frames
    p = Params()
    frames = pdu_to_frames(bytes(range(0x45, 0x45 + 20)))
    wave = np.concatenate([modulate_payload(f, f0=1500.0, p=p) for f in frames])
    x = awgn(wave, -8.0, p=p, rng=np.random.default_rng(11))
    det = find_frame(x, f0_centre=1500.0, p=p,
                     search_samples=p.frame_samples - 1, earliest=True)
    assert det is not None and det.start < p.nsps, det
    ok = sum(1 for i in range(len(frames))
             if demodulate(x, Detection(det.start + i * p.frame_samples,
                                        det.f0, det.score, det.nsync),
                           p) == frames[i])
    assert ok == len(frames), f"{ok}/{len(frames)} frames at -8 dB"


# -------------------------------------------------------------------- ipjs8

@test("js8.base32")
def t_js8_base32():
    from ipjs8 import base32
    base32.self_test()
    assert len(base32.DEFAULT_ALPHABET) == 32
    for c in "JQXZ":
        assert c not in base32.DEFAULT_ALPHABET


@test("js8.burst")
def t_js8_burst():
    from ipjs8.burst import (MAX_PDU_OCTETS, BurstError, Reassembler, build,
                             frame_rate, frames_for, native_rate)
    pdu = bytes(range(41))
    fr = build(pdu, bid=1)
    assert len(fr) == frames_for(len(pdu)) == 6
    assert all(len(f) == 9 for f in fr)
    R = Reassembler()
    out = None
    for f in fr:
        out = R.feed(f) or out
    assert out == pdu
    # A missing frame means no delivery.
    R.reset()
    out = None
    for i, f in enumerate(fr):
        if i == 2:
            continue
        out = R.feed(f) or out
    assert out is None and R.missing() == [2]
    assert len(build(bytes(128), 0)) == 16
    try:
        build(bytes(129), 0)
        raise AssertionError("oversize burst accepted")
    except BurstError:
        pass
    # The published rate table.
    assert abs(native_rate("normal") - 4.80) < 1e-9
    assert abs(frame_rate("normal") - 4.267) < 1e-3
    assert abs(frame_rate("js8-40") - 10.667) < 1e-3


@test("js8.api.simulated")
def t_js8_api():
    from ipjs8.api import Js8CallClient, Js8Error
    from ipjs8.base32 import DEFAULT as B32
    from ipjs8.fakejs8call import FakeJs8Call
    from ndas.pdu import Cont, FcsMode, Pdu

    # "The JS8Call API Is Unauthenticated": a non-loopback host is refused.
    try:
        Js8CallClient(host="192.0.2.1")
        raise AssertionError("accepted a remote JS8Call")
    except Js8Error:
        pass

    A = FakeJs8Call("QA1ABC", seed=1)
    B = FakeJs8Call("QB2DEF", seed=2)
    A.peer_with(B)
    ca, cb = Js8CallClient(port=A.port), Js8CallClient(port=B.port)
    try:
        ca.connect()
        cb.connect()
        assert ca.get_callsign() == "QA1ABC"
        pdu = Pdu(lid=1, cont=Cont.SOLE,
                  payload=bytes(range(0x45, 0x45 + 20))).encode(FcsMode.OMITTED)
        assert ca.send_directed("QB2DEF", B32.encode(pdu))
        # "Interface": the queue bound of one.
        assert not ca.send_directed("QB2DEF", B32.encode(pdu))
        d = cb.poll_directed(timeout=3.0)
        assert d is not None and B32.decode(d.text) == pdu
        # A human message must not be misparsed as NDAS traffic.
        B.deliver("QA1ABC", "QB2DEF", "HELLO IS ANYONE THERE")
        h = cb.poll_directed(timeout=1.0)
        if h is not None:
            try:
                B32.decode(h.text)
                raise AssertionError("human text parsed as a PDU")
            except Exception:
                pass
    finally:
        ca.close()
        cb.close()
        A.close()
        B.close()


# ---------------------------------------------------------------- end to end

@test("e2e.loopback.all")
def t_e2e():
    need_numpy()
    import subprocess
    here = os.path.dirname(os.path.abspath(__file__))
    tool = os.path.join(here, "..", "tools", "loopback.py")
    r = subprocess.run([sys.executable, tool, "--payload", "QRU 73"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.count("PASS") == 4, r.stdout     # with js8-native


# --------------------------------------------------------------------------

def _load_extra_tests() -> None:
    """Run tests/tests_*.py with test, Skip and need_numpy in scope.

    Per-area test files register with the same @test decorator, so tests
    can live beside the code they cover without one file growing forever.
    """
    import glob
    here = os.path.dirname(os.path.abspath(__file__))
    for path in sorted(glob.glob(os.path.join(here, "tests_*.py"))):
        scope = {"__name__": os.path.basename(path)[:-3], "__file__": path,
                 "test": test, "Skip": Skip, "need_numpy": need_numpy}
        with open(path) as f:
            exec(compile(f.read(), path, "exec"), scope)


_load_extra_tests()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-k", default="", help="only tests whose name contains this")
    ap.add_argument("-v", action="store_true")
    args = ap.parse_args()

    selected = [(n, f) for n, f in TESTS if args.k in n]
    passed = failed = skipped = 0
    for name, fn in selected:
        try:
            fn()
        except Skip as exc:
            print(f"  SKIP  {name}  ({exc})")
            skipped += 1
        except Exception as exc:
            print(f"  FAIL  {name}  {type(exc).__name__}: {exc}")
            if args.v:
                traceback.print_exc()
            failed += 1
        else:
            print(f"  ok    {name}")
            passed += 1
    print(f"\n{passed} passed, {failed} failed, {skipped} skipped "
          f"({len(selected)} selected of {len(TESTS)})")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
