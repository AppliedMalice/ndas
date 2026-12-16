#!/usr/bin/env python3
"""End-to-end loopback: two NDAS stations over a simulated channel.

Carries a real IP datagram from one station to the other through the complete
stack -- header compression, fragmentation, PDU framing, the frame check
sequence, the bearer mapping, actual modulation, additive white Gaussian
noise, actual demodulation -- and checks that what arrives is byte-for-byte
what was sent.

No radio, no licence, no Raspberry Pi.  This is the harness referred to in
draft-pesce-ndas-morse-00 Appendix E.

    python3 tools/loopback.py                 # all bearers, clean channel
    python3 tools/loopback.py --snr -10       # with noise
    python3 tools/loopback.py --bearer jtty
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np

from ndas import inet
from ndas.bearer import Received
from ndas.compress import Context
from ndas.engine import Engine, Policy
from ndas.inet import PROTO_UDP, IPv4, IPv6, UDP, ipv4_pseudo_header
from ndas.pdu import FcsMode

LOCAL4, PEER4 = "44.0.0.1", "44.0.0.2"
LOCAL6, PEER6 = "fd00::1", "fd00::2"
PORT = 5000


def make_context(outbound: bool = True) -> Context:
    a, b = (LOCAL4, PEER4) if outbound else (PEER4, LOCAL4)
    a6, b6 = (LOCAL6, PEER6) if outbound else (PEER6, LOCAL6)
    return Context(v4_src=inet.addr(a), v4_dst=inet.addr(b),
                   v6_src=inet.addr(a6), v6_dst=inet.addr(b6),
                   udp_sport=PORT, udp_dport=PORT, v4_ttl=64, v6_hop_limit=64)


def udp4(payload: bytes) -> bytes:
    u = UDP(PORT, PORT, 8 + len(payload), payload)
    ps = ipv4_pseudo_header(inet.addr(LOCAL4), inet.addr(PEER4), PROTO_UDP,
                            8 + len(payload))
    ip = IPv4(0, 20 + 8 + len(payload), 0, 0, 64, PROTO_UDP,
              inet.addr(LOCAL4), inet.addr(PEER4))
    return ip.build() + u.build(ps)


# --------------------------------------------------------------------------
# Channel: a shared air interface that both stations see
# --------------------------------------------------------------------------

class Air:
    """A half-duplex channel carrying waveforms, with optional noise."""

    def __init__(self, snr_db=None, seed: int = 1) -> None:
        self.snr_db = snr_db
        self.rng = np.random.default_rng(seed)
        self.queues = {}
        self.samples = 0

    def register(self, who: str) -> None:
        self.queues[who] = []

    def transmit(self, who: str, wave, noiser) -> None:
        self.samples += len(wave)
        for other in self.queues:
            if other == who:
                continue
            x = wave if self.snr_db is None else noiser(wave, self.snr_db,
                                                        self.rng)
            self.queues[other].append(x)

    def receive(self, who: str):
        q = self.queues[who]
        return q.pop(0) if q else None


# --------------------------------------------------------------------------
# Bearer wiring
# --------------------------------------------------------------------------

def morse_pair(air: Air, wpm: float, profile: int):
    from ipmorse.bearer import MorseBearer
    from ipmorse.modem import awgn, demodulate, modulate_audio

    def build(name: str) -> MorseBearer:
        b = MorseBearer(wpm=wpm, profile=profile, dry_run=False)
        b.name = f"morse/{name}"
        air.register(name)

        def sink(wave, fs, _name=name):
            air.transmit(_name, wave,
                         lambda w, s, r: awgn(w, s, fs=fs, rng=r))
        b.sink = sink

        def source(timeout, _name=name, _b=b):
            return air.receive(_name)
        b.source = source
        return b

    return build("A"), build("B")


def jtty_pair(air: Air, nsps: int):
    from ipjtty.bearer import JttyBearer
    from ipjtty.modem import Params, awgn

    def build(name: str) -> JttyBearer:
        b = JttyBearer(nsps=nsps, dry_run=False)
        b.name = f"jtty/{name}"
        air.register(name)

        def sink(wave, fs, _name=name, _p=b.params):
            air.transmit(_name, wave,
                         lambda w, s, r: awgn(w, s, p=_p, rng=r))
        b.sink = sink

        def source(timeout, _name=name):
            return air.receive(_name)
        b.source_fn = source
        return b

    return build("A"), build("B")


def js8_pair(speed: str, loss: float):
    from ipjs8.api import Js8CallClient
    from ipjs8.bearer import Js8ApiBearer
    from ipjs8.fakejs8call import FakeJs8Call

    fa = FakeJs8Call("WB1FTL", speed=speed, frame_loss=loss, seed=1)
    fb = FakeJs8Call("K1ABC", speed=speed, frame_loss=loss, seed=2)
    fa.peer_with(fb)
    ca, cb = Js8CallClient(port=fa.port), Js8CallClient(port=fb.port)
    ca.connect()
    cb.connect()
    a = Js8ApiBearer(ca, "K1ABC", speed=speed)
    b = Js8ApiBearer(cb, "WB1FTL", speed=speed)
    a.name, b.name = "js8-api/A", "js8-api/B"
    return (a, b), (fa, fb, ca, cb)


# --------------------------------------------------------------------------

def run(bearer: str, payload: bytes, snr_db, wpm: float, profile: int,
        nsps: int, speed: str, loss: float, verbose: bool) -> bool:
    cleanup = ()
    air = Air(snr_db)
    if bearer == "morse":
        ba, bb = morse_pair(air, wpm, profile)
    elif bearer == "jtty":
        ba, bb = jtty_pair(air, nsps)
    elif bearer == "js8":
        (ba, bb), cleanup = js8_pair(speed, loss)
    else:
        raise SystemExit(f"unknown bearer {bearer}")

    got = []
    pol = Policy([(PROTO_UDP, PORT)])
    # The NDAS MTU is the largest *datagram* a station will reassemble
    # (Section 4.9).  It is independent of the bearer's maximum PDU, which
    # bounds one transmission; fragmentation bridges the two.
    MTU = 128
    A = Engine("WB1FTL", ba, make_context(True), mtu=MTU, policy=pol)
    B = Engine("K1ABC", bb, make_context(True), mtu=MTU, policy=pol,
               deliver=got.append)
    A.add_link(1, "K1ABC", mtu=MTU)
    B.add_link(1, "WB1FTL", mtu=MTU)

    pkt = udp4(payload)
    rid, residue = A.compressor.compress(pkt)
    print(f"  bearer      {ba.name}  ({ba.rate_bps:.2f} bit/s, "
          f"max PDU {ba.max_pdu} o, FCS {ba.fcs.value})")
    print(f"  datagram    {len(pkt)} octets ({len(payload)} of payload)")
    print(f"  compressed  rule {rid} -> {len(residue)} octets "
          f"({len(pkt) - len(residue)} saved)")
    print(f"  airtime     {ba.airtime(len(residue) + 3):.1f} s predicted")
    if snr_db is not None:
        print(f"  channel     AWGN at {snr_db:+.0f} dB in 2500 Hz")

    t0 = time.time()
    ok_tx = A.send_datagram(pkt, 1)
    # Bearers deliver asynchronously (the JS8 simulator over a socket, the
    # audio bearers through the shared channel), so poll until the datagram
    # arrives or a deadline passes.
    deadline = time.time() + 10.0
    while not got and time.time() < deadline:
        B.poll(timeout=0.2)
    wall = time.time() - t0

    if not ok_tx:
        print("  RESULT      FAILED: the datagram was not transmitted")
        _close(cleanup, ba, bb)
        return False
    if not got:
        print("  RESULT      FAILED: nothing was delivered at the far end")
        if verbose:
            print("              ", B.stats)
        _close(cleanup, ba, bb)
        return False
    if got[0] != pkt:
        print(f"  RESULT      FAILED: {len(got[0])} octets delivered, "
              f"content differs")
        _close(cleanup, ba, bb)
        return False

    print(f"  RESULT      OK -- {len(pkt)} octets recovered byte for byte "
          f"in {wall * 1000:.0f} ms of wall clock")
    if verbose:
        print("              ", A.report())
        print("              ", B.report())
    _close(cleanup, ba, bb)
    return True


def _close(cleanup, *bearers) -> None:
    for b in bearers:
        try:
            b.close()
        except Exception:
            pass
    for c in cleanup:
        try:
            c.close()
        except Exception:
            pass


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bearer", default="all",
                    choices=["all", "morse", "jtty", "js8"])
    ap.add_argument("--snr", type=float, default=None,
                    help="SNR in dB in a 2500 Hz reference bandwidth")
    ap.add_argument("--wpm", type=float, default=20.0)
    ap.add_argument("--profile", type=int, default=1,
                    help="MSE profile: 0 M-HEX, 1 M-OPT16, 2 M-OPT32")
    ap.add_argument("--nsps", type=int, default=384,
                    help="JTTY samples per symbol: 480/384/320/240")
    ap.add_argument("--speed", default="normal",
                    help="JS8 speed: slow/normal/fast/js8-40/js8-60")
    ap.add_argument("--loss", type=float, default=0.0,
                    help="JS8 simulated per-frame loss probability")
    ap.add_argument("--payload", default="EMERGENCY QRU QTH FN42 ALL WELL 73")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO if args.verbose else logging.ERROR,
                        format="    %(levelname)-7s %(message)s")

    bearers = ["morse", "jtty", "js8"] if args.bearer == "all" else [args.bearer]
    results = {}
    for b in bearers:
        print(f"\n== {b} " + "=" * (62 - len(b)))
        try:
            results[b] = run(b, args.payload.encode(), args.snr, args.wpm,
                             args.profile, args.nsps, args.speed, args.loss,
                             args.verbose)
        except Exception as exc:
            print(f"  RESULT      ERROR: {type(exc).__name__}: {exc}")
            results[b] = False

    print("\n" + "=" * 70)
    for b, ok in results.items():
        print(f"  {b:<10s} {'PASS' if ok else 'FAIL'}")
    raise SystemExit(0 if all(results.values()) else 1)


if __name__ == "__main__":
    main()
