"""The optional authentication extension.

draft-pesce-ndas-morse-00, "Authentication".

A four-octet authenticator, the leftmost 32 bits of HMAC-SHA-256 over

    one-octet length | sending station's call sign | PDU header | payload
        | 64-bit transmission counter, most significant octet first

The counter is NOT transmitted.  Including the sender's call sign binds the
authenticator to its direction, so a PDU recorded from one station and
replayed to it as though from its peer does not verify.

Keys and counters are held per peer call sign, not per LID, so that they
survive the replacement of a link and apply on LID 0 before a link exists.
For each peer a station holds the key it shares with that peer, a send
counter for the PDUs it sends to it, and a highest-seen counter for the PDUs
it receives from it; a receiver tries counter values from its highest-seen
value plus one up to its highest-seen value plus the window W.  A BEACON or
ID on LID 0 is addressed to no peer: it uses the station's default key and a
separate broadcast send counter, and a receiver checks it against a separate
broadcast highest-seen counter for the sender's call sign.

This provides origin authentication and replay protection and no
confidentiality, which is the only combination the amateur service permits
("Encryption").  The honest limits are in the specification ("Strength of
the Authenticator") and repeated here: 32 bits with a window of W gives a
forgery probability of about W * 2^-32 per attempt, adequate on a link
carrying under a thousand PDUs a day and not on a fast one; and counter state
MUST be persisted or the link desynchronizes across a power failure.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from typing import Dict, Optional, Tuple

TAG_OCTETS = 4
DEFAULT_WINDOW = 16


class AuthError(ValueError):
    pass


def mac_input(sender: str, body: bytes, counter: int) -> bytes:
    """The octet string the HMAC is computed over."""
    call = sender.strip().upper().encode("ascii")
    if not 1 <= len(call) <= 255:
        raise AuthError("sender call sign must be 1 to 255 octets")
    if counter < 0 or counter >= 1 << 64:
        raise AuthError("counter out of range")
    return bytes([len(call)]) + call + body + counter.to_bytes(8, "big")


def tag(key: bytes, sender: str, body: bytes, counter: int) -> bytes:
    """The 4-octet authenticator for *body*, sent by *sender*, at *counter*."""
    mac = hmac.new(key, mac_input(sender, body, counter), hashlib.sha256)
    return mac.digest()[:TAG_OCTETS]


#: The pseudo-peer under which broadcast (BEACON, ID on LID 0) send state is
#: kept.  Not a valid call sign, so it cannot collide with one.
BROADCAST = "*"


def _norm(call: str) -> str:
    return call.strip().upper()


class Authenticator:
    """Keys and counters per peer call sign.

    *key* is the default pre-shared key, used for any peer without an entry
    in *peer_keys* and for broadcasts.  *state_path*, if given, persists the
    counters, which the specification requires: a station that loses counter
    state desynchronizes and must re-establish the link.
    """

    def __init__(self, key: bytes, window: int = DEFAULT_WINDOW,
                 state_path: Optional[str] = None,
                 peer_keys: Optional[Dict[str, bytes]] = None) -> None:
        for k in [key] + list((peer_keys or {}).values()):
            if len(k) < 16:
                raise AuthError("pre-shared key must be at least 16 octets")
        if window < 1:
            raise AuthError("window must be positive")
        self.key = key
        self.peer_keys = {_norm(c): k for c, k in (peer_keys or {}).items()}
        self.window = window
        self.state_path = state_path
        #: Send counter per addressee (BROADCAST for broadcasts).
        self.send: Dict[str, int] = {}
        #: Highest-seen counter per (sender, broadcast?).
        self.seen: Dict[Tuple[str, bool], int] = {}
        self.stats = {"signed": 0, "verified": 0, "rejected": 0, "replays": 0}
        if state_path:
            self.load()

    def key_for(self, call: str) -> bytes:
        return self.peer_keys.get(_norm(call), self.key)

    # --------------------------------------------------------------- sign

    def sign(self, body: bytes, sender: str, peer: Optional[str]) -> bytes:
        """Return *body* with the authenticator appended.

        *body* is the header and payload, before the frame check sequence:
        the authenticator sits between the payload and the FCS, so the FCS
        covers it.  *sender* is this station's own call sign.  *peer* is the
        station the PDU is addressed to, or None for a broadcast (a BEACON or
        ID on LID 0), which uses the default key and the broadcast counter.
        """
        who = BROADCAST if peer is None else _norm(peer)
        key = self.key if peer is None else self.key_for(peer)
        n = self.send.get(who, 0)
        out = body + tag(key, sender, body, n)
        self.send[who] = n + 1
        self.stats["signed"] += 1
        self.save()
        return out

    # ------------------------------------------------------------- verify

    def verify(self, signed: bytes, sender: str,
               broadcast: bool = False) -> bytes:
        """Strip and check the authenticator, returning the body.

        *sender* is the call sign the PDU is attributed to: the peer bound to
        its LID, or on LID 0 the call sign in its own payload.  *broadcast*
        selects the separate counter kept for a BEACON or ID on LID 0.
        Raises AuthError if no counter in the window verifies.
        """
        if len(signed) <= TAG_OCTETS:
            raise AuthError("too short to carry an authenticator")
        body, got = signed[:-TAG_OCTETS], signed[-TAG_OCTETS:]
        sender = _norm(sender)
        key = self.key_for(sender)
        slot = (sender, broadcast)
        lo = self.seen.get(slot, -1) + 1
        for counter in range(lo, lo + self.window):
            if hmac.compare_digest(tag(key, sender, body, counter), got):
                self.seen[slot] = counter
                self.stats["verified"] += 1
                self.save()
                return body
        # Distinguish a replay from a forgery for the operator's benefit; both
        # are rejected.
        for counter in range(max(0, lo - self.window), lo):
            if hmac.compare_digest(tag(key, sender, body, counter), got):
                self.stats["replays"] += 1
                raise AuthError(f"replay of counter {counter}")
        self.stats["rejected"] += 1
        raise AuthError(f"authenticator does not verify in the window "
                        f"[{lo}, {lo + self.window})")

    # ----------------------------------------------------------- persistence

    def save(self) -> None:
        if not self.state_path:
            return
        data = {"send": self.send,
                "seen": [[c, b, n] for (c, b), n in self.seen.items()]}
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(data, fh)
        os.replace(tmp, self.state_path)

    def load(self) -> None:
        try:
            with open(self.state_path) as fh:
                data = json.load(fh)
        except (FileNotFoundError, json.JSONDecodeError):
            return
        if not isinstance(data, dict) or "send" not in data:
            return                       # an older per-LID file: start afresh
        self.send = {str(k): int(v) for k, v in data["send"].items()}
        self.seen = {(str(c), bool(b)): int(n) for c, b, n in data["seen"]}
