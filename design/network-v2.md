# network.json version 2 — draft

Status: written 2026-12-18 for kiwi-server's machine agent (its backlog 196),
and implemented the same day. The contract for the file's writer is
docs/network-masters.md; this page keeps the reasoning. One addition to the
draft: a gateway names where the agent checks it (`check`, address:port),
and the kill switch opens exactly that, for root, on the card where the
gateway answers, until it is verified. Version 1 files work exactly as
before.

0.4.1, from kiwi-server's review of its agent side: NetworkManager numbers
its active connections from 1 again whenever it starts, in the same order
at boot, so an activation path alone repeats after a reboot. A record left
in the file could then be trusted at boot on a LAN copying the gateway,
before the agent checks. `verified` now also names NetworkManager's run
(`nm_invocation`, systemd's InvocationID), which is new on every start. A
boot ID was the other candidate; it misses a restart of NetworkManager
within one boot. The status gained `network_master_states` and
`network_gateway` for the agent.

## What changes from version 1

| | version 1 | version 2 |
|---|---|---|
| tunnels | one connection (`vpn`) | one per master (`masters`), several up at once |
| who changes the connections | the kill switch (`NetConn`): default route, routes, DNS search, autoconnect, up/down | the agent alone; the kill switch only reads them |
| which tunnel carries the Internet | the one connection | whichever master the kernel's default route uses; the agent decides it |
| a gateway on its LAN | trusted on IP + MAC | trusted on IP + MAC **and** the agent's check of that very link |

Two reasons for the middle rows. Two programs changing the same
NetworkManager profile race each other: with version 2 only the agent does.
And every master's tunnel is the network's own VPN, so the kill switch
accepts all of them as exits: switching masters needs no change to the rules
at all, so there is no open moment and no blocked one beyond the tunnel's own
handshake.

## The file

```json
{
  "version": 2,
  "network": "home",
  "modes": ["full", "network", "off"],
  "default": "full",
  "locked": true,
  "masters": [
    {"name": "east",   "vpn": "home-east",
     "mesh": ["10.9.0.0/16"], "dns": ["10.9.0.1"], "domains": ["home"]},
    {"name": "west", "vpn": "home-west",
     "mesh": ["10.8.0.0/16"], "dns": ["10.8.0.1"], "domains": ["west.home"]}
  ],
  "prefer": "east",
  "gateways": [{"name": "home gateway", "ip": "192.168.2.69", "macs": ["aa:bb:cc:dd:ee:01"]}],
  "verified": {"gateway": "home gateway", "device": "enp1s0",
               "activation": "/org/freedesktop/NetworkManager/ActiveConnection/7"}
}
```

| field | meaning |
|---|---|
| `version` | `2`. |
| `network`, `modes`, `default`, `locked`, `gateways` | as in version 1. |
| `masters` | 1 to 8. Each: `name` (unique), `vpn` (its NetworkManager WireGuard connection, unique), `mesh` (its VPN ranges, CIDR, none overlapping another master's), `dns` (its resolvers, inside its own `mesh`), `domains` (its DNS domains, may be empty). |
| `prefer` | The master whose resolvers get every name when no master is the default route (on a gateway's LAN, in `network` mode). Optional; the first master when left out. |
| `verified` | Optional. The agent's word that it checked a gateway on one link: the gateway's `name`, the `device`, and that device's NetworkManager active connection (`nmcli -g GENERAL.CON-PATH device show <device>`), which is new on every activation. |

Endpoints are not in the file: the kill switch reads each master's endpoint
from its connection, as version 1 does. (Open question below.)

## What the kill switch does with it

**`full`:**

- The exit is the master whose tunnel the kernel's default route uses. If no
  master's is, and this is a verified gateway's LAN, the gateway's uplink.
  Otherwise everything is blocked.
- Accepted out: every master's tunnel; every master's endpoints on any
  uplink (the handshake has to work before its tunnel exists); on a verified
  gateway's LAN, that uplink; DNS only to the masters' resolvers; the
  person's management and bypass ranges as now. Nothing else.
- DNS: every name (`~.`) to the exit master's resolvers on its link; each
  other master's `domains` to its own resolvers on its own link. On a
  gateway's LAN every name to `prefer`'s resolvers on its tunnel while it has
  a WireGuard session, through the gateway otherwise (as 0.3.3).
- Status: which master or gateway is the exit, and per master whether it is
  up and has a session (0.3.6's check).

**`network`:** each master's `mesh` only through its own tunnel (or a
verified gateway), dropped on every other interface; every name to
`prefer`'s resolvers, as version 1. **`off`, `own`, `locked`:** as version 1.

## The one-step swap

- A changed file is seen within a second (the existing file monitor), parsed,
  and checked. A file that cannot be used changes nothing: the previous
  policy and rules stay, and the status says why (as version 1).
- Rules are always replaced in one nft transaction that removes and re-adds
  both tables (`Firewall._wrap`): there is no moment without the old table and
  before the new one.
- A switch of master by the agent changes routes, not the file. The kill
  switch follows within about a second (the same debounce as for any route
  change) for DNS and the status; its rules do not change.
- Adding a master: the agent writes the file first, then brings the new
  connection up (its handshake needs the endpoint rule). Removing one: the
  agent brings it down first, then writes the file.

## Recognising home

A gateway's IP and MAC address can be copied by any LAN. So the kill switch
trusts a gateway only when all of these hold:

1. the gateway's IP answers with one of its MACs on the uplink (as now);
2. `verified.gateway` names it, and `verified.device` is that uplink;
3. that device's active connection now is `verified.activation`.

Unplugging, reconnecting, resuming or joining other Wi-Fi gives the device a
new activation, so the old record no longer counts, even before the agent
writes again. Until the agent has checked the new link, `full` goes through
the masters' tunnels (or blocks). It never falls back to the uplink.

The agent's check needs one hole while the kill switch is armed: if it talks
to a network machine on the LAN, for example the gateway on TCP 443, the kill
switch would allow exactly that address and port, for root only (`meta skuid
0`), on the uplink, for each listed gateway. That is the same kind of narrow
hole as the DoH bootstrap.

## What I need from the agent side

1. One NetworkManager WireGuard connection per master, made and changed only
   by the agent: autoconnect, its `mesh` routes, never the default route except
   the master the agent picks, persistent keepalive on the peer (so a dead
   session shows), and **a listen port of its own or none**. Two profiles with
   the same port cannot be up at once ("Address already in use"; seen on the
   dev VM).
2. The file written whole and by rename, root-owned, mode 0644, and only when
   something in it changed: every write re-evaluates everything. When: the
   set of masters or their ranges change; after each check of a link
   (`verified` written, or removed if the check failed); `prefer` changes.
3. The check itself: which address and port it contacts, and that it runs as
   root, so the hole can be that narrow. And how long it takes after a link
   comes up: that is how long a home LAN is blocked (or goes through the
   masters) after a resume.
4. Masters' `mesh` ranges distinct, and each master's resolvers inside its
   own `mesh`.
5. What Kiwi Agent wants to read back from the kill switch's status over
   D-Bus (`GetStatus`), beyond the exit and the per-master sessions.

## Open questions

- Endpoints from the file as well? Then the kill switch could refuse a
  connection whose endpoint differs from the network's word. NetworkManager
  alone is one source, and the agent made the connections anyway.
- Is 8 masters enough?
- `locked` with several masters: anything new, or exactly as version 1?
