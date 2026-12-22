# kiwi-killswitch — architecture

Why the thing is shaped like this, and which parts are load-bearing. Read this
before changing the firewall, DNS or routing paths: several rules below look
redundant and are not, and each one has a leak or a lockout behind it.

## The problem

A VPN client on the host leaks by default. The tunnel and the traffic it protects
share one network namespace, so when the tunnel dies the kernel simply reroutes
onto the physical NIC and everything continues with the real source address.
Nothing announces this. Applications do not notice, NetworkManager still reports
the connection as *activated*, and the desktop VPN indicator stays lit.

So the kill switch cannot be "turn traffic off when the VPN drops". It has to be
"nothing may leave except on a path I have verified, and the absence of such a
path is a block, not a fallback".

## Three processes, one that matters

```
┌─ user session (unprivileged) ───────────────┐  ┌─ root ─────────────────────┐
│ GNOME Quick Settings toggle  (extension.js) │  │ kiwi-killswitchd           │
│ kiwi-killswitch-settings     (GTK4)         │─▶│  nftables: inet + netdev   │
│ kiwi-killswitch              (CLI, gdbus)   │  │  systemd-resolved steering │
└─────────────────────────────────────────────┘  │  NM + kernel watchers      │
          D-Bus system bus, bus policy: `wheel`   └────────────────────────────┘
```

A GNOME extension is an unprivileged process in the compositor. It cannot touch
nftables, and it must not be able to. Enforcement therefore lives entirely in the
daemon, and the three front-ends are interchangeable views over one D-Bus
interface.

**Authorization is the D-Bus bus policy, not pkexec and not sudoers.** Group
`wheel` may call the daemon's methods; everyone else is denied by the system
bus's default-deny. This is what makes arming passwordless, and it is safer than
the alternatives because the surface it grants is a fixed set of validated
methods rather than "execute this program as root".

**That makes every value untrusted input.** Any process in a `wheel` session can
call these methods, so each value is validated when it is staged
(`clean_setting`, `clean_node`) and refused with a reason if it cannot be used.
Every token is then checked a *second* time on its way into a ruleset, because
the config on disk can predate the checks. Both layers are there because both
failures happened. A node's resolver field, stored as typed, was a way to write
arbitrary nft statements as root — and, through `include` and nft echoing the
offending line into the journal, to read root-only files. And a port list
containing `99999` was rejected by nft *together with the fallback that embedded
the same value*, which left an armed machine with no table at all.

Root is granted send access too. That is not a privilege increase — root can
already rewrite the config and restart the service — but without it `install.sh
uninstall` cannot disarm before removing the daemon, and root cannot recover from
a TTY. Both failed silently before this was added.

## The firewall

Two tables, built together and swapped in **one** `nft -f` transaction using the
`add table` + `delete table` + re-add idiom (`add table` is a no-op when the table
exists, unlike `add chain`, which is what makes the unconditional `delete` safe).
There is never a moment where the old rules are gone and the new ones are not yet
in place.

### `table inet kiwi_ks`, priority −10

`output`, `input` and (at `strict`/`paranoid`) `forward`, all `policy drop`, v4
and v6 together.

**Priority −10 is chosen against firewalld**, which puts its own filter chains at
10 (`NFT_HOOK_OFFSET` in `firewall/core/nftables.py`). We therefore run first. A
`drop` is terminal across base chains while an `accept` only ends the current
chain, so the kill switch blocks what it must *and* firewalld still filters
everything we pass. Verified on Bluefin 44 with firewalld 2.4.4 active: both
apply, and `firewall-cmd --reload` does not remove our tables — its
`build_flush_rules()` deletes only `table inet firewalld`.

Rule order in `output` is not cosmetic:

1. `oifname "lo"` — applications talk to the resolved stub on 127.0.0.53 through
   this, always.
2. the pinned established rule (below).
3. the exit interface.
4. the selected VPN's endpoints — over *any* uplink, because the handshake has to
   work before the tunnel it is building exists — and **only the protocol and
   port the tunnel itself uses**: WireGuard's peer port over UDP; for OpenVPN
   each `remote` with its own port and the connection's protocol; through a
   proxy, the proxy. An address-only rule let *any* traffic to that host leave
   around a dead tunnel, and a self-hosted VPN server usually serves other
   things too. An endpoint whose port cannot be determined still gets the
   address-only rule: a tunnel that cannot connect is the failure that makes
   people disarm.
5. the DoH bootstrap servers, tcp/443 — **only while a hostname endpoint needs
   resolving and nothing carries traffic, and only for root's sockets**
   (`meta skuid 0`). Emitted unconditionally it let every process reach those
   resolvers from the real address while the switch said "blocking everything".
6. the chosen resolver — **only when it is not reached through the tunnel.**
   Through the tunnel the exit accept already covers it, and an address rule
   with no interface on it would pass lookups onto the physical NIC in the
   moment between a tunnel dying and the ruleset being rebuilt.
7. **the DNS backstop.** It must sit *before* the bypass/mgmt/LAN accepts,
   otherwise those holes are also DNS holes. It cannot sit before the exit accept,
   because DNS through the tunnel is the entire point of `dns_mode=tunnel`.
8. bypass, mgmt.
9. IPv6 neighbour discovery (solicit, advert, router-solicit). IPv6 has no ARP:
   the kernel resolves a next hop with ICMPv6, and unlike ARP those packets *do*
   pass this hook. Dropped, no IPv6 neighbour is ever resolved, so a VPN server
   reached over IPv6 could never be handshaken with. Link scope only.
10. DHCP.

### `table netdev kiwi_ks_egress`, one chain per physical NIC

The `inet output` hook **cannot see `AF_PACKET` egress**. NetworkManager's own
DHCP client and anything holding `CAP_NET_RAW` write frames straight to the
device, bypassing the IP stack entirely. The netdev egress hook sits on the
device and sees them.

Measured on the test box, armed, with a hand-built Ethernet+IP+UDP frame written
via `AF_PACKET`:

| hardening | result | `ks-drop-out` | `ks-drop-egress` |
|---|---|---|---|
| `strict` | **frame left the machine** | 0 | (no chain) |
| `paranoid` | `ENOBUFS`, dropped at the device | 0 | 1 |

The inet counter stays at 0 in both cases — it never saw the packet. That is the
whole argument for this layer.

Tunnelled traffic reaches this hook already **encapsulated** and addressed to the
VPN endpoint, so `ip daddr <endpoint>` covers it, and anything else leaving a
physical NIC unencapsulated is by definition a leak.

Consequences that are easy to get wrong:

- **No conntrack in the netdev family.** Matching is address/port only. That is
  sufficient, because the question here is "may this address be spoken to at
  all", not "is this a reply".
- **A chain naming a device the kernel does not have fails the whole
  transaction.** Chains are generated only for NICs that exist right now;
  `LinkMonitor` rebuilds on every add/remove, and until it does the `inet output`
  chain still covers the newcomer.
- **Virtual uplinks are covered through their parent.** A macvlan/VLAN/bridge
  child has no sysfs `device` link and so gets no chain of its own, but its frames
  egress via the parent and hit the parent's chain. Verified: a raw frame written
  to a macvlan child was caught by the parent's `egress_enp1s0` chain.
- **EAPOL must be allowed** (`ether type 0x888e`). `wpa_supplicant` writes it via
  `AF_PACKET`, so dropping it means WPA-Enterprise wifi cannot associate at all —
  and it carries no IP payload, so it cannot leak an address.
- **`paranoid` is provisional on first apply.** One wrong allow-rule takes the
  machine fully offline with no way back in. It reverts itself to `strict` unless
  confirmed, and escalating *into* paranoid always re-arms that deadline even for
  a previously-confirmed setup, because the allow-list is built from settings
  that may have changed since.

### A kiwi-hotspot

kiwi-hotspot makes this computer an access point whose devices go out through
one kiwi-proxy exit. That is three things the drop policies stop: the computer
answers DHCP (it is the *server* there; the rules above only let it be a
client), it forwards the devices' packets into the hotspot's own tun device
(`kh-tun`), and with `paranoid` its Wi-Fi card sends to the devices.

kiwi-hotspot writes `/run/kiwi-hotspot/firewall.json` before it brings anything
up and removes it before it takes anything down:

```json
{"device": "wlp4s0", "tun": "kh-tun", "subnet": "10.42.77.0/24"}
```

While the note is there, `full()` adds:

| chain | rule |
|---|---|
| `input` | `iifname DEVICE udp sport 68 udp dport 67 accept` |
| `output` | `oifname DEVICE udp sport 67 udp dport 68 accept` |
| `forward` (`strict`, `paranoid`) | `iifname DEVICE oifname TUN accept` and the reverse |
| netdev egress of DEVICE (`paranoid`) | `udp sport 67 udp dport 68 accept`, `ip daddr SUBNET accept` |

None of these is a way out. The tun device leads to a program on this computer
that speaks SOCKS5 to the exit over loopback, and what the exit then sends is
forwarded or dropped by the rules that were already there.

`read_hotspot()` believes the note only as far as the machine agrees: a regular
file owned by root that no one else can write; `tun` exists, has `tun_flags`
and sits on no hardware (forwarding is opened *toward* it, so a real card there
would be a hole past the tunnel); `device` is a Wi-Fi card and is not the exit,
the kernel's route for general traffic, the protected tunnel or a gateway's
uplink; `subnet` is a private IPv4 network. Otherwise nothing is added, and the
hotspot's devices get nothing.

The note's size and time are part of `Net.fingerprint()`, so the reconcile tick
picks up a hotspot that started or stopped without a link event. The fallback
rulesets (`hard_block`, `lockdown`) carry none of it. The other modes have
accept policies and need none. `tests/run.sh hotspot` covers it in namespaces;
with real Wi-Fi it is not tested yet.

### The `forward` chain

`ip_forward` is commonly 1 on a developer workstation (podman, libvirt, Waydroid).
Forwarded packets **never traverse the output hook**, so without this chain a
container is a hole straight through the kill switch. Measured, with the host
itself fully blocked because the tunnel was dead:

| hardening | container reaching the internet |
|---|---|
| `standard` | **yes — while the host was blocked** |
| `strict` | no (`ks-drop-fwd` counted the drops) |

With the tunnel *up*, `strict` forwards the container out through the tunnel, so
it shares the host's exit IP. That is intended: containers are protected, not
severed.

An allowed network (`bypass_subnets`, `allow_lan`) is allowed for guests in both
directions of a conversation the guest started: `ip daddr <net> accept` going
out, and `ip saddr <net> ct state established,related accept` coming back.
Without the second rule a guest could send to the LAN and never hear the answer.
It is limited to established flows from that network, so the LAN still cannot
open a connection *into* a guest.

This is why `strict` is the default rather than `standard`.

## Which interface is what

Three classes, and the difference is load-bearing:

| class | how it is recognised | used for |
|---|---|---|
| **tunnel** | *positively*: WireGuard's `DEVTYPE`, a tun/tap's `tun_flags`, or a tunnel ARPHRD type — and not hardware, not on hardware, not a bridge, bond or bridge port | the only thing an exit may be |
| **uplink** | a real NIC, or something stacked on one (bridge, bond, VLAN — sysfs `lower_*`) | trusted nodes, the LAN, management routing |
| neither | everything else: `virbr0`, `docker0`, veth, dummy | nothing |

There used to be one test — "no backing device in sysfs" — answering both
questions. It is true of every tunnel, and of every bridge, bond and VLAN. So on
a machine whose uplink is `br0` the "an exit is never a physical NIC" gate let
the LAN interface through, and the same test hid that uplink from the node, LAN
and management logic. The first half is a leak: NetworkManager reports the
*base* device for a plugin VPN that has no address yet (seen live:
`ignoring non-tunnel iface 'enp1s0' for 'riseup-ovpn'` while OpenVPN was still
connecting), and on a bridged host that base device would have become the exit.

## One VPN, and why it is enforced only by the firewall

Several simultaneous tunnels fight over the routing table and over policy-routing
priorities. The predecessor project grew an elaborate `ip rule` construction
(priorities 5280/5281 and a private table) purely to make a tunnel stacked on
NetworkManager's WireGuard carry traffic. Permitting exactly one connection
deletes that entire mechanism, and with it the most fragile code in the design.

Enforcement is **firewall-only**: only the selected connection's endpoints are
reachable, so any other tunnel simply cannot complete a handshake. The daemon
never calls `nmcli connection up/down` on a connection of yours. A daemon that
downs connections races NetworkManager's autoconnect forever, and it takes away
a decision that belongs to the user. The one exception is a Kiwi network's own
connection, below.

Verified: armed for a WireGuard connection, starting `riseup-ovpn` left
NetworkManager reporting it active while **no `tun0` was ever created** — its
handshake to `204.13.164.252` was dropped. The exit never moved, and status
reported `conflicts = riseup-ovpn`.

### A VPN that carries only some networks

A connection set up to carry only its own networks (never-default, with routes
or narrow AllowedIPs) was protected like a full tunnel: the exit was its
tunnel, but the kernel sent everything else to the LAN, where the drop policy
took it. So the Internet was blocked — fail-closed, but reported as "protected
via corp". The status now compares the exit with where the kernel really sends
general traffic (`ip route get`, the same question the exit choice asks) and
says "blocking — corp carries only its own networks".

For such a connection the person can turn on **Only its networks**, a choice
stored per connection (`split` in `config.json`, `WriteSplit`/`ListSplit` on
the bus). It uses the shape of a network's `network` mode: `policy accept`, its
networks dropped on every interface but its tunnel (so they are blocked, not
sent onto a foreign LAN, while it is down), the person's bypass and management
networks accepted first, the same rules for forwarded traffic with `strict`.
Unlike `network` mode it does not force DNS: only its domains go to its
resolver, on its link, as routing domains; every other name is looked up as
before.

Its networks and domains are **read** from the connection, never written to it
— the one-VPN rule above stands. The networks are its saved routes and its
WireGuard peers' allowed-ips (known while it is down), plus whatever the
kernel routes into its tunnel now (routes OpenVPN pushes). Default routes are
not "its networks"; a peer allowing everything carries only what is routed to
it. The domains are its saved and handed-out search and routing domains. The
person can name either by hand. If the connection does carry everything after
all, the status says that the Internet goes through it — and directly if it
drops.

## Knowing what is actually alive

Three independent sources, because each one misses something:

- **`NMMonitor`** — NetworkManager D-Bus signals.
- **`LinkMonitor`** — `ip -o monitor link addr route`, restarted if it ever dies.
  This is not redundant with the above. **A tunnel that dies at the link level
  emits no NetworkManager signal**: NM still reports the connection as activated,
  and GNOME still draws a connected VPN. Verified on the test box —
  `nmcli` said `id-bluefin-dev:activated` with the interface `DOWN`. Without this
  watcher the ruleset keeps pointing at a dead interface and the only way back
  online is to disarm, which is exactly when the real address is exposed. **Do not
  remove it.**
- **the reconcile tick** — re-asserts a vanished ruleset and catches drift both
  watchers missed. Verified: deleting the table externally flipped status to
  `NOT PROTECTED` instantly (it is recomputed from the kernel on every read) and
  it was restored within one tick. Every five minutes it re-evaluates
  regardless, for what no snapshot shows: an endpoint edited in NetworkManager,
  a gateway whose MAC changed, a resolver setting NM pushed back. Each tick also
  asks resolved whether the steered link still has `~.` (one `resolvectl`
  call): NetworkManager pushes its own view when a connection (re)activates,
  and on the test box that landed after the daemon's apply for the same event,
  leaving lookups blocked until the next resync.
  It also watches the WireGuard session of a WireGuard exit (`watch_exit`, the
  same `Net.wg_silent` as for a network's tunnel beside a gateway): a session
  ends without any link or route event, and the status says "no WireGuard
  session … nothing gets through" until one is back. While there is none it
  sends one lookup into the tunnel each tick, so WireGuard tries a handshake.
- **a network with several masters** (version 2, docs/network-masters.md) —
  `KillSwitch._v2_view` hands Situation a version-1-shaped policy for the
  master in use (whose tunnel the kernel's default route uses, else `prefer`),
  and `_v2_finish` adds the others: their tunnels to `ev.extra_exits`
  (accepted like the exit, so the agent's switch between masters needs no
  rule change), their endpoints, their domains to `ev.dns_extra` (Dns.apply
  serves them on their own links, routing domains only). NetConn never
  touches a version 2 file's connections: they are the agent's. A gateway
  counts only with `verified` naming it, on the card it answers on, while
  that card's NetworkManager activation is the recorded one; until then
  `ev.check_holes` opens the gateway's `check` address:port for root on that
  card (`Firewall._check_rules`, and the netdev layer for `paranoid`).
- **the NetworkManager re-test** — `KillSwitch._uplink_opened`. Armed, the
  ruleset drops NetworkManager's per-card connectivity test (it would leave
  from the real address), so NetworkManager marks the card limited and adds
  20000 to its default route's metric; with two cards that decides which one
  carries the VPN (docs/limits.md, "Two network cards"). When an apply or a
  disarm lets a card out after a time it was not, the daemon runs `nmcli
  networking connectivity check` once, in a thread (it can take as long as
  the test): the penalty goes at once instead of within five minutes. It
  changes no connection and no setting.

### Idle has to be idle

The tick compares a snapshot of links, addresses and routes. `ip addr` prints
the seconds a DHCP lease has left, so the raw text differed on *every* reading:
on any DHCP machine the daemon saw "drift" each tick and re-applied everything,
four times a minute, for as long as it was armed. That reset the `ks-drop-*`
counters — the evidence of what was blocked — flushed the resolver cache, and
signalled both front-ends, one of which answered with synchronous D-Bus calls
from inside the compositor. On the test box 145 of 392 logged applies were this.

So the snapshot leaves lifetimes out, and an apply that changes nothing does
nothing: an identical ruleset is not reloaded (once the kernel confirms the
table is there), the resolver cache is flushed only when the DNS path changes,
`Changed` is emitted only when the status did, and the journal gets a line per
change of outcome rather than per apply. Measured after: 50 seconds armed and
idle, zero applies, zero signals, drop counters intact.

Both watchers share one debounce timer, with a ceiling — a link that flaps
without pause cannot postpone the sync for ever.

### `iface_up()` is not what it looks like

`ip link show <dev> up` exits **0 with no output** when the device exists but is
down. Reading its return code as liveness is silent and costly: a downed
WireGuard interface keeps its address, so it still resolves as the tunnel, and the
daemon reports `protected via id-bluefin-dev` while nothing is protected. We parse
the interface flags instead and require `UP` without `NO-CARRIER`.

When NetworkManager and the kernel disagree, status says so in words rather than
asking "is the VPN up?" — because the user is looking at a GNOME panel that says
it is.

## DNS

systemd-resolved runs in stub mode, so applications always query `127.0.0.53`,
which `oifname "lo"` permits unconditionally. **The leak surface is resolved's own
upstream query**, and the only thing that decides where that goes is resolved's
per-link configuration. So we set it directly with `resolvectl`, and back it with
an nftables rule that drops `udp/53` and `tcp/{53,853}` toward anything but the
chosen resolver.

| mode | resolver |
|---|---|
| `tunnel` | what the VPN pushed |
| `system` | the network's own — **only** on a gateway that matches a trusted kiwi-node |
| `custom` | a fixed address, optionally over DoT |

`system` on a network that is *not* a trusted node does not mean "blocked". The
network's own resolver is not offered, so the tunnel's is used instead and the
state reports as `fallback` — or `unmanaged` when the tunnel pushes no resolver
at all, where NetworkManager's configuration stands and the backstop, sitting
**after** the exit accept, still keeps lookups inside the tunnel. It only
degrades to `blocked` when there is no tunnel either.

`custom` is the one mode whose resolver is reachable **outside** the tunnel
while the tunnel is down. That is deliberate — it is the only way a VPN with a
hostname endpoint can find its server while armed — and it means lookups go to
that resolver from the real address in that state. Use DoT with it.

Every other link gets `default-route no`, which is what keeps the LAN's resolvers
out of the picture **without rewriting the NetworkManager profile**. We
deliberately do not touch `nmcli connection modify … ipv4.ignore-auto-dns`: that
edits the saved profile and needs a reactivation to take effect, i.e. the daemon
would have to bounce the user's connection.

Verified armed in `tunnel` mode: `resolvectl query` resolved `-- link:
id-bluefin-dev`, and a hand-built UDP packet to the LAN resolver hit the backstop.

### `resolvectl revert` is not a clean undo

It drops **NetworkManager's** servers along with ours, and NM never notices — not
on `nmcli device reapply`, not on its own. The link is left with no resolver at
all and DNS breaks system-wide, long after the kill switch was disarmed.
Reproduced on the test box. So `Dns.clear()` reverts *and then puts NM's own
answer back*, read from `nmcli device show`. Restoring the servers is also what
makes resolved recompute `DefaultRoute` as yes again.

### Endpoint lookup while armed

A VPN whose server is a hostname must be resolved *before* the tunnel exists,
when normal DNS is blocked. And `nft` resolves hostnames itself at load time, on
the host — so a hostname in the ruleset means a failed load, and because `nft -f`
is one transaction that takes the **whole kill switch** down at the worst moment.

So no hostname ever reaches a ruleset. The daemon resolves them itself over DoH,
to a **literal IP** the ruleset explicitly permits — no bootstrap loop, nothing to
resolve first. Every answer is pinned (all of them, because round-robin means the
address we allowed and the one the client dials can differ) and cached in
`config.json`, so a boot-time restore has addresses before the network is usable.

The certificate **is** verified, against the address that was dialled. The big
public resolvers (1.1.1.1, 9.9.9.9, 8.8.8.8) all carry their IPs as
subjectAltName entries, so nothing has to be resolved first; an earlier revision
switched verification off on the assumption that it was impossible. It matters:
an unverified answer lets whoever runs the local network choose which addresses
the ruleset whitelists. A server without an IP SAN is configured as
`ip#hostname` and checked against the name. One hostname is asked about at most
every two minutes — every lookup is a blocking call on the main loop.

**What this does not do** is resolve the name for the VPN client. NetworkManager
and OpenVPN look their endpoint up themselves, through the system resolver, and
that is blocked while no tunnel is up. So today a hostname endpoint can
reconnect while armed only with `dns_mode=custom`. See "Known limits" in
`design/TODO.md`.

## State that outlives the process

The daemon has `Restart=always` and survives reboots. Anything it changes on
the running system — resolved overrides, pinned management routes — is therefore
**persisted** under `runtime` in `config.json`, and cleaned up at startup when
disarmed.

This was not the original design and it was wrong. With the record held only in
memory, a single restart orphaned it: disarm left `enp1s0` with `Default Route:
no` and DNS broken system-wide, with nothing left that knew to undo it.

The record says what we **own**, so it can be undone exactly. It does not say
what **exists** — only the kernel does. Management routing once asked the record
both questions, so a policy rule that had vanished was never put back, and a
reboot while armed is enough for that: rules do not persist, the VPN took the
default route, and the admin LAN went into the tunnel with it. Every apply now
checks the kernel and repairs what is missing.

## Failing closed, in layers

"A ruleset that fails to apply must block" is easy to state and was violated
four different ways. What is in place now:

- **`apply()` never raises.** Anything that goes wrong before a ruleset is
  loaded ends in a block and a status that says so. It used to be able to raise
  — a malformed hostname in a connection was enough — and then `armed` was
  already saved, no table was loaded, status still read "disarmed", and the next
  start crashed on the same input.
- **Three rulesets, each needing less than the one before:** the real one; the
  hard block (management path only); the bare lockdown, built from no setting
  at all, so no setting can break it.
- **Steps that sit on top of the firewall cannot take it down.** DNS steering
  and management routing run after the ruleset is loaded; if one fails, that is
  logged and the ruleset stays.
- **An unreadable config is not "defaults".** A missing file is a fresh install.
  A file that exists and does not parse falls back to the last good copy
  (`config.json.bak`), and failing that the machine is treated as armed with
  nothing permitted. Saves are fsynced, because a rename without one can
  survive a power cut as an empty file.

## One flat configuration, and the Apply transaction

There is **one live configuration**, not a set of named profiles. An earlier
revision modelled every setting as belonging to a profile, and it was wrong in a
way worth recording: the thing people actually come to this application for is
*which VPN connection is protected*, and wrapping that in profile bookkeeping put
a layer of bookkeeping in front of the one control that matters — to the point where DNS
could not be configured at all without first creating a profile. The connection
list now sits on the front page and every setting is a plain key.

Edits are staged in `pending` and promoted by `Apply()` in one step, after which
the new ruleset is installed by a single `nft` transaction. There is no
half-applied state and **no disarm in between**, which is what makes reconfiguring
*while already on the untrusted network* safe. `instant_apply` turns staging off
for people who prefer it.

`GetConfig` deliberately reports only what is **in effect**; staged values come
from `GetPending`. A `config` listing that showed unapplied values as if they were
live would recreate exactly the confusion staging exists to prevent.

## Trusted kiwi-nodes

A gateway that already tunnels for you can stand in for the VPN,
matched on IP **and** MAC. MAC binding defeats a hostile network handing out your
router's address; it does not defeat an attacker already on the wire forging a
MAC. Documented tradeoff. A node saved without a MAC is matched on its IP alone,
and any network that hands out that gateway address then opens the switch.

The MAC is read with **one raw ARP request**, not by pinging the gateway and
looking in the kernel's neighbour table. The ping is an ordinary packet, so the
kill switch's own drop policy stops it before the kernel has any reason to ARP —
which left a MAC-bound node unrecognised whenever the machine came up armed.
ARP is not IP and never passes the inet hooks.

**Trust is opt-in and never inferred** — either name the node in `trusted_node`, or
turn on `auto_node` deliberately. An earlier version matched any configured node
against the current gateway, which meant a setup saying "protect me with VPN X"
would silently drop the VPN whenever the gateway happened to be in the nodes list.
Merely being on a known LAN must not disable the VPN the user asked for.

## A Kiwi network's policy

On a computer that belongs to a Kiwi network, kiwi-server's client agent (root)
writes `/etc/kiwi-killswitch/network.json`: the network's connection, the modes
the computer may use (`full`, `network`, `off`), its default, whether it is
locked, the gateways, resolvers, mesh subnets and domains. The user-facing
description is [network.md](../docs/network.md). Without the file none of the code
below runs, and status, rulesets and NetworkManager calls are what they were.

**The file adds; it does not take away.** A first cut refused the person's own
settings while a file was in force and offered only the network's modes, so a
computer that joined a network lost its own VPN, trusted nodes and DNS choices
without anyone asking. That was wrong. Now a fourth mode that is never in the
file, `own`, is the kill switch exactly as without a network, with the person's
settings; on a computer the file does not lock, `own` and `off` are always
available and the settings are never refused. In `own`, `apply()` does not
consult the policy at all and runs the standalone path. Only `locked` (a managed
computer) removes `own` and refuses the settings.

**The file is untrusted input, validated as a whole.** Every field is checked
the way a setting is (`NetworkPolicy.from_dict`), and one bad value refuses the
whole file: half a policy is not a policy. The file must be a regular,
root-owned file that only root can write, opened with `O_NOFOLLOW`, at most
64 KiB, because it decides which gateways are trusted without the person
opting in. All ten fields are required; a missing `locked` read as `false`
would be a bad file quietly unlocking a managed computer. A gateway needs at
least one MAC, for the same reason: the IP-only match a hand-made node may use
is not offered to a policy nobody at the computer agreed to.

**A refused file never opens anything.** The last good policy is kept in
`config.json` (`network`, with its sha256) and stays in force; the reason goes
to the journal and to `network_error` in the status. With no good policy ever
seen, the daemon carries on as without a file. A missing file is different: it
is the network letting go, so the remembered policy is forgotten, the person's
own settings apply, and `armed` stays as it was. A computer that was in `full`
keeps blocking until someone decides otherwise.

**While a policy is in force, it is the only writer of `armed`.** `armed` is
`mode != off`, recomputed whenever the file or the person's pick changes
(`follow_policy`). The boot unit reads the policy too and blocks if either the
saved state or the policy asks for it. The person's pick (`network_mode`) is
kept across reboots: `own` and `off` always, a network mode only while the file
offers it; a file that drops it moves the computer to the default and forgets
the pick, so it does not jump back when the mode returns. A locked policy always
means the default. `Arm(<connection>)` keeps its meaning: protect that
connection, with the person's settings, which is `own`.

**The modes, in nftables and NetworkManager terms:**

| mode | nftables | the network's NM connection |
|---|---|---|
| `full` | the full fail-closed ruleset, exactly as without a network; the exit is the tunnel or a matched gateway's uplink. With a gateway's uplink as the exit and the tunnel up beside it, the tunnel is also accepted for the mesh subnets only (output, replies, inbound, forward); resolved sends every name (`~.`) to the file's resolvers on the tunnel's link when they are in the mesh and WireGuard has a session on it (`Net.wg_silent`: a handshake ever, and within 180 s for a keepalive peer), else on the exit's. The reconcile loop watches that session, since it comes and goes without any event, and while there is none sends one lookup into the tunnel each tick so WireGuard tries a handshake | `ipv4.never-default no`, `ipv4.dns-search ~<domain>…`, `+ipv4.routes <mesh>`; autoconnect yes and brought up. On a matched gateway's LAN `never-default yes`, set in the same modify as autoconnect (NetworkManager starts an autoconnect profile the moment the flag is set): the network's access rules are by VPN address, and a gateway masquerades its LAN clients to its own, so without the tunnel group-limited services refused the computer |
| `network` | `policy accept`; DNS (udp/53, tcp/53, tcp/853) accepted only to the file's resolvers and only out the tunnel or gateway, dropped otherwise; then the person's `bypass_subnets`, `allow_lan` and `mgmt_subnets` accepted; then mesh subnets dropped on every interface but the tunnel (or a matched gateway's uplink). With `strict` or `paranoid` hardening the same rules in a `forward` chain, so containers and VMs get them too. Nothing inbound. Resolved sends every name to the file's resolvers, on the tunnel's link, or on a matched gateway's uplink while WireGuard has no session on the tunnel (as in `full`) | `never-default yes`, the same domains and routes, autoconnect and up as in `full` |
| `own` | the standalone ruleset with the person's own VPN, nodes and DNS, exactly as without a file | autoconnect no, brought down once on the way in (left alone if it is the person's pick); left up in its full-tunnel shape it would own the default route |
| `off` | no tables | autoconnect no, brought down once on the way in |

The mesh routes are there because NetworkManager adds **no** peer route for a
WireGuard peer with `AllowedIPs 0.0.0.0/0` when `never-default` is set, so network
mode would otherwise route nothing into the tunnel. A LAN that overlaps a mesh
subnet opens nothing: whoever runs a LAN picks its range, and until 0.4.3 a
hostile one opened the mesh by claiming it. What stays open is the gateway
(`rt ip nexthop`), DHCP, and the networks this computer makes itself
(`Net.own_subnets`, each pinned to its device).

A gateway as the exit is an address, not a card (`Firewall._gate_matches`): the
next hop the kernel picked has to be the gateway, or the destination a device in
the LAN's private range. This holds in `output`, for established connections and
in `forward`.

DNS follows the mode, with no separate switch: in both `full` and `network`
every name goes to the network's resolvers, because they carry the network's
blocklist; a mode that sent only the network's own domains there was in a first
draft and was dropped before release, as was a third, DNS-only mode.

`network` reports `state = dns-only`, the word every front-end, old ones
included, shows as "not protected". A new state word would have fallen into the
"protected" branch of a toggle installed before network modes existed, and the
two halves of this app are installed separately.

**The one connection the daemon drives.** Everywhere else the daemon only
observes connections. The network's connection is different: the network made
it, and the network's file says how the computer uses it. So `NetConn` owns its
routing properties and brings it up or down with the mode, for that connection
only, named from the validated file, after the ruleset is already loaded. It
reads the profile first and modifies only what differs, so an idle machine
makes no change; an identical change that NetworkManager does not keep is not
retried for two minutes, because each re-activation triggers the events that
would bring the daemon back to retry it. "Up" is rate-limited to once in 30
seconds, and a timer comes back when the wait is over: the event that found the
connection down is already handled, and nothing else would ask again until the
5-minute resync. On a gateway's LAN it is skipped and autoconnect is switched
off, because NetworkManager starts an autoconnect profile the moment the flag
is set; the hardware test caught exactly that, a tunnel coming up next to the
gateway. "Down" happens once, on the way into `off` or `own`, so a person who
brings it up by hand meanwhile is left alone.

**Locked.** A locked policy without `choice` refuses `SetMode` to anything but the default
(`own` included), `Disarm`, `Arm` with another connection and the settings of
`own`, all with a reason. It also refuses
the settings that would turn `full` into `off` by another name (`bypass_subnets`,
`allow_lan`, `mgmt_subnets`, `hardening=standard`, `developer_mode`,
`deadman_sec`), drops such a change if it was staged before the lock, and the
deadman timer does not disarm it. Values already in force when the lock came
are left as they are. `--panic` stays root's way out: it sets the policy in
force aside by its hash (`network_aside`) until the network sends a different
file. Without that, the restarted daemon would arm again at once, and a locked
computer could never be recovered, nor uninstalled: `install.sh uninstall`
falls back to `--panic` when `disarm` is refused.

**Choice, and people without admin rights.** `choice` (version 2, only with
`locked`) lets a pick among the file's modes through; `off` may not be one of
them, so a choice can never be a way out. A missing or false field is the plain
lock, and an older daemon ignores it, so the mistake is always the closed side.
People outside the admin group get two methods of their own instead of a check
inside `SetMode`: who may call what is then decided by the bus alone, in one
file, and the daemon needs no idea of users and groups. `GetNetworkStatus` is a
list of allowed fields (`EVERYONE_READS`), so a new status field stays private
until someone adds it. Both are open to every process on the computer, so they
are cheap by construction: the status is worked out once a second at most, and
`ChooseMode` reloads the rules at most every two seconds. A policy that root set
aside with `--panic` is not brought back by `ChooseMode`.

**The file is noticed within a second** through a directory monitor on
`/etc/kiwi-killswitch` (GIO, local backend only), and the 15-second reconcile
tick stats it regardless, armed or not.

## Boot

Two units, because "block early" and "run the daemon" want different orderings:

- `kiwi-killswitch-boot.service` — `DefaultDependencies=no`, before
  `network-pre.target`. If we were armed it builds a hard block from the config
  and loads it; if that is rejected, the bare lockdown.
- `kiwi-killswitchd.service` — before `NetworkManager.service`, replaces it with
  the real ruleset.

Both are ordered *after* `nftables.service` and **neither pulls it in.** Fedora's
unit runs `nft flush ruleset` when it stops. An earlier `Wants=` started it on
every machine that had left it disabled, and from then on each shutdown ended
with our tables — and firewalld's — being flushed while the links were still
up. We need the `nft` binary, which needs no unit.

Measured on a real reboot:

```
01:40:03.816  Starting kiwi-killswitch-boot.service
01:40:04.087  Finished kiwi-killswitch-boot.service   <- blocked here
01:40:04.450  Started kiwi-killswitchd.service
01:40:04.458  Starting NetworkManager.service         <- 370ms later
```

There is no window. Re-measured after the changes above, rebooting armed with a
MAC-bound node and a management subnet: block loaded at `:43.044`,
NetworkManager starting at `:43.184`, the management rule restored and the node
recognised by `:44.323`, the SSH session back without a gap in the rules.

## Tests

`tests/run.sh` runs the real daemon file inside throwaway user + network
namespaces — real nft, real routing, real sockets, no root, nothing touched on
the machine. Every check is named for a failure that actually happened. It does
not replace `docs/verify.md`: NetworkManager, resolved and hardware are not in
it. The `net*` groups cover a Kiwi network's policy, each mode with real traffic
where it matters, against a small stand-in for NetworkManager's profile of the
network's connection. `ext` runs the real Quick Settings extension under plain
`gjs`, its GNOME Shell imports replaced by `tests/ext_stubs.js`, against the
real daemon on the test's private bus.

## Deliberately not done

- **No connection management** of your connections. Ever. See above. A Kiwi
  network's own connection is the single exception, and only while its file is
  in force.
- **No DNS interception or redirection**, no dnsmasq in the path, no per-app
  routing, no namespaces.
- **Nothing in `/usr`** — it is ostree-immutable. Root parts live in `/usr/local`
  (a symlink to the writable `/var/usrlocal`), config in `/etc/kiwi-killswitch`.
- **No third-party Python.** PyGObject plus the standard library, and
  `nft`/`ip`/`nmcli`/`wg`/`resolvectl`, all of which are in the base image.
- **Not Tails or Whonix.** This stops network-level leaks. It does nothing about
  browser fingerprinting, WebRTC, or an application that phones home *through* the
  tunnel.
