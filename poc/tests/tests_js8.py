"""JS8 mapping tests: speeds, the J-NATIVE frame and check constant, slot
discipline, the time reference, identification, and J-API turn-taking.

Loaded by run_tests.py, which supplies ``test``, ``Skip`` and ``need_numpy``.
"""

#: JS8-NDAS-MASK as the draft assigns it.
TEST_MASK = 0x5A5


def _raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc:
        return
    raise AssertionError(f"{fn.__name__} did not raise {exc.__name__}")


@test("js8.speeds")
def t_js8_speeds():
    from ipjs8.burst import DEFAULT_SPEED, SPEEDS, guard_time, t_burst
    want = {  # slot, tx, bandwidth, duty, sensitivity, delay, bound
        "slow": (30, 25.28, 25, 84, -28, 0.5, 1.0),
        "normal": (15, 12.64, 50, 84, -24, 0.5, 1.0),
        "fast": (10, 7.90, 80, 79, -20, 0.2, 1.0),
        "js8-40": (6, 3.95, 160, 66, -18, 0.1, 0.5),
        "js8-60": (4, 2.53, 250, 63, -16, 0.1, 0.5),
    }
    for name, (slot, tx, bw, duty, sens, delay, bound) in want.items():
        sp = SPEEDS[name]
        assert (sp.slot, sp.tx, sp.bandwidth, sp.duty, sp.sensitivity,
                sp.tx_delay, sp.time_bound) == \
            (slot, tx, bw, duty, sens, delay, bound), (name, sp)
        # 79 symbols at 12000 samples/s, bandwidth eight times symbol rate.
        assert abs(sp.tx - 79 * sp.nsps / 12000) < 0.005
        # Every slot period divides the day an even number of times.
        assert (86400 / sp.slot) % 2 == 0
    assert DEFAULT_SPEED == "normal"
    # Guard times stated in "Slot Discipline".
    assert abs(guard_time("js8-60") - 1.4) < 0.05
    for s in ("normal", "fast", "js8-40"):
        assert 1.85 <= guard_time(s) <= 2.0, (s, guard_time(s))
    assert abs(guard_time("slow") - 4.2) < 0.05
    assert t_burst("normal") == 60.0
    # JS8Call's numeric speeds.
    assert [SPEEDS[s].submode for s in ("normal", "fast", "js8-40", "slow",
                                        "js8-60")] == [0, 1, 2, 4, 8]


@test("js8.frame.mask")
def t_js8_frame_mask():
    from ipjs8 import frame
    from ipjs8.frame import FrameError
    for bad in (42, -1, 4096):
        _raises(FrameError, frame.check_mask, bad)
    assert frame.check_mask(TEST_MASK) == TEST_MASK
    # The assigned value, the default; it differs from 42 in 7 bit positions.
    assert frame.JS8_NDAS_MASK == 0x5A5 == 1445 == TEST_MASK
    assert frame.check_mask() == frame.check_mask(None) == 0x5A5
    assert bin(frame.JS8_NDAS_MASK ^ frame.JS8_CONSTANT).count("1") == 7

    payload = bytes([0xC1, 1, 2, 3, 4, 5, 6, 7, 8])
    cw = frame.encode(payload, TEST_MASK)
    assert cw < 1 << 87
    info = cw >> 12
    assert info & 7 == 0, "transmission-type bits default to zero"
    # An unmodified JS8Call (constant 42) finds the check fails.
    assert cw & 0xFFF != frame.check(info, 42)
    assert frame.classify(cw, TEST_MASK) == (frame.NDAS, info)
    assert frame.decode(cw, TEST_MASK) == (payload, 0)
    # A receiver configured with another mask does not take it.
    assert frame.classify(cw, 0x123)[0] is None
    # An ordinary JS8 frame (constant 42) is recognised as such.
    ordinary = frame.encode_info(info | 5, frame.JS8_CONSTANT)
    assert frame.classify(ordinary, TEST_MASK)[0] == frame.JS8
    assert frame.decode(ordinary, TEST_MASK) is None
    # Transmission-type bits travel as information bits 72-74, most
    # significant first: the low three bits of the information field.
    flagged = frame.encode(payload, TEST_MASK, 0b101)
    assert (flagged >> 12) & 7 == 0b101
    assert frame.decode(flagged, TEST_MASK) == (payload, 0b101)
    assert frame.encode_info(info | 0b101, TEST_MASK) == flagged
    _raises(FrameError, frame.encode, payload, TEST_MASK, 8)
    # A single bit error is caught by the check.
    assert frame.classify(cw ^ (1 << 40), TEST_MASK)[0] is None
    # The CRC is the plain polynomial remainder: linear, zero for zero.
    assert frame.crc12(0) == 0
    a, b = 0x1234567 << 30, 0x7654321
    assert frame.crc12(a ^ b) == frame.crc12(a) ^ frame.crc12(b)


@test("js8.slots")
def t_js8_slots():
    from ipjs8 import slots
    from ipjs8.nativesim import EPOCH
    assert slots.parity("QA1ABC", "QB2DEF") == 0
    assert slots.parity("qb2def", "qa1abc") == 1
    _raises(ValueError, slots.parity, "QA1ABC", "qa1abc")
    # Whole slot periods since 00:00:00 UTC of the day, not of the minute:
    # JS8 60 has fifteen slots a minute, so 00:01:00 begins an odd slot.
    assert slots.slot_index(EPOCH + 60, "js8-60") == 15
    for sp in ("slow", "normal", "fast", "js8-40", "js8-60"):
        last = slots.slot_index(EPOCH - 0.001, sp)
        first = slots.slot_index(EPOCH, sp)
        assert first == 0 and last % 2 == 1, (sp, last)
        t = slots.next_own_slot(EPOCH + 0.3, "QA1ABC", "QB2DEF", sp)
        assert slots.slot_index(t + 1e-6, sp) % 2 == 0 and t > EPOCH
        u = slots.next_own_slot(EPOCH + 0.3, "QB2DEF", "QA1ABC", sp)
        assert slots.slot_index(u + 1e-6, sp) % 2 == 1
    assert slots.tx_start(EPOCH, "fast") == EPOCH + 0.2


@test("js8.time")
def t_js8_time():
    from ipjs8.slots import Js8TimeError, TimeReference
    tr = TimeReference("GNSS", error=0.8, clock=lambda: 1000.0)
    tr.check("normal")
    _raises(Js8TimeError, tr.check, "js8-40")
    _raises(Js8TimeError, tr.check, "js8-60")
    tr.set_error(1.2)
    _raises(Js8TimeError, tr.check, "slow")
    TimeReference(error=None).check("js8-60")    # unmeasured: logged only
    # Adjustments are recorded; a large one needs confirmation.
    _raises(Js8TimeError, tr.adjust, 2.0, "NTP")
    tr.adjust(0.3, "NTP")
    tr.adjust(2.0, "operator", confirmed=True)
    assert tr.adjustments == [(0.3, "NTP"), (2.0, "operator")]
    assert tr.now() == 1002.3
    assert "NTP" not in tr.describe() and "operator" in tr.describe()


@test("js8.mtu")
def t_js8_mtu():
    from ipjs8.bearer import Js8ApiBearer, Js8NativeBearer
    from ipjs8.burst import (MAX_MTU, MAX_PDU_OCTETS, BurstError, build,
                             frames_for)
    from ndas.frag import fragment
    assert MAX_PDU_OCTETS == 128 and MAX_MTU == 1016
    assert Js8NativeBearer.max_pdu == Js8ApiBearer.max_pdu == 128
    assert frames_for(128) == 16 and frames_for(129) == 17
    _raises(BurstError, build, bytes(129), 0)
    # An uncompressed 128-octet datagram is a 129-octet PDU: two fragments.
    dgram = bytes([0x45]) + bytes(127)
    assert len(fragment(dgram, MAX_PDU_OCTETS - 1, 1)) == 2
    assert len(fragment(bytes([0x45]) + bytes(126), MAX_PDU_OCTETS - 1, 1)) == 1
    assert len(fragment(bytes([0x45]) + bytes(MAX_MTU - 1),
                        MAX_PDU_OCTETS - 1, 1)) == 8


@test("js8.profiles")
def t_js8_profiles():
    from ipjs8.bearer import (PROFILES, Js8ApiBearer, Js8ApiFcsBearer,
                              Js8NativeBearer)
    from ndas.pdu import FcsMode
    assert PROFILES == {0: "J-API", 1: "J-NATIVE", 2: "J-API-FCS"}
    assert (Js8ApiBearer.profile, Js8ApiBearer.fcs) == (0, FcsMode.OMITTED)
    assert (Js8NativeBearer.profile, Js8NativeBearer.fcs) == \
        (1, FcsMode.OMITTED)
    assert (Js8ApiFcsBearer.profile, Js8ApiFcsBearer.fcs) == \
        (2, FcsMode.REQUIRED)


# ------------------------------------------------------------------ J-NATIVE

def _pair(**kw):
    from ipjs8.nativesim import native_pair
    return native_pair("QA1ABC", "QB2DEF", TEST_MASK, **kw)


@test("js8.native.burst")
def t_js8_native_burst():
    from ipjs8 import frame, slots
    from ipjs8.bearer import Js8NativeBearer
    from ipjs8.frame import FrameError
    _raises(FrameError, Js8NativeBearer, "QA1ABC", "QB2DEF", 42)
    assert Js8NativeBearer("QA1ABC", "QB2DEF").mask == 0x5A5

    pa, pb = bytes(range(1, 42)), bytes(range(100, 120))
    a, b, air = _pair()
    a.send(pa)
    b.send(pb)
    air.run_until(lambda: a.inbox and b.inbox, 100)
    assert b.recv().wire == pa and a.recv().wire == pb
    # Lower call sign in even slots, higher in odd, starting tx_delay after
    # the boundary; never two stations in one slot.
    used = set()
    for at, frm, cw in air.log:
        idx = slots.slot_index(at, "normal")
        assert idx % 2 == (0 if frm == "QA1ABC" else 1), (frm, idx)
        assert abs((at % 15) - 0.5) < 1e-6
        assert idx not in used
        used.add(idx)
        # An unmodified JS8Call would discard every one of them.
        assert frame.classify(cw, 0x001)[0] is None
    # Both directions ran while the link was active: no deferrals after the
    # first acquisition, despite each hearing the other every other slot.
    assert a.stats["deferred_slots"] <= 1 and b.stats["deferred_slots"] <= 1


@test("js8.native.lbt")
def t_js8_native_lbt():
    from ipjs8 import frame, slots
    from ipjs8.nativesim import EPOCH
    # Channel acquisition: a signal from another station defers.
    a, b, air = _pair(seed=3)
    air.clock.t = EPOCH + 100
    air.modems.pop("QB2DEF")
    a.send(bytes(16))
    other = frame.encode_info(12345, frame.JS8_CONSTANT)
    for k in range(6):
        a.receive(other, at=air.clock.t, offset=1520.0, frm="QC3GHI")
        air.step()
    assert a.stats["frames_sent"] == 0 and a.stats["deferred_slots"] >= 1
    # Out of the passband it is not a reason to defer.
    a2, b2, air2 = _pair(seed=3)
    air2.clock.t = EPOCH + 100
    air2.modems.pop("QB2DEF")
    a2.send(bytes(16))
    for k in range(6):
        a2.receive(other, at=air2.clock.t, offset=2500.0, frm="QC3GHI")
        air2.step()
    assert a2.stats["frames_sent"] == 2, a2.stats

    # Active link: the peer's frames are not a reason to defer, but a frame
    # from another station or undecodable energy in the preceding slot is.
    a, b, air = _pair(seed=4)
    big = bytes(range(64))
    a.send(big)
    b.send(big)
    air.run_until(lambda: a.stats["frames_sent"] >= 2
                  and b.stats["frames_sent"] >= 2)
    d0 = a.stats["deferred_slots"] + b.stats["deferred_slots"]
    air.run(4)
    assert a.stats["deferred_slots"] + b.stats["deferred_slots"] == d0
    assert not a.monitor.acquiring()
    assert a.pending()
    # Energy late in the slot before A's next own slot.
    while not slots.is_own_slot(air.clock.t + 0.02, "QA1ABC", "QB2DEF"):
        air.step()
    sent = a.stats["frames_sent"]
    a.observe_energy(at=air.clock.t, offset=1510.0)
    air.step()
    assert a.stats["frames_sent"] == sent and a.stats["deferred_slots"] > 0
    # An NDAS frame in the peer's slot at another offset is another link's.
    stray = frame.encode(bytes([0xC0]) + bytes(8), TEST_MASK)
    n = a.stats["other_link"]
    a.receive(stray, at=air.clock.t, offset=1530.0)
    assert a.stats["other_link"] == n + 1


@test("js8.native.identify")
def t_js8_native_identify():
    from ipjs8 import frame
    from ipjs8.bearer import Js8NativeBearer
    _raises(ValueError, Js8NativeBearer, "QA1ABC", "QB2DEF", TEST_MASK,
            modem=object())
    a, b, air = _pair(seed=5)
    # Keep A transmitting for well over 540 s: 20 bursts of 4 frames at
    # Normal, every other slot, is 20 minutes.
    for i in range(20):
        a.send(bytes([0x45]) + bytes(31))
    air.run_until(lambda: a.stats["ids_sent"] >= 1, 200)
    assert a.stats["ids_sent"] == 1
    first_id = [at for at, cw, k in a.transmitted if k == "id"][0]
    first_tx = a.transmitted[0][0]
    assert first_id - first_tx <= 540
    # The ID is an ordinary JS8 frame (constant 42) carrying the call sign.
    assert b.ordinary and b.stats["ordinary_rx"] == 1
    cw = [cw for at, cw, k in a.transmitted if k == "id"][0]
    assert frame.classify(cw, TEST_MASK)[0] == frame.JS8
    assert b"QA1ABC" in (b.ordinary[0][1] >> 3).to_bytes(9, "big")
    air.run_until(lambda: not a.pending(), 400)
    # ...and again at the end of the communication.
    ids = a.stats["ids_sent"]
    assert a.end_communication()
    air.run_until(lambda: not a.pending(), 10)
    assert a.stats["ids_sent"] == ids + 1
    assert a.transmitted[-1][2] == "id"
    assert not a.end_communication(), "nothing sent since the last ID"
    # The receiver ignores no NDAS traffic because of the IDs.
    assert len(b.inbox) == 20


@test("js8.native.time")
def t_js8_native_time():
    from ipjs8.slots import Js8TimeError
    a, b, air = _pair(speed="js8-40", error=0.8)
    _raises(Js8TimeError, a.send, bytes(8))
    a, b, air = _pair(speed="normal", error=0.8)
    a.send(bytes(8))                      # within 1 s at Normal
    a.timeref.set_error(1.5)              # lost the time source meanwhile
    air.run(10)
    assert a.stats["frames_sent"] == 0 and a.stats["time_refused"] > 0
    a.timeref.set_error(0.1)
    air.run(10)
    assert a.stats["frames_sent"] == 1


@test("js8.native.engine")
def t_js8_native_engine():
    """A datagram through two NDAS engines over simulated J-NATIVE."""
    from ipjs8.nativesim import native_pair
    from ndas.access import ChannelAccess, DutyCycle
    from ndas.engine import Engine

    a, b, air = native_pair("QA1ABC", "QB2DEF", TEST_MASK)
    clk = air.clock

    def sleep(s):
        clk.t += s

    got = []
    engines = []
    for me, peer, br in (("QA1ABC", "QB2DEF", a), ("QB2DEF", "QA1ABC", b)):
        acc = ChannelAccess(br.is_busy, duty=DutyCycle(clock=clk),
                            sleep=sleep, clock=clk)
        e = Engine(me, br, access=acc, clock=clk,
                   deliver=got.append if me == "QB2DEF" else None)
        e.add_link(1, peer)
        engines.append(e)
    pkt = bytearray(40)
    pkt[0], pkt[3], pkt[9] = 0x45, 40, 17
    pkt = bytes(pkt)
    assert engines[0].send_datagram(pkt, 1)
    for _ in range(60):
        air.step()
        engines[1].poll()
        if got:
            break
    assert got and got[0][:20] == pkt[:20], got


@test("js8.burst.length")
def t_js8_burst_length():
    """The final segment's length in the transmission-type bits: exact PDU
    length, whatever the PDU ends with."""
    from ipjs8.burst import BurstFrame, Reassembler, build
    for n in range(1, 129):
        for tail in (b"\x00", b"\x5a"):
            pdu = bytes((i * 7 + 1) & 0xFF for i in range(n - 1)) + tail
            frames = build(pdu, n & 3)
            assert len(frames) == -(-n // 8)
            last = frames[-1]
            assert last.ttype == (n - 1) % 8, (n, last.ttype)
            assert all(f.ttype == 0 for f in frames[:-1])
            r = Reassembler()
            out = [r.feed(f.payload, f.ttype) for f in frames]
            assert out[-1] == pdu and not any(out[:-1]), n
    # A final segment of 1..8 octets, padding zero.
    for k in range(1, 9):
        f = build(bytes([0xC3] * (8 + k)), 0)
        assert [x.ttype for x in f] == [0, k - 1]
        assert f[1].payload[1 + k:] == bytes(8 - k)
    # Non-zero length bits in a frame other than the last: burst discarded.
    frames = build(bytes(range(1, 21)), 2)
    r = Reassembler()
    assert r.feed(frames[0].payload, 0) is None
    assert r.feed(frames[1].payload, 3) is None
    assert r.feed(frames[2].payload, frames[2].ttype) is None
    assert r.stats["bad_ttype"] == 1 and r.stats["delivered"] == 0
    # ...also in a first frame, which then never starts a burst.
    r = Reassembler()
    assert r.feed(frames[0].payload, 1) is None
    for f in frames[1:]:
        assert r.feed(f.payload, f.ttype) is None
    assert r.stats["delivered"] == 0
    # Non-zero padding after the stated length: discarded.
    r = Reassembler()
    bad = bytearray(frames[2].payload)
    bad[-1] = 1
    for f in frames[:2]:
        r.feed(f.payload, f.ttype)
    assert r.feed(bytes(bad), frames[2].ttype) is None
    assert r.stats["bad_padding"] == 1


@test("js8.native.pdu_kinds")
def t_js8_native_pdu_kinds():
    """Compressed and fragmented PDUs, FCS omitted, ending in zero octets,
    through two engines over simulated J-NATIVE."""
    from ipjs8.nativesim import native_pair
    from ndas import inet
    from ndas.access import ChannelAccess, DutyCycle
    from ndas.compress import Context
    from ndas.engine import Engine, Policy
    from ndas.inet import PROTO_UDP, UDP, IPv4, ipv4_pseudo_header

    src, dst = inet.addr("192.0.2.1"), inet.addr("192.0.2.2")

    def udp(payload):
        u = UDP(5000, 5000, 8 + len(payload), payload)
        ps = ipv4_pseudo_header(src, dst, PROTO_UDP, 8 + len(payload))
        ip = IPv4(0, 28 + len(payload), 0, 0, 64, PROTO_UDP, src, dst)
        return ip.build() + u.build(ps)

    for payload in (b"QRU 73\x00\x00", bytes(40), b"X" * 30 + bytes(150)):
        a, b, air = native_pair("QA1ABC", "QB2DEF")
        clk = air.clock
        got, engines = [], []
        for me, peer, br, s_, d_ in (("QA1ABC", "QB2DEF", a, src, dst),
                                     ("QB2DEF", "QA1ABC", b, dst, src)):
            acc = ChannelAccess(lambda: False, duty=DutyCycle(clock=clk),
                                sleep=lambda s: None, clock=clk)
            ctx = Context(v4_src=s_, v4_dst=d_, udp_sport=5000,
                          udp_dport=5000, v4_ttl=64)
            e = Engine(me, br, ctx, mtu=256, policy=Policy([(PROTO_UDP,
                                                             5000)]),
                       access=acc, clock=clk,
                       deliver=got.append if me == "QB2DEF" else None)
            e.add_link(1, peer, mtu=256)
            engines.append(e)
        pkt = udp(payload)
        assert engines[0].send_datagram(pkt, 1)
        for _ in range(400):
            air.step()
            engines[1].poll()
            if got:
                break
        assert got and got[0] == pkt, (len(payload), got)


@test("e2e.loopback.js8_native.default_payload")
def t_e2e_js8_native_default():
    import os
    import subprocess
    import sys
    tool = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                        "tools", "loopback.py")
    try:
        import numpy  # noqa: F401
    except ImportError:
        raise Skip("numpy not installed")
    r = subprocess.run([sys.executable, tool, "--bearer", "js8-native"],
                       capture_output=True, text=True)
    assert r.returncode == 0 and "PASS" in r.stdout, r.stdout + r.stderr


# --------------------------------------------------------------------- J-API

class _StubClient:
    """Enough of Js8CallClient for the bearer, driven by hand."""

    def __init__(self, call="QA1ABC", speed="normal", offset=1500):
        self.call, self.speed, self.offset = call, speed, offset
        self.events = []
        self.submitted = []
        self.outstanding = 0

    def poll(self, timeout=0.0):
        return self.events.pop(0) if self.events else None

    def get_callsign(self, wait=3.0):
        return self.call

    def get_speed(self, wait=3.0):
        return self.speed

    def get_freq(self, wait=3.0):
        return {"DIAL": 7078000, "FREQ": 7078000 + self.offset,
                "OFFSET": self.offset}

    def send_directed(self, peer, body):
        if self.outstanding >= 1:
            return False
        self.outstanding += 1
        self.submitted.append(f"{peer} {body}")
        return True

    def tx_complete(self):
        self.outstanding = max(0, self.outstanding - 1)

    def ev(self, kind, value="", **params):
        self.events.append({"type": kind, "value": value, "params": params})


@test("js8.api.turns")
def t_js8_api_turns():
    from ipjs8.bearer import Js8ApiBearer, Js8Refused
    from ipjs8.slots import Js8TimeError, TimeReference
    t = [1000.0]
    clk = lambda: t[0]
    c = _StubClient()
    j = Js8ApiBearer(c, "QB2DEF", clock=clk)
    assert not j.is_busy() and j.callsign == "QA1ABC" and j.offset == 1500

    # Own message in flight, per RIG.PTT: busy until PTT has stayed off for
    # a slot period, since a message may key the transmitter per frame.
    j.send(b"\x45\x00")
    assert c.submitted[-1].startswith("QB2DEF ND") and ":" not in \
        c.submitted[-1]
    assert j.is_busy()
    _raises(Js8Refused, j.send, b"\x45\x01")
    t[0] += 10
    c.ev("RIG.PTT", "on", PTT=True)
    assert j.is_busy()
    t[0] += 12
    c.ev("RIG.PTT", "off", PTT=False)
    assert j.is_busy()
    t[0] += 10
    assert j.is_busy(), "inside one slot period of PTT off"
    t[0] += 6
    assert not j.is_busy() and c.outstanding == 0

    # Receiving from the peer: busy from the first RX.ACTIVITY at its
    # offset until its RX.DIRECTED, then a further slot period.
    c.ev("RX.ACTIVITY", "", OFFSET=1505)
    assert j.is_busy()
    t[0] += 30
    c.ev("RX.ACTIVITY", "", OFFSET=1505)
    assert j.is_busy()
    t[0] += 15
    c.ev("RX.DIRECTED", "QB2DEF: QA1ABC NDAAAA", FROM="QB2DEF",
         TO="QA1ABC", OFFSET=1505, SNR=-5)
    assert j.is_busy()
    t[0] += 14
    assert j.is_busy()
    t[0] += 2
    assert not j.is_busy()
    assert j.recv() is not None

    # Activity that never completes: free T_burst after the last of it,
    # plus the guard.
    c.ev("RX.ACTIVITY", "", OFFSET=1500)
    assert j.is_busy()
    t[0] += 60
    assert j.is_busy()
    t[0] += 15.5
    assert not j.is_busy()

    # Channel acquisition: another station in the passband is a signal for
    # T_lbt; out of the passband it is not.
    c.ev("RX.SPOT", "", CALL="QC3GHI", OFFSET=1540)
    assert j.is_busy()
    t[0] += 5.1
    assert not j.is_busy()
    c.ev("RX.SPOT", "", CALL="QC3GHI", OFFSET=1900)
    c.ev("RX.ACTIVITY", "", OFFSET=600)
    assert not j.is_busy()

    # A human message is surfaced, not decoded.
    c.ev("RX.DIRECTED", "QC3GHI: QA1ABC ARE YOU THERE?", FROM="QC3GHI",
         TO="QA1ABC", OFFSET=1900)
    assert j.recv() is None
    assert j.operator_messages[-1].text == "ARE YOU THERE?"

    # No call sign configured: refuse to operate.
    _raises(Js8Refused, Js8ApiBearer(_StubClient(call=None), "QB2DEF").send,
            b"\x45")
    # Speed is read from JS8Call, and the time-error bound applies.
    k = Js8ApiBearer(_StubClient(speed="js8-40"), "QB2DEF",
                     timeref=TimeReference(error=0.7))
    _raises(Js8TimeError, k.send, b"\x45")
    assert k.speed == "js8-40"


@test("js8.api.protocol")
def t_js8_api_protocol():
    from ipjs8 import api
    from ipjs8.api import Js8CallClient
    from ipjs8.base32 import DEFAULT as B32
    from ipjs8.fakejs8call import FakeJs8Call
    assert (api.PORT_TCP, api.PORT_UDP) == (2442, 2242)
    assert api.directed_body("QA1ABC: QB2DEF NDABC ♢", "QA1ABC",
                             "QB2DEF") == "NDABC"
    assert api.speed_name(2) == "js8-40" and api.speed_name("TURBO") == \
        "js8-40"
    A = FakeJs8Call("QA1ABC", seed=1, offset=1200)
    B = FakeJs8Call("QB2DEF", seed=2)
    A.peer_with(B)
    ca, cb = Js8CallClient(port=A.port), Js8CallClient(port=B.port)
    try:
        ca.connect()
        cb.connect()
        assert ca.get_callsign() == "QA1ABC"
        assert ca.get_speed() == "normal"
        assert ca.get_freq()["OFFSET"] == 1200
        ca.set_speed("fast")
        assert ca.get_speed() == "fast" and A.speed == "fast"
        # STATION.STATUS does not carry the call sign.
        assert "CALLSIGN" not in A._status()
        # "PEER ND..." with a space: delivered.  With a colon: not.
        assert ca.send_directed("QB2DEF", B32.encode(b"\x45\x00"))
        d = cb.poll_directed(timeout=3.0)
        assert A.sent[-1].to == "QB2DEF"
        assert d is not None and d.frm == "QA1ABC" and d.offset == 1200
        assert B32.decode(d.text) == b"\x45\x00"
        ca.tx_complete()
        ca._send("TX.SEND_MESSAGE", "QB2DEF: " + B32.encode(b"\x45\x00"))
        assert cb.poll_directed(timeout=0.5) is None
    finally:
        for x in (ca, cb, A, B):
            x.close()


@test("js8.api.bearer.simulated")
def t_js8_api_bearer():
    """Two J-API bearers through the simulator, including J-API-FCS."""
    from ipjs8.api import Js8CallClient
    from ipjs8.bearer import Js8ApiBearer, Js8ApiFcsBearer, Js8Refused
    from ipjs8.fakejs8call import FakeJs8Call
    for cls in (Js8ApiBearer, Js8ApiFcsBearer):
        A = FakeJs8Call("QA1ABC", seed=1)
        B = FakeJs8Call("QB2DEF", seed=2)
        A.peer_with(B)
        ca, cb = Js8CallClient(port=A.port), Js8CallClient(port=B.port)
        try:
            ca.connect()
            cb.connect()
            ja, jb = cls(ca, "QB2DEF"), cls(cb, "QA1ABC")
            assert ja.identify("QA1ABC") == 0.0
            ja.send(b"\x45\x00\x01")
            got = jb.recv(timeout=3.0)
            assert got is not None and got.wire == b"\x45\x00\x01"
            # The simulator unkeyed at once, but a further frame could still
            # follow within a slot period, so A may not submit yet, and B is
            # in its guard after A's message.
            assert ja.is_busy() and jb.is_busy()
            try:
                ja.send(b"\x45")
                raise AssertionError("submitted during own transmission")
            except Js8Refused:
                pass
        finally:
            for x in (ca, cb, A, B):
                x.close()


@test("js8.api.completion_fallback")
def t_js8_api_completion_fallback():
    """No RIG.PTT for a message: assume it occupies 1 + ceil(C/6) slots from
    the next boundary and ends one slot period later."""
    from ipjs8 import burst
    from ipjs8.bearer import Js8ApiBearer
    from ipjs8.base32 import DEFAULT as B32
    from ipjs8.slots import TimeReference
    t = [1000.0]
    utc = [1797379200.0 + 4.0]        # 4 s into a Normal slot
    c = _StubClient()
    j = Js8ApiBearer(c, "QB2DEF", clock=lambda: t[0],
                     timeref=TimeReference(error=0.1, clock=lambda: utc[0]))
    wire = bytes(range(22))
    text = B32.encode(wire)
    f = burst.api_frames_bound(len(text))
    assert f == 1 + -(-len(text) // 6) == 8          # 38 characters
    j.send(wire)
    done = 1000.0 - 4.0 + (f + 2) * 15.0
    t[0] = done - 0.5
    assert j.is_busy() and c.outstanding == 1
    t[0] = done + 0.01
    assert not j.is_busy() and c.outstanding == 0
    # The duty cycle is charged the same F frames.
    assert abs(j.airtime(22) - 8 * 12.64) < 1e-9
    # The frame-count model: one directed frame, then data frames.
    assert j.frames_for(22) == 1 + -(-38 // 10) == 5
    assert Js8ApiBearer(_StubClient(speed="fast"), "QB2DEF",
                        speed="fast").frames_for(22) == 1 + -(-38 // 7)
