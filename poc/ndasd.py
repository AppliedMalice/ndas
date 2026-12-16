#!/usr/bin/env python3
"""ndasd -- run an NDAS station.

Reference implementation of draft-pesce-ndas-morse-00 and its two companion
documents.  See poc/README.md and poc/docs/OPERATING.md.

    # protocol only, no radio: prints what it would transmit
    ./ndasd.py --bearer morse --call WB1FTL --peer W1AW --dry-run

    # Morse keyed through a DigiRig on a Raspberry Pi, with a TUN interface
    sudo ./ndasd.py --bearer morse --call WB1FTL --peer W1AW \\
        --ptt serial --ptt-device /dev/ttyUSB0 --tun ndas0 \\
        --local 192.0.2.1 --remote 192.0.2.2 --audio-out default

    # JTTY through a sound card
    sudo ./ndasd.py --bearer jtty --call WB1FTL --peer W1AW --tun ndas0 \\
        --local 192.0.2.1 --remote 192.0.2.2 --audio-out default --audio-in default

    # JS8 through a running JS8Call
    sudo ./ndasd.py --bearer js8 --call WB1FTL --peer W1AW --tun ndas0 \\
        --local 192.0.2.1 --remote 192.0.2.2 --js8-port 2442

Transmission is refused unless --i-am-licensed is given together with a real
call sign, because every emission is the operator's legal responsibility.

The station is assumed to be under local or remote control: a control
operator at a terminal.  Without one -- stdin not a terminal, as under
systemd -- it refuses to transmit unless --unattended is given, and
--unattended with the Morse bearer warns that automatic control of a CW
emission is not available to United States stations ("Automatic Control").
"""

from __future__ import annotations

import argparse
import logging
import os
import select
import signal
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ndas import inet
from ndas.access import ChannelAccess, DutyCycle
from ndas.auth import Authenticator
from ndas.compress import Context
from ndas.engine import Engine, MtuError, Policy
from ndas.inet import PROTO_ICMP, PROTO_TCP, PROTO_UDP

log = logging.getLogger("ndasd")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ndasd", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)

    g = p.add_argument_group("station")
    g.add_argument("--call", required=True, help="your amateur call sign")
    g.add_argument("--peer", required=True, help="the peer's call sign")
    g.add_argument("--grid", default="", help="Maidenhead locator, 4 chars "
                   "recommended (see \"Privacy\")")
    g.add_argument("--i-am-licensed", action="store_true",
                   help="assert that you hold a licence for the band and "
                        "emission in use; required before transmitting")
    g.add_argument("--dry-run", action="store_true",
                   help="never key a transmitter; log what would be sent")
    g.add_argument("--unattended", action="store_true",
                   help="operate without a control operator at a terminal "
                        "(automatic control).  Off by default; NOT available "
                        "to US stations using the Morse bearer")

    g = p.add_argument_group("bearer")
    g.add_argument("--bearer", default="morse",
                   choices=["morse", "jtty", "js8"])
    g.add_argument("--wpm", type=float, default=20.0, help="Morse speed")
    g.add_argument("--profile", type=int, default=1,
                   help="Morse MSE profile: 0 M-HEX, 1 M-OPT16, 2 M-OPT32")
    g.add_argument("--nsps", type=int, default=384,
                   help="JTTY samples/symbol: 384 is the mode; "
                        "480/320/240 are latent and non-interoperable")
    g.add_argument("--wsjtx-version", default=None,
                   help="WSJT-X release whose JTTY format this link uses; "
                        "must match the peer.  Default: the verified one")
    g.add_argument("--wsjtx-version-confirmed", action="store_true",
                   help="accept a --wsjtx-version other than the one this "
                        "implementation was verified against")
    g.add_argument("--js8-speed", default="normal",
                   help="slow, normal, fast, js8-40, js8-60.  For J-API this "
                        "is only an assumption: the speed JS8Call reports "
                        "overrides it")
    g.add_argument("--js8-profile", default="J-API",
                   choices=["J-API", "J-API-FCS", "J-NATIVE"],
                   help="JS8 mapping profile; J-API-FCS keeps the NDAS FCS")
    g.add_argument("--js8-mask", type=lambda v: int(v, 0), default=0x5A5,
                   help="JS8-NDAS-MASK for J-NATIVE: 0x5A5, the value the "
                        "draft assigns; other values are for experiments "
                        "only, and 42 is refused")
    g.add_argument("--js8-host", default="127.0.0.1")
    g.add_argument("--js8-port", type=int, default=2442,
                   help="2442 in JS8Call, 2242 in JS8Call-improved")

    g = p.add_argument_group("radio interface")
    g.add_argument("--ptt", default="null",
                   choices=["null", "serial", "cm108", "gpio", "rigctld"])
    g.add_argument("--ptt-device", default=None)
    g.add_argument("--ptt-line", default="rts", choices=["rts", "dtr"])
    g.add_argument("--ptt-gpio", type=int, default=None)
    g.add_argument("--audio-out", default=None,
                   help="sound device name, or a path prefix to write WAVs")
    g.add_argument("--audio-in", default=None, help="sound device name")
    g.add_argument("--rigctld", default=None, metavar="HOST:PORT",
                   help="set frequency and mode through Hamlib rigctld")
    g.add_argument("--freq", type=float, default=None,
                   help="dial frequency in Hz, via rigctld")
    g.add_argument("--mode", default=None, help="CW, PKTUSB, ...")
    g.add_argument("--hackrf-tx", type=float, default=None, metavar="HZ",
                   help="transmit through a HackRF at this frequency")
    g.add_argument("--hackrf-gain", type=int, default=20)

    g = p.add_argument_group("network")
    g.add_argument("--tun", default=None, help="TUN interface name")
    g.add_argument("--local", default=None, help="local IPv4 address")
    g.add_argument("--remote", default=None, help="peer IPv4 address")
    g.add_argument("--mtu", type=int, default=128,
                   help="interface MTU, 68 or more; default 128")
    g.add_argument("--mtu-override", action="store_true",
                   help="permit an MTU above 576, which the drafts advise "
                        "against")
    g.add_argument("--port", type=int, default=5000,
                   help="UDP port elided by compression rule 1")
    g.add_argument("--allow", action="append", default=[],
                   metavar="PROTO[:PORT]",
                   help="permit this traffic (a gateway MUST use an "
                        "allow-list); repeatable")
    g.add_argument("--allow-everything", action="store_true",
                   help="disable the traffic policy; the drafts say do not")

    g = p.add_argument_group("security and limits")
    g.add_argument("--psk", default=None,
                   help="hex pre-shared key for the authentication extension")
    g.add_argument("--auth-state", default=None,
                   help="file in which to persist authenticator counters")
    g.add_argument("--duty", type=float, default=50.0,
                   help="maximum transmit duty cycle, percent of 600 s")
    g.add_argument("--lbt", type=float, default=5.0,
                   help="listen-before-transmit seconds")
    g.add_argument("--arq", action="store_true", help="enable the ARQ profile")

    p.add_argument("-v", "--verbose", action="count", default=0)
    return p


def parse_allow(items, default_port: int) -> Policy:
    names = {"udp": PROTO_UDP, "tcp": PROTO_TCP, "icmp": PROTO_ICMP}
    rules = []
    for spec in items:
        proto, _, port = spec.partition(":")
        key = proto.lower()
        num = names.get(key, int(proto) if proto.isdigit() else None)
        if num is None:
            raise SystemExit(f"cannot parse --allow {spec!r}")
        rules.append((num, int(port) if port else None))
    if not rules:
        rules = [(PROTO_UDP, default_port), (PROTO_ICMP, None)]
    return Policy(rules)


US_MORSE_UNATTENDED = (
    "WARNING: --unattended with the Morse bearer.  Automatic control is NOT\n"
    "available to United States stations for this mapping: its emission is\n"
    "CW (A1A), not the RTTY or data emission 47 CFR 97.221 designates, so a\n"
    "US station must be operated under local or remote control.  Confirm\n"
    "your own administration's rules before operating this way.")

NO_CONTROL_OPERATOR = (
    "Refusing to transmit.\n\n"
    "There is no terminal on stdin, so no control operator appears to be\n"
    "present, and unattended operation is off by default.  Run from a\n"
    "terminal (locally or over a remote-control session), use --dry-run, or\n"
    "pass --unattended if automatic control is lawful for your station.")


def control_check(args, stdin_is_tty: bool):
    """-> (refusal or None, list of warnings).

    "Automatic Control": an implementation of the Morse mapping MUST NOT
    enable unattended operation by default, and if it offers it MUST warn
    that it is not available to United States stations.
    """
    warnings = []
    if args.dry_run:
        return None, warnings
    if args.unattended:
        if args.bearer == "morse":
            warnings.append(US_MORSE_UNATTENDED)
        return None, warnings
    if not stdin_is_tty:
        return NO_CONTROL_OPERATOR, warnings
    return None, warnings


def make_bearer(args, ptt):
    if args.bearer == "morse":
        from ipmorse.bearer import MorseBearer
        b = MorseBearer(wpm=args.wpm, profile=args.profile, ptt=ptt,
                        dry_run=args.dry_run)
    elif args.bearer == "jtty":
        from ipjtty.bearer import JttyBearer
        kw = {}
        if args.wsjtx_version is not None:
            kw["wsjtx_version"] = args.wsjtx_version
        b = JttyBearer(nsps=args.nsps, ptt=ptt, dry_run=args.dry_run,
                       wsjtx_version_confirmed=args.wsjtx_version_confirmed,
                       authenticated=bool(args.psk),
                       **kw)
    elif args.js8_profile == "J-NATIVE":
        from ipjs8.bearer import Js8NativeBearer
        # check_mask refuses 42 and values that are not 12 bits.  No
        # LDPC(174,87) modem exists here, so main() refuses to transmit
        # with this profile.
        return Js8NativeBearer(args.call, args.peer, args.js8_mask,
                               speed=args.js8_speed)
    else:
        from ipjs8.api import Js8CallClient
        from ipjs8.bearer import Js8ApiBearer, Js8ApiFcsBearer
        client = Js8CallClient(args.js8_host, args.js8_port)
        client.connect()
        got = client.get_callsign()
        if got and got != args.call.upper():
            log.warning("JS8Call is configured as %s but --call says %s; "
                        "JS8Call's setting is what goes on the air",
                        got, args.call.upper())
        cls = Js8ApiFcsBearer if args.js8_profile == "J-API-FCS" \
            else Js8ApiBearer
        return cls(client, args.peer, speed=args.js8_speed)

    # Wire up audio for the two bearers that generate waveforms.
    from ndas import audio
    if args.hackrf_tx is not None:
        b.sink = audio.hackrf_sink(args.hackrf_tx, tx_gain=args.hackrf_gain)
    elif args.audio_out:
        if os.sep in args.audio_out or args.audio_out.endswith(".wav"):
            b.sink = audio.wav_sink(args.audio_out.rstrip(".wav"))
        else:
            dev = None if args.audio_out == "default" else args.audio_out
            b.sink = audio.sounddevice_sink(dev)
    if args.audio_in:
        dev = None if args.audio_in == "default" else args.audio_in
        fs = b.fs if args.bearer == "morse" else b.params.fs
        window = 30.0 if args.bearer == "morse" else \
            16 * b.params.frame_seconds
        src = audio.sounddevice_source(fs, window, dev)
        if args.bearer == "morse":
            b.source = src
        else:
            b.source_fn = src
    return b


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=[logging.WARNING, logging.INFO, logging.DEBUG][min(args.verbose, 2)],
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    # "Authorization": refuse to transmit without an explicit licence
    # assertion.
    if not args.dry_run and not args.i_am_licensed:
        print("Refusing to transmit.\n\n"
              "Every emission is the operator's legal responsibility. Pass\n"
              "--i-am-licensed to assert that you hold a licence with\n"
              "privileges for the band and emission you have configured, or\n"
              "--dry-run to exercise the protocol without keying anything.",
              file=sys.stderr)
        return 2

    refusal, warnings = control_check(args, sys.stdin.isatty())
    for w in warnings:
        print(w, file=sys.stderr)
    if refusal:
        print(refusal, file=sys.stderr)
        return 2

    from ndas.ptt import open_ptt
    kw = {}
    if args.ptt == "serial":
        kw = {"device": args.ptt_device or "/dev/ttyUSB0", "line": args.ptt_line}
    elif args.ptt == "cm108":
        kw = {"device": args.ptt_device or "/dev/hidraw0",
              "gpio": args.ptt_gpio or 3}
    elif args.ptt == "gpio":
        kw = {"pin": args.ptt_gpio if args.ptt_gpio is not None else 17}
    elif args.ptt == "rigctld":
        host, _, port = (args.rigctld or "127.0.0.1:4532").partition(":")
        kw = {"host": host, "port": int(port or 4532)}
    ptt = open_ptt(args.ptt, **kw)

    if args.rigctld and (args.freq or args.mode):
        from ndas.rig import Rigctld
        host, _, port = args.rigctld.partition(":")
        rig = Rigctld(host, int(port or 4532))
        if args.freq:
            rig.set_freq(args.freq)
        if args.mode:
            rig.set_mode(args.mode)

    try:
        bearer = make_bearer(args, ptt)
    except ValueError as exc:        # includes ipjs8's FrameError on the mask
        print(f"Refusing the bearer configuration: {exc}", file=sys.stderr)
        ptt.close()
        return 2
    # The engine enforces the "MTU" bounds for every bearer; a bearer with its
    # own check (JTTY) is asked too, for its more specific message.
    if callable(getattr(bearer, "check_mtu", None)):
        try:
            bearer.check_mtu(args.mtu)
        except ValueError as exc:
            print(f"Refusing the configured MTU: {exc}", file=sys.stderr)
            bearer.close()
            ptt.close()
            return 2
    if bearer.name == "js8-native" and not args.dry_run:
        print("Refusing to transmit: J-NATIVE needs a JS8 LDPC(174,87) modem, "
              "which this implementation does not have.  Use --dry-run, or "
              "--js8-profile J-API.", file=sys.stderr)
        ptt.close()
        return 2

    # The transmit context; the engine mirrors it for received packets.
    ctx = Context(udp_sport=args.port, udp_dport=args.port, v4_ttl=64)
    if args.local and args.remote:
        ctx.v4_src, ctx.v4_dst = inet.addr(args.local), inet.addr(args.remote)

    auth = None
    if args.psk:
        auth = Authenticator(bytes.fromhex(args.psk),
                             state_path=args.auth_state)

    policy = (Policy(enabled=False) if args.allow_everything
              else parse_allow(args.allow, args.port))

    tun = None
    sink = {"deliver": lambda pkt: log.info("delivered %d octets", len(pkt))}
    access = ChannelAccess(bearer.is_busy, t_lbt=args.lbt,
                           duty=DutyCycle(percent=args.duty))
    try:
        engine = Engine(args.call, bearer, ctx, mtu=args.mtu, auth=auth,
                        policy=policy, access=access, arq=args.arq,
                        deliver=lambda pkt: sink["deliver"](pkt),
                        allow_large_mtu=args.mtu_override)
    except MtuError as exc:
        print(f"Refusing the configured MTU: {exc}", file=sys.stderr)
        bearer.close()
        ptt.close()
        return 2

    if args.tun:
        from ndas.tun import Tun
        tun = Tun(args.tun, args.mtu)
        tun.configure(args.local, args.remote)
        sink["deliver"] = tun.write
        log.info("interface %s up, MTU %d", tun.name, args.mtu)
    engine.add_link(1, args.peer, mtu=args.mtu, arq=args.arq)

    print(f"ndasd: {engine.callsign} -> {args.peer} over {bearer.name}")
    print(f"  rate      {bearer.rate_bps:.2f} bit/s, max PDU "
          f"{bearer.max_pdu} octets, FCS {bearer.fcs.value}")
    print(f"  policy    {policy.describe()}")
    print(f"  duty      {args.duty:.0f}% of 600 s, LBT {args.lbt:.0f} s")
    print(f"  auth      {'on' if auth else 'off'}")
    print(f"  control   {'UNATTENDED (automatic control)' if args.unattended else 'attended (local or remote control)'}")
    if args.dry_run:
        print("  DRY RUN   nothing will be transmitted")

    stop = {"now": False}

    def handler(signum, frame):
        stop["now"] = True
        ptt.inhibit()
        print("\nstopping: transmit inhibited")
    signal.signal(signal.SIGINT, handler)
    signal.signal(signal.SIGTERM, handler)

    last_report = time.monotonic()
    try:
        while not stop["now"]:
            if tun is not None:
                r, _, _ = select.select([tun.fileno()], [], [], 0.5)
                if r:
                    pkt = tun.read()
                    if pkt:
                        engine.send_datagram(pkt, 1)
            else:
                time.sleep(0.5)
            engine.poll()
            engine.tick()
            if time.monotonic() - last_report > 60:
                log.info("%s", engine.report())
                last_report = time.monotonic()
    finally:
        # "Station Identification" requires identification at the end of a
        # communication.
        if not args.dry_run:
            ptt.release()
            try:
                engine.end_communication()
            except Exception as exc:
                log.error("final identification failed: %s", exc)
        ptt.close()
        bearer.close()
        if tun is not None:
            tun.close()
        print(engine.report())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
