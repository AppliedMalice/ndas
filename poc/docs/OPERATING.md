# Operating notes

## Before anything else

You need an amateur licence with privileges for the band and emission. The
daemon will not transmit without `--i-am-licensed`, and it refuses to start
with an example call sign.

Three obligations are implemented as hard gates, not advice, because the
drafts make them requirements:

- **Identification.** Every 540 s in which the station transmitted, and at the
  end of a communication. Identification bypasses the duty-cycle cap; nothing
  else does. On Morse it is the call sign keyed as plain Morse, outside the
  NDAS framing, at no more than 20 WPM: an ID PDU is not identification a
  listener can read. (An ID PDU, if one is ever sent, goes out in M-HEX.)
- **Control operator.** The daemon assumes local or remote control and
  refuses to transmit with no terminal on stdin unless `--unattended` is
  given. See "Unattended operation" below before using it.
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
--allow udp:5000 --allow icmp            # just these (also the default)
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
    --tun ndas0 --local 192.0.2.1 --remote 192.0.2.2 --mtu 128 \
    --allow udp:5000 --wpm 20 --profile 1

# JTTY, which is what you want most of the time
sudo ./ndasd.py --bearer jtty --call WB1FTL --peer W1AW \
    --i-am-licensed --ptt serial --ptt-device /dev/ttyUSB0 \
    --audio-out default --audio-in default \
    --tun ndas0 --local 192.0.2.1 --remote 192.0.2.2 --mtu 128 \
    --allow udp:5000

# JS8 through a running JS8Call
sudo ./ndasd.py --bearer js8 --call WB1FTL --peer W1AW \
    --i-am-licensed --js8-port 2442 --js8-speed normal \
    --tun ndas0 --local 192.0.2.1 --remote 192.0.2.2 --allow udp:5000
```

Enable JS8Call's TCP API under File → Settings → Reporting. The client
refuses to connect to a non-loopback address: the API is unauthenticated, so
anyone who can reach it can transmit over your call sign. Tunnel it over SSH
if JS8Call is on another host.

## MTU and what to expect

| bearer | recommended MTU | a 56-octet datagram takes |
|---|---|---|
| Morse, M-OPT16, 20 WPM | 128 | about 65 s |
| JTTY, 31.25 baud | 128 | about 30 s |
| JS8 Normal | 128 | about 4 min |

Set the MTU low. The default is 128, the minimum is 68, and the daemon
refuses anything above 576 without `--mtu-override`, because one 576-octet
datagram monopolizes a Morse link for nearly 11 minutes — longer than the
identification interval — during which nothing else, not an acknowledgement,
not an identification, can be sent. The links carry IPv4 only.

On Morse specifically, halve the MTU and you roughly square the per-PDU
success rate at a given signal-to-noise ratio, because there is no forward
error correction and every symbol must be right. `tools/morse_snr.py`
measures this.

## Links, ARQ and authentication

The daemon configures its one link statically (LID 1), as the drafts
recommend for a pre-arranged link: a HELLO exchange costs about 30 s of
airtime at 20 WPM. Where HELLO is used, the initiator offers a bitmap of the
LIDs it can use and the responder picks one, so a LID never collides with a
third station's link.

`--arq` enables the ARQ profile: selective retransmission of lost fragments
driven by the peer's ACKs, with T_ack of at least 30 s, randomized exponential
backoff, and abandonment after three retransmission rounds. Both ends must
enable it. On JS8 and JTTY leave it off. On Morse, turn it on at both ends
when more than about one PDU in ten fails its frame check (the drafts make
that a SHOULD); below that it costs more turnarounds than it saves. A lost
ACK means the far end delivers that datagram twice, which IP permits.
`tools/loopback.py --arq --drop 0.3 --max-pdu 24` shows it working against
a channel that loses whole transmissions.

`--psk` enables the authenticator. Keys and counters are kept per peer call
sign; persist them with `--auth-state`, or after a power failure your
station's PDUs are rejected as replays until both ends reset their counters.
With authentication on, MAP is only accepted on an established link.

Compression rule 3 (TCP) is stateless: it sends sequence, acknowledgement,
flags and window in full (11 octets instead of 40) and refuses any segment
with TCP options, which in practice means SYN and SYN-ACK go uncompressed.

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

## Unattended operation

Off by default. Without `--unattended` the daemon refuses to transmit unless
stdin is a terminal, i.e. unless a control operator is plausibly present,
locally or over a remote-control session.

**Not with Morse, in the United States.** 47 CFR 97.221 permits automatic
control only of RTTY and data emissions; the Morse mapping's emission is CW
(A1A), so a US station using it must be under local or remote control. The
daemon prints a warning if `--unattended` is combined with `--bearer morse`.
Other administrations differ; check yours.

For JS8 and JTTY, automatic control outside the 97.221(b) sub-bands is
limited to responding to a station under local or remote control. The drafts
also require a means for the control operator to stop the station remotely,
and require the station to stop if it loses that ability.
`setup/ndasd@.service` runs the daemon under systemd so that `systemctl stop`
is that means; over a network link that may fail, that is not sufficient on
its own, and this implementation does not yet cease transmitting on loss of
the control link.
