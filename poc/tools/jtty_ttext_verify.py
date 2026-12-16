#!/usr/bin/env python3
"""Run T-TEXT's mandatory pre-flight verification against a WSJT-X packer.

draft-pesce-ndas-jtty-00, "Mandatory Pre-Flight Verification".

PACKER is a command, built by the operator against the WSJT-X release in use,
that reads one text per line on standard input, packs it with that release's
JTTY packer (pack_jtty, Unknown exchange profile), unpacks the frames with its
unpacker (unpack_jtty), and writes one line per text:

    <frames>|<atom type of each frame, one digit each>|<unpacked text>|

Lines beginning with a space are ignored, so the command may also print the
frames.  A 15-line Fortran program linked against WSJT-X's lib/jtty modules
does this; it is not distributed here because it links GPL code.

Exit status 0 if every group and message round-trips, 1 otherwise.
"""
import argparse
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ipjtty import ttext

#: The CONTROL phrases of WSJT-X 3.2.0-rc1 (lib/jtty/jtty_source_encoding.txt)
#: and the short operating tokens of its message list.  Replace them with the
#: lists of the release in use.
TOKENS = [
    "AGN?", "CALL?", "AGN CALL", "NR?", "AGN NR", "EXCH?", "STATE?",
    "SECTION?", "ZONE?", "GRID?", "RPRT?", "QSL TU", "TU", "QRZ?", "QSO B4",
    "WAIT", "NIL?", "OK?", "CQ", "DE", "QRZ", "TU NOW", "RR73", "RRR", "73",
    "599", "DX", "TEST", "NIL", "QSL", "BRUCE", "MA", "EMA", "NWT", "HELLO",
]


def command_packer(cmd):
    def pack(texts):
        out = subprocess.run(cmd, input="".join(t + "\n" for t in texts),
                             capture_output=True, text=True, check=True)
        res = []
        for line in out.stdout.splitlines():
            if line.startswith(" "):
                continue
            frames, i2s, text, _ = line.split("|", 3)
            res.append((int(frames), i2s, text))
        return res
    return pack


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("packer", nargs="+", help="packer command and arguments")
    ap.add_argument("--random", type=int, default=10000,
                    help="uniformly random groups (default 10000)")
    ap.add_argument("--messages", type=int, default=5000,
                    help="random whole messages of 1 to 16 groups")
    a = ap.parse_args()
    groups = ttext.verification_groups(TOKENS, a.random)
    failed = ttext.verify(command_packer(a.packer), groups, a.messages)
    print(f"{len(groups)} groups and {a.messages} messages submitted; "
          f"{len(failed)} failed")
    for f in failed[:20]:
        print("  forbidden:", f)
    if failed:
        print("T-TEXT MUST NOT be used with this release.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
