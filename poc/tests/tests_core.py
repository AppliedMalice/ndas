"""Tests for the NDAS core and the Morse mapping against the revised draft.

Loaded by run_tests.py, which puts ``test``, ``Skip`` and ``need_numpy`` in
scope.  Example call signs are QA1ABC and QB2DEF, which cannot collide with a
real station, and example addresses are from 192.0.2.0/24.
"""


# ------------------------------------------------------------------ helpers

def _quick_access(bearer):
    """Channel access with a simulated clock, so tests never really wait."""
    from ndas.access import ChannelAccess, DutyCycle
    t = [0.0]

    def sleep(s):
        t[0] += s
    clock = lambda: t[0]
    return ChannelAccess(bearer.is_busy, duty=DutyCycle(clock=clock),
                         sleep=sleep, clock=clock)


def _engine(call, bearer, ctx=None, **kw):
    from ndas.engine import Engine
    return Engine(call, bearer, ctx, access=_quick_access(bearer), **kw)


def _morse_pair(**kw):
    """Two dry-run Morse bearers wired together at the character level."""
    from ipmorse.bearer import MorseBearer
    a = MorseBearer(dry_run=True, **kw)
    b = MorseBearer(dry_run=True, **kw)
    return a, b


def _relay(src, dst):
    """Copy everything *src* has keyed since the last relay to *dst*."""
    n = getattr(src, "_relayed", 0)
    for text in src.sent_text[n:]:
        dst.feed_text(text)
    src._relayed = len(src.sent_text)


def _worked_context():
    from ndas import inet
    from ndas.compress import Context
    return Context(v4_src=inet.addr("192.0.2.1"), v4_dst=inet.addr("192.0.2.2"),
                   udp_sport=5000, udp_dport=5000, v4_ttl=64)


def _udp(payload, src="192.0.2.1", dst="192.0.2.2", port=5000):
    from ndas import inet
    from ndas.inet import PROTO_UDP, IPv4, UDP, ipv4_pseudo_header
    s, d = inet.addr(src), inet.addr(dst)
    n = 8 + len(payload)
    return (IPv4(0, 20 + n, 0, 0, 64, PROTO_UDP, s, d).build()
            + UDP(port, port, n, payload).build(
                ipv4_pseudo_header(s, d, PROTO_UDP, n)))


# ------------------------------------------------------- the worked example

@test("core.worked_example")
def t_worked_example():
    """Appendix "Worked Example", end to end, byte for byte."""
    from ipmorse import mapping
    from ipmorse.bearer import MorseBearer
    from ndas.compress import Compressor
    from ndas.pdu import Cont, Pdu, Type

    dgram = _udp(b"QRU QTH FN42 73")
    assert dgram == bytes.fromhex(
        "45 00 00 2b 00 00 00 00 40 11 f6 be c0 00 02 01"
        "c0 00 02 02 13 88 13 88 00 17 47 0d 51 52 55 20"
        "51 54 48 20 46 4e 34 32 20 37 33")
    assert dgram[10:12] == b"\xf6\xbe" and dgram[26:28] == b"\x47\x0d"

    C = Compressor(_worked_context())
    rid, residue = C.compress(dgram)
    assert rid == 1 and residue == b"QRU QTH FN42 73"

    wire = Pdu(lid=1, type=Type.CSOLE, param=1, payload=residue).encode()
    assert wire == bytes.fromhex(
        "9d 01 51 52 55 20 51 54 48 20 46 4e 34 32 20 37 33 a7 f5")
    text = mapping.encode(wire, 1)
    assert text == "<CT>1RFEISISTSSTESISNNMTENDNGANATTEAHAAUHKS<AR>"
    assert len(text) - len("<CT>1<AR>") == 38
    assert mapping.units(text) == 350
    assert abs(mapping.units(text) * 0.06 - 21.0) < 1e-9

    # The receiver: 38 symbols -> 19 octets, FCS, TYPE 7 PARAM 1, rule 1.
    prof, got = mapping.decode(text)
    p = Pdu.decode(got)
    assert prof.id == 1 and p.type is Type.CSOLE and p.rule_id == 1
    rx = Compressor(_worked_context().mirror())
    assert rx.decompress(p.rule_id, p.payload) == dgram

    # The same datagram uncompressed: 46 octets, 92 symbols, 696 u.
    plain = Pdu(lid=1, cont=Cont.SOLE, payload=dgram).encode()
    ptext = mapping.encode(plain, 1)
    assert len(plain) == 46 and len(ptext) - len("<CT>1<AR>") == 92
    assert mapping.units(ptext) == 696

    # And through the engine and a Morse bearer: exactly that string keyed.
    from ndas.engine import Policy
    from ndas.inet import PROTO_UDP
    ba, bb = _morse_pair(wpm=20.0, profile=1)
    got_dg = []
    pol = Policy([(PROTO_UDP, 5000)])
    A = _engine("QA1ABC", ba, _worked_context(), policy=pol)
    B = _engine("QB2DEF", bb, _worked_context().mirror(), policy=pol,
                deliver=got_dg.append)
    A.add_link(1, "QB2DEF", profile=1)
    B.add_link(1, "QA1ABC", profile=1)
    assert A.send_datagram(dgram, 1)
    assert ba.sent_text == [text]
    _relay(ba, bb)
    B.poll()
    assert got_dg == [dgram]


@test("core.worked_example.hello")
def t_worked_hello():
    """Appendix "Link Establishment": the HELLO and HELLO-ACK bytes and Morse
    strings, produced by two engines over Morse."""
    from ipmorse import mapping
    from ndas import pdu as P

    h = P.hello(0b0111, "QA1ABC", 128, 1)
    assert h.payload == bytes.fromhex("76 51 41 31 41 42 43 00 80")
    assert h.encode() == bytes.fromhex("88 01 76 51 41 31 41 42 43 00 80 0f 93")
    ha = P.hello(1, "QB2DEF", 128, 1, ack=True)
    assert ha.encode() == bytes.fromhex(
        "8d 01 16 51 42 32 44 45 46 00 80 f1 50")

    ba, bb = _morse_pair(wpm=20.0, profile=1)
    A = _engine("QA1ABC", ba)
    B = _engine("QB2DEF", bb)
    assert A.hello("QB2DEF") == 0b0111
    assert ba.sent_text[-1] == "<CT>1MMEIHDSINIAININTNAEEMEEKRA<AR>"
    assert mapping.units(ba.sent_text[-1]) == 246
    assert not A.links and A.pending == {"QB2DEF": 0b0111}
    _relay(ba, bb)
    B.poll()
    assert bb.sent_text[-1] == "<CT>1MFEIIDSINTATNNNSNDEEMEKISE<AR>"
    assert mapping.units(bb.sent_text[-1]) == 246
    assert B.links[1].peer_call == "QA1ABC" and B.links[1].established
    _relay(bb, ba)
    A.poll()
    assert A.links[1].peer_call == "QB2DEF" and A.links[1].established
    assert A.links[1].mtu == 128 and A.links[1].profile == 1
    assert not A.pending
    # "The exchange costs 29.5 seconds of airtime".
    assert abs((246 + 246) * 0.06 - 29.52) < 1e-9


# ------------------------------------------------------------ link identifiers

def _hello_pair():
    from ndas.bearer import loopback_pair
    ba, bb = loopback_pair()
    return ba, bb, _engine("QA1ABC", ba), _engine("QB2DEF", bb)


def _last(bearer):
    from ndas.pdu import Pdu
    return Pdu.decode(bearer.sent[-1])


@test("core.lid.bitmap")
def t_lid_bitmap():
    """HELLO's PROPLID is a bitmap of the LIDs the initiator can use; bit
    0b1000 MUST be 0; the header carries LID 0."""
    from ndas import pdu as P
    from ndas.pdu import Pdu, PduError
    assert P.lid_bitmap([1, 3]) == 0b0101
    assert P.bitmap_lids(0b0110) == {2, 3}
    h = P.hello(0b0101, "QA1ABC", 128, 0)
    assert h.lid == 0 and P.parse_hello(Pdu.decode(h.encode()))[0] == 0b0101
    for bad in (0, 0b1000, 0b1001):
        try:
            P.hello(bad, "QA1ABC", 128, 0)
            raise AssertionError(f"PROPLID 0b{bad:04b} accepted")
        except PduError:
            pass
    ba, bb, A, B = _hello_pair()
    # A LID used for a link to the same peer counts as usable.
    A.add_link(2, "QB2DEF")
    A.add_link(1, "QC3GHI")
    assert A.hello("QB2DEF") == 0b0110


@test("core.lid.override")
def t_lid_override():
    """The responder picks an offered LID that is not its link to another
    station, and both ends then use it."""
    from ndas.pdu import Type, parse_hello
    ba, bb, A, B = _hello_pair()
    B.add_link(1, "QC3GHI")
    assert A.hello("QB2DEF") == 0b0111
    B.poll()
    ack = _last(bb)
    assert ack.type is Type.HELLO_ACK and parse_hello(ack)[0] == 2
    assert B.links[2].peer_call == "QA1ABC" and B.links[1].peer_call == "QC3GHI"
    A.poll()
    assert 1 not in A.links and A.links[2].established
    assert A.links[2].peer_call == "QB2DEF"


@test("core.lid.no_conflict")
def t_lid_no_conflict():
    """The initiator offers only LIDs it can use, so the responder's choice
    never collides with the initiator's other links."""
    ba, bb, A, B = _hello_pair()
    A.add_link(2, "QC3GHI")
    B.add_link(1, "QD4JKL")
    assert A.hello("QB2DEF") == 0b0101      # 2 is QC3GHI's at A
    B.poll()                                 # 1 is taken at B: chooses 3
    A.poll()
    assert A.links[3].peer_call == "QB2DEF" and B.links[3].peer_call == "QA1ABC"
    assert A.links[2].peer_call == "QC3GHI" and B.links[1].peer_call == "QD4JKL"
    assert A.stats["lid_conflicts"] == 0 and not ba.sent[1:]


@test("core.lid.responder_full")
def t_lid_responder_full():
    """No offered LID free at the responder: ABORT, reason 4, on LID 0,
    which discards only the initiator's pending HELLO."""
    from ndas.pdu import Abort, Type
    ba, bb, A, B = _hello_pair()
    A.add_link(3, "QF6PQR")
    for lid, call in ((1, "QC3GHI"), (2, "QD4JKL")):
        B.add_link(lid, call)
    assert A.hello("QB2DEF") == 0b0011
    B.poll()
    ab = _last(bb)
    assert ab.type is Type.ABORT and ab.param == Abort.LID_CONFLICT
    assert ab.lid == 0
    assert all(lk.peer_call != "QA1ABC" for lk in B.links.values())
    A.poll()
    assert not A.pending, "the HELLO attempt must be dropped"
    assert A.links[3].peer_call == "QF6PQR", "an established link survives"


@test("core.lid.unoffered")
def t_lid_unoffered():
    """A HELLO-ACK whose PROPLID was not offered is discarded; LIDs offered
    in a pending HELLO are not given to a third station."""
    from ndas import pdu as P
    from ndas.bearer import Received
    ba, bb, A, B = _hello_pair()
    A.hello("QB2DEF", lids=[1])
    A._handle(Received(P.hello(2, "QB2DEF", 128, 0, ack=True).encode()))
    assert not A.links and A.pending == {"QB2DEF": 0b0001}
    assert A.stats["malformed"] == 1
    # QC3GHI's HELLO offers 1 and 2; 1 is reserved for QB2DEF, so A picks 2.
    A._handle(Received(P.hello(0b0011, "QC3GHI", 128, 0).encode()))
    assert A.links[2].peer_call == "QC3GHI"
    assert A.usable_lids("QD4JKL") == [3]
    A._handle(Received(P.hello(1, "QB2DEF", 128, 0, ack=True).encode()))
    assert A.links[1].peer_call == "QB2DEF" and not A.pending


@test("core.lid.hello_replaces")
def t_lid_hello_replaces():
    """A HELLO from a peer replaces that peer's link state."""
    ba, bb, A, B = _hello_pair()
    B.add_link(3, "QA1ABC")
    A.hello("QB2DEF")
    B.poll()
    assert 3 not in B.links and B.links[1].peer_call == "QA1ABC"


@test("core.lid.zero")
def t_lid_zero():
    """Only BEACON, HELLO, ID, MAP, and a HELLO-ACK or ABORT answering a
    HELLO, may use LID 0: an ECHO on LID 0 is not answered."""
    from ndas import pdu as P
    from ndas.bearer import Received
    ba, bb, A, B = _hello_pair()
    B._handle(Received(P.echo(0, b"hi").encode()))
    assert not bb.sent
    B.add_link(1, "QA1ABC")
    B._handle(Received(P.echo(1, b"hi").encode()))
    assert _last(bb).type is P.Type.ECHO_REPLY


@test("core.hello.profile")
def t_hello_profile():
    """A HELLO proposing an unsupported profile is answered with ABORT 2."""
    from ndas import pdu as P
    from ndas.pdu import Abort, Pdu, Type
    from ipmorse import mapping
    ba, bb = _morse_pair()
    B = _engine("QB2DEF", bb)
    bb.feed_text(mapping.encode(P.hello(0b0111, "QA1ABC", 128, 3).encode(), 1))
    B.poll()
    _, wire = mapping.decode(bb.sent_text[-1])
    ab = Pdu.decode(wire)
    assert ab.type is Type.ABORT and ab.param == Abort.PROFILE_NOT_SUPPORTED
    assert not B.links


# ------------------------------------------------------------------ PDUs

@test("core.pdu.ipv4_only")
def t_pdu_ipv4_only():
    """A SOLE or FIRST whose first payload nibble is not 4 is discarded."""
    from ndas.bearer import Received
    from ndas.pdu import Cont, Pdu, PduError
    v6 = Pdu(lid=1, cont=Cont.SOLE, payload=b"\x60\x00\x00\x00").encode()
    try:
        Pdu.decode(v6)
        raise AssertionError("version 6 accepted")
    except PduError:
        pass
    got = []
    ba, bb, A, B = _hello_pair()
    B.deliver = got.append
    B.add_link(1, "QA1ABC")
    B._handle(Received(v6))
    assert not got and B.stats["malformed"] == 1
    # The traffic policy, too, refuses anything that is not IPv4.
    from ndas.engine import Policy
    assert not Policy([(17, None)]).permits(b"\x60" + bytes(47))


@test("core.pdu.map")
def t_pdu_map():
    """MAP entries whose AF is not 4 are discarded; the rest are kept."""
    from ndas import pdu as P
    from ndas.bits import BitWriter
    from ndas.pdu import Pdu, PduError, Type
    w = (BitWriter().add(6, 4).add(16, 8).add_octets(b"\xfd\x00")
         .add(4, 4).add(24, 8).add_octets(bytes([192, 0, 2])))
    m = Pdu(lid=0, type=Type.MAP, param=2, payload=w.octets())
    assert P.parse_mapping(Pdu.decode(m.encode())) == [(4, 24, bytes([192, 0, 2]))]
    try:
        P.mapping(0, [(6, 16, b"\xfd\x00")])
        raise AssertionError("AF 6 accepted for sending")
    except PduError:
        pass


@test("core.fcs.no_response")
def t_fcs_no_response():
    """No response of any kind, not even a NAK or ACK, to a failed FCS."""
    from ndas import pdu as P
    from ndas.bearer import Received
    from ndas.pdu import Cont, Pdu
    ba, bb, A, B = _hello_pair()
    B.add_link(1, "QA1ABC", arq=True)
    B.arq = True
    good_data = Pdu(lid=1, cont=Cont.SOLE, payload=_udp(b"x")).encode()
    for wire in (good_data, P.echo(1, b"ping").encode(),
                 P.hello(0b0111, "QA1ABC", 128, 0).encode()):
        bad = bytearray(wire)
        bad[-1] ^= 0x01
        B._handle(Received(bytes(bad)))
        B._handle(Received(wire, ok=False))
    assert not bb.sent, "a corrupted PDU drew a response"
    assert B.stats["bad_fcs"] == 6


# ------------------------------------------------------------ compression

@test("core.compress.rule2")
def t_rule2():
    """Rule 2, IPv4 and ICMP Echo: the 33-bit residue padded to 5 octets."""
    from ndas import inet
    from ndas.compress import Compressor
    from ndas.inet import PROTO_ICMP, ICMPEcho, IPv4
    ctx = _worked_context()
    C, RX = Compressor(ctx), Compressor(ctx.mirror())

    def ping(t, ident, seq, data=b"", code=0, corrupt=False):
        msg = bytearray(ICMPEcho(t, ident, seq, data).build())
        if code or t not in (0, 8):
            msg[0], msg[1] = t, code
            msg[2:4] = b"\0\0"
            msg[2:4] = inet.checksum(bytes(msg)).to_bytes(2, "big")
        if corrupt:
            msg[3] ^= 1
        return IPv4(0, 20 + len(msg), 0, 0, 64, PROTO_ICMP, ctx.v4_src,
                    ctx.v4_dst).build() + bytes(msg)

    req = ping(8, 0x1234, 7, b"abcdefgh")
    rid, res = C.compress(req)
    assert rid == 2 and res == bytes.fromhex("891a000380") + b"abcdefgh"
    assert RX.decompress(2, res) == req
    rep = ping(0, 0xBEEF, 0xFFFF)
    rid, res = C.compress(rep)
    assert rid == 2 and res[0] >> 7 == 0 and RX.decompress(2, res) == rep
    # Other types, a non-zero code, or a bad checksum: not compressed.
    for pkt in (ping(3, 0, 0), ping(8, 1, 1, code=1),
                ping(8, 1, 1, corrupt=True)):
        assert C.compress(pkt)[0] is None
    # Non-zero padding bits MUST be discarded.
    bad = bytearray(C.compress(req)[1])
    bad[4] |= 0x01
    try:
        RX.decompress(2, bytes(bad))
        raise AssertionError("non-zero padding accepted")
    except ValueError:
        pass
    # A 56-octet ping over a whole engine.
    from ndas.bearer import loopback_pair
    from ndas.engine import Policy
    ba, bb = loopback_pair()
    got = []
    pol = Policy([(PROTO_ICMP, None)])
    A = _engine("QA1ABC", ba, ctx, policy=pol)
    B = _engine("QB2DEF", bb, ctx.mirror(), policy=pol, deliver=got.append)
    A.add_link(1, "QB2DEF")
    B.add_link(1, "QA1ABC")
    p56 = ping(8, 0x4242, 1, bytes(range(56)))
    assert A.send_datagram(p56, 1)
    B.poll()
    assert got == [p56] and ba.sent[0][1] == 0x02     # CSOLE, rule 2


@test("core.compress.registry")
def t_rule_registry():
    """Rules 1-3 assigned, 4-11 registry (none yet), 12-15 private use, 0
    reserved; an unprovisioned rule is discarded."""
    from ndas import compress as Z
    assert Z.MANDATORY_RULES == (1, 2, 3)
    assert Z.REGISTRY_RULES == tuple(range(4, 12))
    assert Z.PRIVATE_RULES == (12, 13, 14, 15)
    for bad in ([0], [4], [11]):
        try:
            Z.Compressor(Z.Context(), bad)
            raise AssertionError(f"{bad} accepted")
        except ValueError:
            pass
    C = Z.Compressor(Z.Context(), [1, 12])
    for rid in (0, 2, 12):
        try:
            C.decompress(rid, b"")
            raise AssertionError(f"rule {rid} decompressed")
        except ValueError:
            pass


@test("core.compress.rule3")
def t_rule3():
    """Rule 3 is stateless: an 11-octet residue (seq, ack, flags, window);
    any option or a non-zero urgent pointer disqualifies; a lost segment
    costs the next one nothing."""
    from ndas import compress as Z
    from ndas import inet
    from ndas.bearer import loopback_pair
    from ndas.compress import Compressor, Context
    from ndas.engine import Policy
    from ndas.inet import PROTO_TCP, IPv4, TCP, ipv4_pseudo_header
    a, b = inet.addr("192.0.2.1"), inet.addr("192.0.2.2")
    ctx = Context(v4_src=a, v4_dst=b, tcp_sport=1234, tcp_dport=7)
    assert not any(f.startswith("_tcp") or f == "tcp_window"
                   for f in Context.__dataclass_fields__)
    assert not hasattr(Compressor, "observe_sent")
    assert Z.RULE3_RESIDUE == 11

    def seg(src, dst, seq, ack, flags, data=b"", options=b"", win=1024,
            urg=0):
        sp, dp = (1234, 7) if src == a else (7, 1234)
        off = (20 + len(options)) // 4
        hdr = bytearray(TCP(sp, dp, seq, ack, flags, win, urg, b"").build(
            ipv4_pseudo_header(src, dst, PROTO_TCP, 20)))
        hdr[12] = off << 4
        hdr[16:18] = b"\0\0"
        t = bytes(hdr) + options + data
        csum = inet.checksum(ipv4_pseudo_header(src, dst, PROTO_TCP, len(t)) + t)
        t = t[:16] + csum.to_bytes(2, "big") + t[18:]
        return IPv4(0, 20 + len(t), 0, 0, 64, PROTO_TCP, src, dst).build() + t

    C, RX = Compressor(ctx), Compressor(ctx.mirror())
    s1 = seg(a, b, 0x89ABCDEF, 0x70000001, 0x18, b"hello", win=0xFFFF)
    rid, res = C.compress(s1)
    assert rid == 3 and res[:11] == bytes.fromhex(
        "89abcdef 70000001 18 ffff") and res[11:] == b"hello"
    assert RX.decompress(3, res) == s1
    # A fresh decompressor, which has seen nothing, reconstructs any segment.
    s2 = seg(a, b, 5, 6, 0x10)
    assert Compressor(ctx.mirror()).decompress(3, C.compress(s2)[1]) == s2
    # A SYN without options qualifies; with an MSS option, or a non-zero
    # urgent pointer, or a bad checksum, a segment goes uncompressed.
    assert C.compress(seg(a, b, 1000, 0, 0x02))[0] == 3
    mss = b"\x02\x04\x00\x80"
    bad = bytearray(s2)
    bad[-1] ^= 1
    for pkt in (seg(a, b, 1000, 0, 0x02, options=mss),
                seg(a, b, 1, 1, 0x30, urg=1), bytes(bad)):
        assert C.compress(pkt)[0] is None
    # The handshake through two engines: SYN and SYN-ACK carry MSS and go
    # uncompressed; the final ACK is a 15-octet CSOLE PDU.
    ba, bb = loopback_pair()
    got_a, got_b = [], []
    pol = Policy([(PROTO_TCP, None)])
    A = _engine("QA1ABC", ba, ctx, policy=pol, deliver=got_a.append)
    B = _engine("QB2DEF", bb, ctx.mirror(), policy=pol, deliver=got_b.append)
    A.add_link(1, "QB2DEF")
    B.add_link(1, "QA1ABC")
    syn = seg(a, b, 1000, 0, 0x02, options=mss)
    synack = seg(b, a, 0x70000000, 1001, 0x12, options=mss)
    ack = seg(a, b, 1001, 0x70000001, 0x10)
    assert A.send_datagram(syn, 1)
    B.poll()
    assert B.send_datagram(synack, 1)
    A.poll()
    assert A.send_datagram(ack, 1)
    B.poll()
    assert got_b == [syn, ack] and got_a == [synack]
    assert [len(w) for w in ba.sent] == [47, 15] and len(bb.sent[0]) == 47
    assert ba.sent[1][:2] == bytes([0x9d, 0x03])          # CSOLE, rule 3


@test("core.compress.no_v6")
def t_no_v6():
    """IPv6 is gone end to end."""
    from ndas import compress, inet
    for name in ("IPv6", "ICMPv6Echo", "PROTO_ICMPV6"):
        assert not hasattr(inet, name), name
    for name in ("v6_src", "v6_dst", "v6_hop_limit", "icmpv6_ident"):
        assert name not in compress.Context.__dataclass_fields__, name
    try:
        inet.addr("2001:db8::1")
        raise AssertionError("IPv6 address accepted")
    except ValueError:
        pass


# ------------------------------------------------------------------ MSE

@test("core.mse.profiles")
def t_mse_profiles():
    """Profiles 0-2 only, all with the FCS; profile 3 is unassigned."""
    from ipmorse import mapping
    from ipmorse.bearer import MorseBearer
    from ndas.pdu import FcsMode
    assert set(mapping.PROFILES) == {0, 1, 2}
    assert all(p.fcs is FcsMode.REQUIRED for p in mapping.PROFILES.values())
    for bad in (lambda: mapping.encode(b"\x08\x45", 3),
                lambda: mapping.decode("<CT>3EEEE<AR>"),
                lambda: MorseBearer(profile=3)):
        try:
            bad()
            raise AssertionError("profile 3 accepted")
        except (mapping.MappingError, ValueError):
            pass


@test("core.mse.prosign_costs")
def t_prosign_costs():
    """<CT> 18 u, <AR> 16 u, <HH> 18 u; framing 54 u in profile 1, at most
    56 u."""
    from ipmorse import codec, mapping
    assert codec.COSTS["<CT>"] == 18 and codec.COSTS["<AR>"] == 16
    assert codec.COSTS["<HH>"] == 18
    assert mapping.framing_units(1) == 54
    assert max(mapping.framing_units(p) for p in mapping.PROFILES) == 56


@test("core.identify.plain_morse")
def t_identify():
    """Identification on Morse is the call sign keyed as plain Morse outside
    NDAS framing, at no more than 20 WPM; an ID PDU, if sent, is M-HEX."""
    from ipmorse import codec, mapping
    from ipmorse.bearer import MorseBearer
    from ndas import pdu as P

    b = MorseBearer(wpm=30.0, profile=1, dry_run=True)
    secs = b.identify("qa1abc")
    assert b.sent_text == ["QA1ABC"]
    assert mapping.units("QA1ABC") == 78                 # "about 4.7 s"
    assert abs(secs - codec.text_seconds("QA1ABC", 20.0)) < 1e-9
    slow = MorseBearer(wpm=12.0, dry_run=True)
    assert abs(slow.identify("QA1ABC")
               - codec.text_seconds("QA1ABC", 12.0)) < 1e-9

    # The engine identifies through the bearer, not with an ID PDU.
    E = _engine("QA1ABC", b)
    assert E.identify() and b.sent_text[-1] == "QA1ABC"
    assert E.stats["tx_pdus"] == 0

    # An ID PDU goes out in profile 0 whatever the bearer's profile.
    b.send(P.station_id("QA1ABC").encode())
    text = b.sent_text[-1]
    assert text.startswith("<CT>0") and mapping.decode(text)[0].id == 0
    assert abs(mapping.units(text) * 0.06 - 21.7) < 0.05  # "about 21.7 s"


# ------------------------------------------------------- authentication

@test("core.auth.sender")
def t_auth_sender():
    """The MAC input starts with the sender's length-prefixed call sign, so a
    PDU reflected back to its sender does not verify."""
    import hashlib
    import hmac

    from ndas.auth import AuthError, Authenticator, mac_input, tag
    key = b"0123456789abcdef"
    body = b"\x9d\x01hello"
    assert mac_input("qa1abc", body, 5) == (
        b"\x06QA1ABC" + body + (5).to_bytes(8, "big"))
    assert tag(key, "QA1ABC", body, 5) == hmac.new(
        key, b"\x06QA1ABC" + body + (5).to_bytes(8, "big"),
        hashlib.sha256).digest()[:4]
    assert tag(key, "QA1ABC", body, 5) != tag(key, "QB2DEF", body, 5)

    A, B = Authenticator(key), Authenticator(key)
    signed = A.sign(body, "QA1ABC", "QB2DEF")
    try:
        A.verify(signed, "QB2DEF")             # replayed to A as from B
        raise AssertionError("reflected PDU verified")
    except AuthError:
        pass
    assert B.verify(signed, "QA1ABC") == body

    # The window is highest-seen + 1 .. highest-seen + W.
    A2, B2 = Authenticator(key, window=4), Authenticator(key, window=4)
    sig = [A2.sign(body, "QA1ABC", "QB2DEF") for _ in range(10)]
    assert B2.verify(sig[3], "QA1ABC") == body        # counter 3 = -1 + 4
    assert B2.seen[("QA1ABC", False)] == 3
    try:
        B2.verify(sig[8], "QA1ABC")                   # 8 > 3 + 4
        raise AssertionError("counter beyond the window accepted")
    except AuthError:
        pass
    assert B2.verify(sig[7], "QA1ABC") == body        # 7 = 3 + 4


@test("core.auth.engine_hello")
def t_auth_engine_hello():
    """Authenticated link establishment: HELLO and HELLO-ACK are verified
    against the call sign they carry."""
    from ndas.auth import Authenticator
    from ndas.bearer import loopback_pair
    key = b"0123456789abcdef"
    ba, bb = loopback_pair()
    A = _engine("QA1ABC", ba, auth=Authenticator(key))
    B = _engine("QB2DEF", bb, auth=Authenticator(key))
    A.hello("QB2DEF")
    B.poll()
    A.poll()
    assert A.links[1].established and B.links[1].peer_call == "QA1ABC"
    # A forger claiming to be QA1ABC without the key is rejected.
    C = _engine("QA1ABC", bb.peer, auth=Authenticator(b"x" * 16))
    C.hello("QB2DEF", lids=[2])
    B.poll()
    assert B.stats["bad_auth"] == 1 and 2 not in B.links


# ------------------------------------------------------------ MTU, timers

@test("core.mtu")
def t_mtu():
    """Default 128; at least 68; at most eight fragments; above 576 only on
    override."""
    from ndas import engine as E
    from ndas import pdu as P
    from ndas.bearer import Received, loopback_pair
    from ndas.pdu import Abort, Pdu, PduError, Type
    assert E.DEFAULT_MTU == 128
    ba, bb = loopback_pair(max_pdu=128)
    for bad, kw in ((67, {}), (577, {}), (1001, {"allow_large_mtu": True})):
        try:
            _engine("QA1ABC", ba, mtu=bad, **kw)
            raise AssertionError(f"MTU {bad} accepted")
        except E.MtuError:
            pass
    _engine("QA1ABC", ba, mtu=68)
    _engine("QA1ABC", ba, mtu=576)
    _engine("QA1ABC", ba, mtu=1000, allow_large_mtu=True)   # 8 * (128-1-2)
    try:
        _engine("QA1ABC", loopback_pair(max_pdu=10)[0], mtu=128)
        raise AssertionError("MTU beyond eight fragments accepted")
    except E.MtuError:
        pass
    try:
        P.hello(1, "QA1ABC", 60, 0)
        raise AssertionError("advertised MTU 60")
    except PduError:
        pass
    # A HELLO advertising less than 68 is refused with ABORT, reason 3.
    B = _engine("QB2DEF", bb)
    h = Pdu(lid=1, type=Type.HELLO, param=0,
            payload=b"\x16QA1ABC" + (60).to_bytes(2, "big"))
    B._handle(Received(h.encode()))
    ab = Pdu.decode(bb.sent[-1])
    assert ab.type is Type.ABORT and ab.param == Abort.MTU_UNACCEPTABLE
    assert not B.links


@test("core.t_reasm")
def t_treasm():
    """T_reasm = max(900 s, 24 * T_pdu of the largest fragment)."""
    from ipmorse import mapping
    from ipmorse.bearer import MorseBearer
    from ndas.bearer import loopback_pair
    from ndas.frag import Reassembler, fragment, t_reasm_for
    assert t_reasm_for(10.0) == 900.0 and t_reasm_for(100.0) == 2400.0
    E = _engine("QA1ABC", MorseBearer(wpm=20.0, profile=1, dry_run=True))
    want = 24 * mapping.airtime(128, 20.0, 1)
    assert abs(E.reasm.t_reasm - want) < 1e-6 and want > 900
    E2 = _engine("QA1ABC", loopback_pair(max_pdu=24, rate_bps=100.0)[0])
    assert E2.reasm.t_reasm == 900.0
    assert _engine("QA1ABC", loopback_pair()[0], t_reasm=60).reasm.t_reasm == 60
    # Expiry follows the injected clock.
    t = [1000.0]
    R = Reassembler(t_reasm=100.0, clock=lambda: t[0])
    fr = fragment(b"\x45" + bytes(40), 16, lid=1)
    R.feed(fr[0])
    t[0] += 99.0
    assert R.expire() == []
    t[0] += 2.0
    assert R.expire() == [1] and R.stats["timed_out"] == 1


# -------------------------------------------------------------- operation

@test("core.ndasd.control")
def t_ndasd_control():
    """Unattended operation is off by default, refused without a control
    operator, and warns for Morse when enabled."""
    import ndasd
    p = ndasd.build_parser()
    base = ["--call", "QA1ABC", "--peer", "QB2DEF"]
    args = p.parse_args(base + ["--i-am-licensed"])
    assert args.unattended is False and args.mtu == 128
    assert ndasd.control_check(args, True) == (None, [])
    refusal, _ = ndasd.control_check(args, False)
    assert refusal and "unattended" in refusal
    dry = p.parse_args(base + ["--dry-run"])
    assert ndasd.control_check(dry, False) == (None, [])
    un = p.parse_args(base + ["--i-am-licensed", "--unattended"])
    refusal, warns = ndasd.control_check(un, False)
    assert refusal is None and len(warns) == 1 and "United States" in warns[0]
    un_jtty = p.parse_args(base + ["--i-am-licensed", "--unattended",
                                   "--bearer", "jtty"])
    assert ndasd.control_check(un_jtty, False) == (None, [])
    import contextlib
    import io
    for gone in ("--local6", "--remote6"):
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                p.parse_args(base + [gone, "x"])
            raise AssertionError(f"{gone} still accepted")
        except SystemExit:
            pass


@test("core.tun.ipv4_only")
def t_tun_ipv4_only():
    """The TUN interface is made IPv4-only before it is brought up."""
    from ndas import tun as T
    calls = []

    class Done:
        returncode = 0
        stderr = ""
    t = object.__new__(T.Tun)
    t.name, t.mtu = "ndas9", 128
    t._ip = lambda *a: calls.append(("ip",) + a)
    real = T.subprocess.run
    T.subprocess.run = lambda cmd, **kw: calls.append(tuple(cmd)) or Done()
    try:
        t.configure("192.0.2.1", "192.0.2.2")
    finally:
        T.subprocess.run = real
    flat = [" ".join(c) for c in calls]
    i_v6 = next(i for i, c in enumerate(flat) if "disable_ipv6=1" in c)
    i_up = next(i for i, c in enumerate(flat) if c.endswith("up"))
    assert i_v6 < i_up, flat
    assert not any("-6" in c for c in flat)


# ------------------------------------------- bearer interface, JS8 and JTTY

@test("core.engine.bearer_refused")
def t_bearer_refused():
    """A bearer that refuses to send (RuntimeError) is logged, not raised,
    and nothing is charged to the duty cycle."""
    from ndas.bearer import loopback_pair
    ba, _ = loopback_pair()

    class Refused(RuntimeError):
        pass

    def refuse(wire):
        raise Refused("not my turn")
    ba.send = refuse
    E = _engine("QA1ABC", ba, _worked_context())
    E.add_link(1, "QB2DEF")
    assert E.send_datagram(_udp(b"x"), 1) is False
    assert E.stats["refused"] == 1 and E.stats["tx_pdus"] == 0
    assert E.access.duty.used_percent() == 0.0


@test("core.engine.end_communication")
def t_end_communication():
    """End-of-communication identification, through the bearer's own hook
    where it has one."""
    from ndas.bearer import loopback_pair
    ba, _ = loopback_pair()
    E = _engine("QA1ABC", ba, _worked_context())
    E.add_link(1, "QB2DEF")
    assert E.end_communication() is False          # nothing sent yet
    E.send_datagram(_udp(b"x"), 1)
    assert E.end_communication() is True
    assert E.stats["identifications"] == 1
    assert E.end_communication() is False
    calls = []
    ba.end_communication = lambda: calls.append(1) or True
    assert E.end_communication() is True and calls == [1]


@test("core.engine.wallclock")
def t_engine_wallclock():
    """Timers scale with a bearer's elapsed time, the duty cycle with its
    airtime."""
    from ndas.bearer import LoopbackBearer
    b = LoopbackBearer(max_pdu=24, rate_bps=100.0)
    b.wallclock = lambda n: 1000.0
    E = _engine("QA1ABC", b)
    assert E.reasm.t_reasm == 24000.0


@test("core.ndasd.bearer_options")
def t_ndasd_bearer_options():
    """--js8-profile, --js8-mask (default 0x5A5, never 42), --wsjtx-version."""
    import ndasd
    from ndas.ptt import open_ptt
    p = ndasd.build_parser()
    base = ["--call", "QA1ABC", "--peer", "QB2DEF", "--dry-run"]
    a = p.parse_args(base + ["--bearer", "js8", "--js8-profile", "J-NATIVE"])
    assert a.js8_mask == 0x5A5
    for mask in (42, 4096):
        a.js8_mask = mask
        try:
            ndasd.make_bearer(a, open_ptt("null"))
            raise AssertionError(f"mask {mask} accepted")
        except ValueError:
            pass
    a = p.parse_args(base + ["--bearer", "js8", "--js8-profile", "J-NATIVE",
                             "--js8-mask", "0x5a5"])
    assert a.js8_mask == 0x5A5
    assert ndasd.make_bearer(a, open_ptt("null")).name == "js8-native"
    j = p.parse_args(base + ["--bearer", "jtty", "--wsjtx-version", "9.9",
                             "--wsjtx-version-confirmed"])
    b = ndasd.make_bearer(j, open_ptt("null"))
    assert b.wsjtx_version == "9.9"
    j.wsjtx_version_confirmed = False
    try:
        ndasd.make_bearer(j, open_ptt("null"))
        raise AssertionError("unconfirmed WSJT-X version accepted")
    except ValueError:
        pass


@test("e2e.loopback.js8_native")
def t_e2e_js8_native():
    need_numpy()
    import os
    import subprocess
    import sys
    tool = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                        "tools", "loopback.py")
    r = subprocess.run([sys.executable, tool, "--bearer", "js8-native",
                        "--payload", "QRU 73"], capture_output=True, text=True)
    assert r.returncode == 0 and "PASS" in r.stdout, r.stdout + r.stderr


# --------------------------------------------- authentication: whose state

@test("core.auth.per_call_sign")
def t_auth_per_call_sign():
    """Keys and counters belong to the peer call sign, not the LID: they
    carry over when a HELLO moves the link to another LID."""
    from ndas.auth import Authenticator
    from ndas.bearer import loopback_pair
    from ndas.engine import Policy
    from ndas.inet import PROTO_UDP
    key = b"0123456789abcdef"
    ba, bb = loopback_pair()
    got = []
    pol = Policy([(PROTO_UDP, 5000)])
    A = _engine("QA1ABC", ba, _worked_context(), policy=pol,
                auth=Authenticator(key))
    B = _engine("QB2DEF", bb, _worked_context().mirror(), policy=pol,
                auth=Authenticator(key), deliver=got.append)
    A.add_link(1, "QB2DEF")
    B.add_link(1, "QA1ABC")
    for _ in range(3):
        assert A.send_datagram(_udp(b"x"), 1)
    B.poll()
    assert len(got) == 3 and B.auth.seen[("QA1ABC", False)] == 2
    B.add_link(2, "QC3GHI")                 # LID 1 stays QA1ABC's
    A.hello("QB2DEF", lids=[3])
    B.poll()
    A.poll()
    assert A.links[3].peer_call == "QB2DEF" and 1 not in A.links
    assert A.send_datagram(_udp(b"y"), 3)
    B.poll()
    assert got[-1] == _udp(b"y") and B.stats["bad_auth"] == 0
    assert B.auth.seen[("QA1ABC", False)] == 4      # one counter, continued
    # Per-peer keys: a peer with its own key verifies only with it.
    A2 = Authenticator(key, peer_keys={"QB2DEF": b"k" * 16})
    B2 = Authenticator(key, peer_keys={"qa1abc": b"k" * 16})
    assert B2.verify(A2.sign(b"\x08E", "QA1ABC", "QB2DEF"), "QA1ABC") == b"\x08E"


@test("core.auth.lid0")
def t_auth_lid0():
    """On LID 0: BEACON and ID verify against the call sign they carry, on a
    broadcast counter of their own; MAP is neither sent nor accepted; ABORT
    is not authenticated and cancels only a pending HELLO."""
    from ndas import pdu as P
    from ndas.auth import Authenticator
    from ndas.bearer import Received, loopback_pair
    from ndas.pdu import Pdu, Type
    key = b"0123456789abcdef"
    ba, bb = loopback_pair()
    A = _engine("QA1ABC", ba, auth=Authenticator(key))
    B = _engine("QB2DEF", bb, auth=Authenticator(key))
    A.add_link(1, "QB2DEF")
    B.add_link(1, "QA1ABC")
    assert A._emit(P.beacon("QA1ABC", "FN42"))
    assert A._emit(P.station_id("QA1ABC"))
    assert A._emit(P.echo(1, b"hi"))
    B.poll()
    assert B.stats["bad_auth"] == 0 and B.stats["rx_pdus"] == 3
    assert B.auth.seen == {("QA1ABC", True): 1, ("QA1ABC", False): 0}
    # MAP on LID 0: not sent, and refused if received.
    m = P.mapping(0, [(4, 24, bytes([192, 0, 2]))])
    assert not A._emit(m)
    signed = A.auth.sign(m.header() + m.payload, "QA1ABC", "QB2DEF")
    from ndas.crc import crc16_ccitt
    B._handle(Received(signed + crc16_ccitt(signed).to_bytes(2, "big")))
    assert B.stats["bad_auth"] == 1
    # An ABORT answering a HELLO is sent bare, four octets on the wire.
    for lid, call in ((2, "QC3GHI"), (3, "QD4JKL")):
        B.add_link(lid, call)
    A.add_link(2, "QE5MNO")
    A.hello("QB2DEF", lids=[3])
    B.poll()
    assert len(bb.sent[-1]) == 4 and Pdu.decode(bb.sent[-1]).type is Type.ABORT
    A.poll()
    assert not A.pending and set(A.links) == {1, 2}
    assert A.stats["bad_auth"] == 0


# ---------------------------------------------------------------------- ARQ

def _arq_pair(drop_a=(), drop_b=(), t_ack=None, t_frag=None, max_pdu=24):
    """Two ARQ engines on loopback bearers sharing a simulated clock.
    *drop_a* and *drop_b* are the indices of PDUs each station sends that
    the channel loses."""
    import random

    from ndas.access import ChannelAccess, DutyCycle
    from ndas.bearer import loopback_pair
    from ndas.engine import Engine, Policy
    from ndas.inet import PROTO_UDP
    t = [0.0]
    clock = lambda: t[0]
    ba, bb = loopback_pair(max_pdu=max_pdu, rate_bps=100.0)
    for b, drops in ((ba, set(drop_a)), (bb, set(drop_b))):
        real = b.send
        n = [0]

        def send(wire, _real=real, _b=b, _drops=drops, _n=n):
            i = _n[0]
            _n[0] += 1
            if i in _drops:
                _b.sent.append(wire)
                _b.stats["dropped"] += 1
                return _b.airtime(len(wire))
            return _real(wire)
        b.send = send
    got = []
    pol = Policy([(PROTO_UDP, 5000)])

    def eng(call, bearer, ctx, **kw):
        acc = ChannelAccess(bearer.is_busy, duty=DutyCycle(clock=clock),
                            sleep=lambda s: None, clock=clock)
        return Engine(call, bearer, ctx, access=acc, clock=clock, policy=pol,
                      arq=True, t_ack=t_ack, t_frag=t_frag,
                      rng=random.Random(7), **kw)
    A = eng("QA1ABC", ba, _worked_context())
    B = eng("QB2DEF", bb, _worked_context().mirror(), deliver=got.append)
    A.add_link(1, "QB2DEF")
    B.add_link(1, "QA1ABC")

    def run(seconds, until=lambda: False):
        end = t[0] + seconds
        while t[0] < end and not until():
            B.poll()
            A.poll()
            A.tick()
            B.tick()
            t[0] += 1.0
        return t[0]
    return A, B, ba, bb, got, run, t


def _acks(bearer):
    from ndas.pdu import Pdu, Type
    return [Pdu.decode(w).payload[0] for w in bearer.sent
            if Pdu.decode(w).type is Type.ACK]


@test("core.arq.lossless")
def t_arq_lossless():
    """A fragmented datagram is acknowledged once, with every bit set, and
    nothing is retransmitted."""
    A, B, ba, bb, got, run, t = _arq_pair()
    pkt = _udp(bytes(range(50)))
    assert A.send_datagram(pkt, 1)
    n = len(ba.sent)
    assert n == 3                       # 50 octets of residue in 3 fragments
    run(200, lambda: not A._out)
    assert got == [pkt] and _acks(bb) == [0b11100000]
    assert A.stats["arq_acked"] == 1 and A.stats["arq_retransmitted"] == 0
    assert len(ba.sent) == n and not A._out


@test("core.arq.lost_middle")
def t_arq_lost_middle():
    """A lost MORE is reported in the ACK after LAST and resent alone."""
    from ndas.pdu import Pdu
    A, B, ba, bb, got, run, t = _arq_pair(drop_a={1})
    pkt = _udp(bytes(range(50)))
    A.send_datagram(pkt, 1)
    run(200, lambda: not A._out)
    assert got == [pkt]
    assert _acks(bb) == [0b10100000, 0b11100000]
    assert A.stats["arq_retransmitted"] == 1 and A.stats["arq_acked"] == 1
    assert Pdu.decode(ba.sent[3]).seq == 1 and len(ba.sent) == 4
    assert t[0] < 30, "recovered on the ACK, not on a timer"


@test("core.arq.lost_first")
def t_arq_lost_first():
    """With FIRST lost the receiver holds no state and sends nothing; the
    sender resends everything on T_ack expiry, randomized in [1.0, 1.5]."""
    A, B, ba, bb, got, run, t = _arq_pair(drop_a={0})
    pkt = _udp(bytes(range(50)))
    A.send_datagram(pkt, 1)
    assert A._out[1].t_ack == 30.0      # the floor: T_pdu is 2.2 s here
    run(29)
    assert not got and not bb.sent and B.reasm.pending(1) is None
    run(200, lambda: not A._out)
    assert got == [pkt] and _acks(bb) == [0b11100000]
    assert A.stats["arq_retransmitted"] == 3
    assert 30 <= t[0] <= 46


@test("core.arq.lost_ack")
def t_arq_lost_ack():
    """A lost ACK: the sender resends on T_ack expiry and the receiver,
    which carries no datagram identifier, delivers the datagram again and
    ACKs it."""
    A, B, ba, bb, got, run, t = _arq_pair(drop_b={0})
    pkt = _udp(b"QRU QTH FN42 73")
    A.send_datagram(pkt, 1)
    run(200, lambda: not A._out)
    assert got == [pkt, pkt]
    assert _acks(bb) == [0x80, 0x80]
    assert A.stats["arq_acked"] == 1 and A.stats["arq_retransmitted"] == 1


@test("core.arq.abandon")
def t_arq_abandon():
    """N_retry rounds with no ACK: abandoned after T_ack * (1 + 2 + 4 + 8)
    times the randomization, signalled to nobody; the datagram held behind
    it then goes."""
    A, B, ba, bb, got, run, t = _arq_pair(drop_a=set(range(4)))
    first, second = _udp(b"one"), _udp(b"two")
    assert A.send_datagram(first, 1)
    assert A.send_datagram(second, 1)          # held: one in flight per link
    assert len(ba.sent) == 1 and A._queue[1] == [second]
    run(1000, lambda: A.stats["arq_abandoned"])
    assert 15 * 30 <= t[0] <= 15 * 30 * 1.5 + 2
    assert A.stats["arq_retransmitted"] == 3 and got == []
    run(100, lambda: not A._out)
    assert got == [second] and A.stats["arq_acked"] == 1


@test("core.arq.t_frag")
def t_arq_t_frag():
    """A receiver ACKs what it has when T_frag expires; the sender resends
    the missing fragment.  A NAK is accepted as a hint."""
    from ndas import pdu as P
    from ndas.bearer import Received
    A, B, ba, bb, got, run, t = _arq_pair(drop_a={2}, t_ack=10000.0,
                                          t_frag=120.0)
    pkt = _udp(bytes(range(50)))
    A.send_datagram(pkt, 1)
    run(119)
    assert not bb.sent
    run(200, lambda: not A._out)
    assert got == [pkt] and _acks(bb) == [0b11000000, 0b11100000]
    assert 120 <= t[0] < 125
    # NAK: resend what it names, and acknowledge nothing.
    A.send_datagram(_udp(b"nak"), 1)
    n = len(ba.sent)
    bb.inbox.clear()
    A._handle(Received(P.nak(1, 0x80).encode()))
    assert len(ba.sent) == n + 1 and A._out[1].acked == set()


@test("core.arq.report_pdu")
def t_arq_report_pdu():
    """Each ACK tells a bearer with a report_pdu hook the outcome of every
    fragment sent since the previous ACK, exactly once (the JTTY "Frame
    Contiguity" sizer depends on this)."""
    A, B, ba, bb, got, run, t = _arq_pair(drop_a={1})
    seen = []
    ba.report_pdu = lambda octets, ok: seen.append(ok)
    pkt = _udp(bytes(range(50)))
    A.send_datagram(pkt, 1)
    run(200, lambda: not A._out)
    assert got == [pkt]
    assert seen == [True, False, True, True], seen
