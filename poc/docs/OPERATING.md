# Operating notes

## Before anything else

You need an amateur licence with privileges for the band and emission. The
daemon will not transmit without `--i-am-licensed`, and it refuses to start
with an example call sign.

Three obligations are implemented as hard gates, not advice, because the
drafts make them requirements:

- **Identification.** Every 540 s in which the station transmitted, and at the
  end of a communication. Identification bypasses the duty-cycle cap; nothing
  else does.
- **Duty cycle.** 50% of any 600 s window by default. The engine refuses to
  transmit rather than exceeding it.
- **Traffic policy.** An allow-list. Nothing is forwarded onto the link unless
  it matches. See below — this is the one that will surprise you.

## Choosing a bearer

| if | use |
|---|---|
| both ends run this software and the path is workable | **JTTY** — fastest, no clock needed |
| the path is marginal and you have accurate UTC | **JS8** — decodes 12 dB weaker |
| you have no clock, no certainty, or a person may take over | **Morse** |

JS8 needs UTC to about a second. If your deployment scenario is one where no
time infrastructure survives, JS8 is the wrong choice and the drafts say so.
Provision more than one bearer.

## The traffic policy will surprise you

Put an NDAS interface in a general routing table and within minutes it will
carry operating-system telemetry, update checks and certificate revocation
traffic — all third-party communications in which a commercial party has a
pecuniary interest, all prohibited. You will be in violation without having
done anything deliberately.

So the default is a host route to the peer and no forwarding, and the policy
is an allow-list:

```sh
--allow udp:5000 --allow icmpv6          # just these
--allow-everything                        # the drafts say do not
```

A gateway must also log what it forwards in enough detail to answer a
regulatory enquiry about any transmission it made.

## Running

```sh
# Morse over a DigiRig-keyed radio, with a TUN interface
sudo ./ndasd.py --bearer morse --call WB1FTL --peer W1AW \
    --i-am-licensed \
    --ptt serial --ptt-device /dev/ttyUSB0 \
    --audio-out default --audio-in default \
    --tun ndas0 --local 44.0.0.1 --remote 44.0.0.2 --mtu 128 \
    --allow udp:5000 --wpm 20 --profile 1

# JTTY, which is what you want most of the time
sudo ./ndasd.py --bearer jtty --call WB1FTL --peer W1AW \
    --i-am-licensed --ptt serial --ptt-device /dev/ttyUSB0 \
    --audio-out default --audio-in default \
    --tun ndas0 --local 44.0.0.1 --remote 44.0.0.2 --mtu 56 \
    --allow udp:5000

# JS8 through a running JS8Call
sudo ./ndasd.py --bearer js8 --call WB1FTL --peer W1AW \
    --i-am-licensed --js8-port 2442 --js8-speed normal \
    --tun ndas0 --local 44.0.0.1 --remote 44.0.0.2 --allow udp:5000
```

Enable JS8Call's TCP API under File → Settings → Reporting. The client
refuses to connect to a non-loopback address: the API is unauthenticated, so
anyone who can reach it can transmit over your call sign. Tunnel it over SSH
if JS8Call is on another host.

## MTU and what to expect

| bearer | recommended MTU | a 56-octet datagram takes |
|---|---|---|
| Morse, M-OPT16, 20 WPM | 128 | about 65 s |
| JTTY, 31.25 baud | 56 | about 30 s |
| JS8 Normal | 128 | about 4 min |

Set the MTU low. The drafts refuse a 1280-octet MTU without an explicit
override, because one such datagram monopolizes a Morse link for 24 minutes,
during which nothing else — not an acknowledgement, not an identification —
can be sent.

On Morse specifically, halve the MTU and you roughly square the per-PDU
success rate at a given signal-to-noise ratio, because there is no forward
error correction and every symbol must be right. `tools/morse_snr.py`
measures this.

## What to run over it

Not TCP. The drafts devote a section to why, and the summary is that the
round-trip time is 60–120 s against a one-second minimum retransmission
timeout, so the first segment is retransmitted before the original finishes
sending.

In order of preference:

1. **Bundle Protocol version 7** (RFC 9171) over the link, treating NDAS as a
   single-hop convergence layer. A twelve-hour propagation outage becomes an
   ordinary scheduled contact instead of a failure.
2. **Short UDP datagrams** with a compact binary encoding — CBOR, not JSON.
   A 180-octet JSON object is 90 octets in CBOR, which saves 101 s.
3. **CoAP** with its congestion parameters rescaled.
4. TCP terminated by a proxy at each end, so only the proxy's protocol crosses
   the link.

Turn off, at the host: service discovery, time synchronization over the link,
routing protocols, telemetry. A single NTP exchange costs 108 octets and 122 s
to correct a clock that Morse and JTTY do not need at all.

Run a local resolver with a long minimum TTL. A DNS query and response is
about two and a half minutes on a Morse link. Caching is not an optimization
here, it is a precondition.

## Stopping

Ctrl-C asserts the transmit inhibit, which stops transmission within one
character and cannot be overridden except by releasing it. The daemon then
sends a final identification, as the rules require at the end of a
communication, and exits.

For unattended operation, the drafts require a means for the control operator
to stop the station remotely, and require the station to stop if it loses that
ability. `setup/ndasd@.service` runs it under systemd so that `systemctl stop`
is that means; over a network link that may fail, that is not sufficient on
its own.
