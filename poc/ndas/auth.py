"""The optional authentication extension.

draft-pesce-ndas-morse-00 Section 10.3.

A four-octet authenticator, the leftmost 32 bits of HMAC-SHA-256 over the PDU
header, the payload, and a 64-bit transmission counter that is NOT
transmitted.  Each station keeps a send counter and a highest-seen receive
counter per link; a receiver tries counter values from its highest-seen value
up to that value plus a window.

This provides origin authentication and replay protection and no
confidentiality, which is the only combination the amateur service permits
(Section 8.5).  The honest limits are in the specification and repeated here:
32 bits gives a forgery probability of 2^-32 per attempt, adequate on a link
carrying under a thousand PDUs a day and not on a fast one; and counter state
MUST be persisted or the link desynchronizes across a power failure.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

TAG_OCTETS = 4
DEFAULT_WINDOW = 16


class AuthError(ValueError):
    pass


def tag(key: bytes, body: bytes, counter: int) -> bytes:
    """The 4-octet authenticator for *body* at *counter*."""
    if counter < 0 or counter >= 1 << 64:
        raise AuthError("counter out of range")
    mac = hmac.new(key, body + counter.to_bytes(8, "big"), hashlib.sha256)
    return mac.digest()[:TAG_OCTETS]


@dataclass
class LinkCounters:
    send: int = 0
    highest_seen: int = -1


class Authenticator:
    """Per-link counters and a pre-shared key.

    *state_path*, if given, persists the counters, which Section 9.3 requires:
    a station that loses counter state desynchronizes and must re-establish
    the link.
    """

    def __init__(self, key: bytes, window: int = DEFAULT_WINDOW,
                 state_path: Optional[str] = None) -> None:
        if len(key) < 16:
            raise AuthError("pre-shared key must be at least 16 octets")
        if window < 1:
            raise AuthError("window must be positive")
        self.key = key
        self.window = window
        self.state_path = state_path
        self.links: Dict[int, LinkCounters] = {}
        self.stats = {"signed": 0, "verified": 0, "rejected": 0, "replays": 0}
        if state_path:
            self.load()

    def _link(self, lid: int) -> LinkCounters:
        return self.links.setdefault(lid, LinkCounters())

    # --------------------------------------------------------------- sign

    def sign(self, lid: int, body: bytes) -> bytes:
        """Return *body* with the authenticator appended.

        *body* is the header and payload, before the frame check sequence:
        Section 9.3 places the authenticator between the payload and the FCS,
        so the FCS covers it.
        """
        c = self._link(lid)
        out = body + tag(self.key, body, c.send)
        c.send += 1
        self.stats["signed"] += 1
        self.save()
        return out

    # ------------------------------------------------------------- verify

    def verify(self, lid: int, signed: bytes) -> bytes:
        """Strip and check the authenticator, returning the body.

        Raises AuthError if no counter in the window verifies.
        """
        if len(signed) <= TAG_OCTETS:
            raise AuthError("too short to carry an authenticator")
        body, got = signed[:-TAG_OCTETS], signed[-TAG_OCTETS:]
        c = self._link(lid)
        lo = c.highest_seen + 1
        for counter in range(lo, lo + self.window):
            if hmac.compare_digest(tag(self.key, body, counter), got):
                c.highest_seen = counter
                self.stats["verified"] += 1
                self.save()
                return body
        # Distinguish a replay from a forgery for the operator's benefit; both
        # are rejected.
        for counter in range(max(0, lo - self.window), lo):
            if hmac.compare_digest(tag(self.key, body, counter), got):
                self.stats["replays"] += 1
                raise AuthError(f"replay of counter {counter}")
        self.stats["rejected"] += 1
        raise AuthError(f"authenticator does not verify in the window "
                        f"[{lo}, {lo + self.window})")

    # ----------------------------------------------------------- persistence

    def save(self) -> None:
        if not self.state_path:
            return
        data = {str(k): {"send": v.send, "highest_seen": v.highest_seen}
                for k, v in self.links.items()}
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
        for k, v in data.items():
            self.links[int(k)] = LinkCounters(int(v["send"]),
                                              int(v["highest_seen"]))
