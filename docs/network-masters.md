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
               "activation": "/org/freedesktop/NetworkManager/ActiveConnection/7"}
}
```

| field | what it means |
|---|---|
| `version` | `2`. |
| `network`, `modes`, `default`, `locked` | As in version 1. |
| `masters` | 1 to 8 masters. Each has a `name`, its connection `vpn` (WireGuard), its VPN ranges `mesh` (at least one), its resolvers `dns`, which must lie in its own ranges, and its DNS `domains`. No two masters may share a name, a connection, a range or a domain. |
| `prefer` | The master whose resolvers get every name while no master is the default route: on a gateway's LAN, and in `network` mode. Optional; the first master when it is left out. |
| `gateways` | As in version 1, plus an optional `check`: up to 4 `address:port` (TCP) where the agent checks that this LAN is the network's own. |
| `verified` | Optional. The agent's record that it checked a gateway: the gateway's `name`, the network card (`device`) and that card's NetworkManager activation (`nmcli -g GENERAL.CON-PATH device show <device>`). |

A master's server addresses are read from its connection, as in version 1.

## Which master carries traffic

The master whose connection the kernel's default route uses. The status
names it: `network_exit` is the master's name (or a gateway's name on its
LAN), and `network_vpn` is its connection. `network_masters` lists all of
them.

- Every name is looked up at that master's resolvers, inside its connection.
  Each other master's `domains` go to that master's own resolvers, inside
  its own connection.
- When the agent switches masters, the kill switch follows within about a
  second, for name lookups and the status. Its firewall rules stay as they
  are.
- If no master is the default route, `full` blocks everything except the
  masters' own ranges, which still go through their connections, as version 1
  does while the network's connection does not carry everything yet.

## Recognising home

A gateway's address and MAC address can be copied by any LAN. With version
2 a gateway stands in for the masters only when all of these hold:

1. it answers at its address with one of its MAC addresses, as in version 1;
2. `verified` names it, on the network card it answers on;
3. that card is still in the activation `verified` records.

Unplugging the cable, reconnecting, resuming from sleep or joining other
Wi-Fi gives the card a new activation. From that moment the gateway is not
trusted, before the agent has written anything. Until the agent has checked
the LAN again and written a new record, `full` goes through the masters, or
blocks.

The agent's check needs to reach the LAN while the kill switch is armed. For
each gateway that answers with one of its MAC addresses but is not verified,
the kill switch allows exactly the gateway's `check` addresses and ports:
TCP, for processes running as root, out of that card only. Nothing else on
the LAN is opened for it.

## What the agent has to do

- Make one WireGuard connection per master, each with its own listen port or
  none: two connections with the same port cannot be up at once.
- Give the masters' peers persistent keepalive, so that the status can say
  when the master in use has no WireGuard session.
- Write the file whole, by renaming a new file over it, owned by root, mode
  `0644`, and only when something in it changed: every write makes the kill
  switch look at everything again.
- When adding a master, write the file first and bring the connection up
  after; its handshake needs the kill switch to know the server. When
  removing one, bring the connection down first and write the file after.
- After each check of a LAN, write `verified`, or leave it out if the check
  failed.
- Follow the mode: in `own` and `off` bring the masters' connections down,
  and in `full` and `network` up. The kill switch does this for a version 1
  file's connection; with version 2 it changes none. The mode is in the
  kill switch's status (`network_mode`, over D-Bus or `kiwi-killswitch
  status`).
