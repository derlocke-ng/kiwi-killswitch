# A network with several masters

A Kiwi network can have more than one master, each with its own VPN range:
for example one master in a data centre and one at home. Version 2 of the
network's policy file names all of them. Each master gets its own
NetworkManager connection on this computer, and all of them may be up at
the same time. This page is for whoever writes that file: kiwi-server's
machine agent, or an administrator testing one by hand.

Everything not said here works as with version 1: the modes, a locked
computer, a file that cannot be used, and a file that goes away
([On a Kiwi network](network.md)).

## Who does what

- **The machine agent** decides which master carries this computer's
  traffic, and switches between them by changing which connection is the
  default route. It makes and changes the masters' connections: up and down,
  routes, never-default, keepalive. It checks whether a LAN is one of the
  network's own (see [Recognising home](#recognising-home)) and writes the
  file.
- **The kill switch** only reads. It never changes a master's connection.
  It allows every master's connection out, so a switch from one master to
  another needs no new rules: there is no moment when traffic is let out
  unprotected, and none when it is blocked for the switch itself.

## The file

```json
{
  "version": 2,
  "network": "home",
  "modes": ["full", "network", "off"],
  "default": "full",
  "locked": false,
  "masters": [
    {"name": "east", "vpn": "home-east",
     "mesh": ["10.9.0.0/16"], "dns": ["10.9.0.1"], "domains": ["home"]},
    {"name": "west", "vpn": "home-west",
     "mesh": ["10.8.0.0/16"], "dns": ["10.8.0.1"], "domains": ["west.home"]}
  ],
  "prefer": "east",
  "gateways": [{"name": "home gateway", "ip": "192.168.2.69",
                "macs": ["aa:bb:cc:dd:ee:01"], "check": ["192.168.2.69:443"]}],
  "verified": {"gateway": "home gateway", "device": "enp1s0",
               "activation": "/org/freedesktop/NetworkManager/ActiveConnection/7",
               "nm_invocation": "4f1c2d3e5a6b7c8d9e0f1a2b3c4d5e6f"}
}
```

| field | what it means |
|---|---|
| `version` | `2`. |
| `network`, `modes`, `default`, `locked` | As in version 1. |
| `masters` | 1 to 8 masters. Each has a `name`, its connection `vpn` (WireGuard), its VPN ranges `mesh` (at least one), its resolvers `dns`, which must lie in its own ranges, and its DNS `domains`. Optionally its `server`: the DNS name of its WireGuard server, without a port, for a master whose address changes ([A master that moved](#a-master-that-moved)). No two masters may share a name, a connection, a range or a domain. |
| `choice` | Optional; only with `locked` set to `true`. `true` lets the person switch between `full` and `network`; `modes` may then not contain `off` ([Leaving the choice to the person](network.md#leaving-the-choice-to-the-person)). |
| `auto_connect` | Optional. `true` or `false`: whether Auto-connect is on when the person picked nothing ([Auto-connect](#auto-connect)). Write it only if the agent follows the person's pick. Versions before 0.6.0 ignore it. |
| `nodes` | Optional. The network's machines that may be the other end of a master's connection on their own LAN: up to 256, each with its `name`, its WireGuard public `key` and its `endpoint` (`address:port`, a private address) ([At home through a node](#at-home-through-a-node)). Versions before 0.7.0 ignore it. |
| `lan_allow` | Optional. Devices the computer may reach beside the VPN in `full`, such as a printer: up to 64, each with a `name` and its `address` (a private address or network, not one of the network's own). An entry counts only at home, that is while one of the `nodes` is the other end of the VPN; with `"anywhere": true` it counts everywhere. Versions before 0.7.0 ignore it. |
| `prefer` | The master whose resolvers get every name while no master is the default route: on a gateway's LAN, and in `network` mode. Optional; the first master when it is left out. While its connection has no WireGuard session, a master whose connection has one gets the names instead. |
| `gateways` | Optional; without it as with an empty list (versions before 0.7.0 need it). As in version 1, plus an optional `check`: up to 4 `address:port` (TCP) where the agent checks that this LAN is the network's own. |
| `verified` | Optional. The agent's record that it checked a gateway: the gateway's `name`, the network card (`device`), that card's NetworkManager activation (`nmcli -g GENERAL.CON-PATH device show <device>`) and NetworkManager's current run (`nm_invocation`: `systemctl show -p InvocationID --value NetworkManager.service`). All four are required. A fifth, `link_losses`, is optional: how often that card had lost its link when the check began ([Recognising home](#recognising-home)). |

A master's server addresses are read from its connection, as in version 1.

A file can hold up to 8 masters with 64 ranges, 8 resolvers and 32 domains
each, and 256 gateways with 16 MAC addresses and 4 `check` addresses each. It
can be up to 256 KiB. A file over one of these limits is refused as a whole.
Versions before 0.4.5 accept 32 gateways, 32 ranges and 64 KiB.

### At home through a node

The VPN connection stays up all the time, and its address stays the same. On a
LAN with one of the network's machines, the agent makes that machine the other
end of the connection: it adds it as a WireGuard peer and moves the VPN's
range, and with everything through the VPN also the Internet, from the
master's peer to it. On leaving, it moves them back.

No LAN has to be trusted for this, so such a file lists no `gateways`. In
`full` the kill switch lets exactly this out:

- **WireGuard's own packets to the `nodes`**, on any LAN, because the agent
  finds out by the handshake whether it is at home: only the node's key can
  answer it. The kill switch knows these packets by the mark of the master's
  connection (`wireguard.fwmark`), which the kernel puts on them. Only root can
  put it on anything else, so no other program gets to a node's address and
  port.
- **The masters' servers**, known by the keys in the saved connection. They
  stay allowed while their peers carry nothing, or the way back would be shut.

Everything else on the LAN is closed, at home too, except what `lan_allow` or
the person's own settings open. An entry of `lan_allow` counts from the node's
first handshake on that LAN. When the computer leaves, the entry is closed at
once, also while the agent still takes the node for the other end: on another
LAN the same address is another device.

The status names the node in `network_exit`, and in its text ("at home through
…"). `network_nodes` says `allowed`, or which connection has no mark.

### Other peers in a master's connection

On a LAN it checked, the agent may add WireGuard peers to a master's
connection that is up, one for each of the network's machines on that LAN.
Such a peer carries a single address (`/32`, or `/128` for IPv6) out of the
range the master's peer carries, or no address while the agent still tries
it. The kill switch does not take such a peer for the master:

- It gets no rule of its own. In `full` it can be reached only while a trusted
  gateway carries the Internet, because the LAN's private range is open then.
  Everywhere else its LAN address is blocked, unless one of your settings
  allows that network.
- Its handshakes do not count for the master's session. The status says when
  the master does not answer, also while such a machine does.

This is for a file without `nodes`. With them, WireGuard may go to each node
as described above.

## Which master carries traffic

The master whose connection the kernel's default route uses. The status
names it: `network_exit` is the master's name (or on a LAN of the network the
name of its node or gateway), and `network_vpn` is its connection. `network_masters` lists all of
them. For the agent there are two more fields:

- `network_master_states`: JSON, one entry per master with its `name`,
  `vpn` and `state`: `down`, `session` (WireGuard has a session), `no
  session`, or `up` (up, but not readable as WireGuard). A change shows
  within about 15 seconds.
- `network_gateway`: `trusted`, or why no gateway is trusted now: `not
  checked`, `checked before NetworkManager last started`, `<card> was
  connected again since the check`, `<card> lost its link since the check`,
  `<gateway> does not answer on <card>`.
  Empty when the network has no gateways.

- Every name is looked up at that master's resolvers, inside its connection.
  Each other master's `domains` go to that master's own resolvers, inside
  its own connection.
- When the agent switches masters, the kill switch follows within about a
  second, for name lookups and the status. Its firewall rules stay as they
  are.
- If two masters are the default route for a moment while the agent
  switches, traffic goes through whichever the kernel picks; both are
  allowed, so nothing is blocked and nothing leaks.
- A master with no `domains` gets no names of its own: only the master in
  use gets names. Every master may have none. The kill switch then takes the
  search and routing domains NetworkManager set off that master's connection,
  for as long as it decides where names go, so a master that cannot be
  reached does not take any names with it.
- Domains that several masters share cannot be in `domains`. Set them on the
  masters' connections instead (`ipv4.dns-search`). The kill switch reads
  them from the master in use and sends those names to its resolvers, even
  when the LAN hands out the same domain.
- If no master is the default route, `full` blocks everything except the
  masters' own ranges, which still go through their connections, as version 1
  does while the network's connection does not carry everything yet.

## Recognising home

A gateway's address and MAC address can be copied by any LAN. With version
2 a gateway stands in for the masters only when all of these hold:

1. it answers at its address with one of its MAC addresses, as in version 1;
2. `verified` names it, on the network card it answers on;
3. NetworkManager is still in the run `verified` records, and that card is
   still in the activation it records;
4. the card has not lost its link since the check.

Unplugging the cable, reconnecting, resuming from sleep or joining other
Wi-Fi gives the card a new activation. From that moment the gateway is not
trusted, before the agent has written anything. NetworkManager numbers its
activations from 1 again whenever it starts, so after a reboot or a restart
of NetworkManager the same activation path can come back; its run is new
then, so an old record never counts.

NetworkManager keeps an activation when a cable is out for a few seconds
only, and the cable may be in another LAN afterwards. So `link_losses` counts
too: the kernel's `carrier_down_count` of the card, plus that of every device
directly under it when the card is a bridge or a bond. When the count is no
longer the one in the record, the gateway is not trusted. Without
`link_losses` in the record, the count from when the kill switch first saw
the record's activation is used.

Until the agent has checked the LAN again and written a new record, `full`
goes through the masters, or blocks.

The agent's check needs to reach the LAN while the kill switch is armed. For
each gateway that answers with one of its MAC addresses but is not verified,
the kill switch allows exactly the gateway's `check` addresses and ports:
TCP, for processes running as root, out of that card only. Nothing else on
the LAN is opened for it. A `check` address may be the gateway itself or
another machine reached over that LAN, for example the network's control
node.

## Auto-connect

With Auto-connect on, the computer's traffic goes through the network's
gateway on a LAN the agent checked, and through the VPN everywhere else. With
it off, everything goes through the VPN on that LAN too. The agent does this;
the kill switch changes no connection for it, and its rules are the same with
the switch on and off.

Behind a trusted gateway the agent may take the masters' connections down. The
kill switch does not bring them up again: the Internet, the LAN and the
masters' ranges then go through the gateway, and every name is asked there.
When the computer leaves that LAN, `full` blocks everything except the
masters' servers until one of the connections is up and carries the traffic.
So bring it up at once.

The kill switch offers the switch in the Quick Settings menu and keeps the
person's pick. It does so only when the file has `auto_connect`, and only
where the tunnel is the person's to choose: on a computer that is not
`locked`, or with `choice`. On any other locked computer the network decides,
and no pick is shown or taken.

Two fields of the status are for the agent, both empty while the switch is
not offered:

- `network_auto_connect`: the person's pick, `on` or `off`; empty while they
  have not picked. Without a pick, the network's own setting counts.
- `network_auto_default`: what the file says, `on` or `off`.

The pick stays through restarts and new files. It is not used while the
network does not leave it to the person, and it is forgotten when the
computer leaves the network. A change sends the D-Bus signal `Changed`.

## A master that moved

A master at home often has an address that changes: its line gets a new one,
and a dynamic DNS name follows it. The master's connection still points to the
old address, so it gets no WireGuard session. In `full` nothing else gets out
either, name lookups included, so the agent cannot find the new address. Give
the master its `server` name in the file and the kill switch looks it up
itself:

- Only while no master has a WireGuard session (`no session` or `down` in
  `network_master_states`), after 20 seconds of that, and not at home through a
  node. A master that answers ends it.
- It asks the DNS-over-HTTPS servers of the setting `doh_servers`
  ([Settings](settings.md); on a locked computer the default ones) over each network card that has a default route,
  outside the VPN. Only the kill switch's own lookups get out for this, to
  those servers on port 443. They carry a mark that only programs running as
  root can set; a program without it gets nothing out, one of root's neither.
  No other DNS gets out.
- It asks at once, then after 15, 30, 60 and 120 seconds, then every 5
  minutes, and at once again when the computer is on another network.
- A server whose certificate does not match is not believed.
- It takes only a public address, and only one the connection does not have.
  If the name still has the connection's address, the master is only down and
  nothing changes. An address the connection had is not taken again for ten
  minutes, so that two addresses are not swapped back and forth.
- While it looks, the person reads "looking for the new address of" and the
  master's name at the end of the status line.
- What it found is in the status: `network_master_found`, as `NAME ADDRESS`,
  several separated by commas. If the master's connection has a mark
  (`wireguard.fwmark`), WireGuard's own packets may then go to that address on
  the connection's port, and nothing else does.
- The agent has to put the address into the master's connection. From then on
  it is the master's server as any other, and `network_master_found` is empty.

WireGuard keeps a session for up to 3 minutes after its last handshake, so a
master that moved can take that long, plus the 20 seconds, before it is looked
for. A wrong answer costs time, not safety: the kill switch opens nothing but
WireGuard's packets to it.

## What the agent has to do

- Make one WireGuard connection per master, each with its own listen port or
  none: two connections with the same port cannot be up at once.
- With `nodes` in the file, give every master's connection a mark
  (`wireguard.fwmark`), in every mode. Without one, no node is reached.
- Give the masters' peers persistent keepalive, so that the status can say
  when the master in use has no WireGuard session.
- Write the file whole, by renaming a new file over it, owned by root, mode
  `0600` (`0644` is taken too), and only when something in it changed: every
  write makes the kill switch look at everything again.
- When adding a master, write the file first and bring the connection up
  after; its handshake needs the kill switch to know the server. When
  removing one, bring the connection down first and write the file after.
- After each check of a LAN, write `verified` with all its values read at the
  time of the check, or leave it out if the check failed. Read `link_losses`
  before the check starts, so that a link lost during the check counts:

  ```bash
  cat /sys/class/net/<device>/carrier_down_count \
      /sys/class/net/<device>/lower_*/carrier_down_count 2>/dev/null \
      | awk '{s += $1} END {print s + 0}'
  ```

- Check the LAN again when the card has lost its link, and at regular times
  while a gateway carries the Internet: when a LAN is swapped behind a switch,
  nothing on this computer changes.
- When the status has `network_master_found`, put that address into the
  master's connection as its endpoint ([A master that moved](#a-master-that-moved)).
- Follow the mode: in `own` and `off` bring the masters' connections down,
  and in `full` and `network` up, except behind a trusted gateway
  ([Auto-connect](#auto-connect)). The kill switch does this for a version 1
  file's connection; with version 2 it changes none. The mode is in the
  kill switch's status (`network_mode`, over D-Bus or `kiwi-killswitch
  status`).
