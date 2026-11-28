# On a Kiwi network

A computer that belongs to a [Kiwi Network](https://kiwi-network.eu) gets a
policy from that network: which of the network's modes it may use, which one
it starts in, and whether the person at the computer may change it. The kill
switch enforces that policy. kiwi-server's client agent, which runs as root on
the computer, writes it to one file. Without that file the kill switch behaves
exactly as it does on any other computer.

This page is for people whose computer is on a Kiwi network, and for whoever
writes the file.

## The file

The policy is `/etc/kiwi-killswitch/network.json`. It must be a regular file
owned by root that only root can write (mode `0644`), and it is replaced whole
by a rename, never edited in place. The kill switch only reads it.

```json
{
  "version": 1,
  "network": "home",
  "vpn": "kiwi-home",
  "modes": ["full", "network", "off"],
  "default": "full",
  "locked": false,
  "gateways": [{"name": "home gateway", "ip": "192.168.2.69",
                "macs": ["aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02"]}],
  "dns": ["10.9.0.1"],
  "mesh": ["10.9.0.0/16"],
  "domains": ["home"]
}
```

| field | what it means |
|---|---|
| `version` | The format. This kill switch reads version `1`. |
| `network` | The network's short name, shown in Quick Settings, the app and the status. |
| `vpn` | The network's own NetworkManager connection (WireGuard). It is the protected connection. |
| `modes` | The modes this computer may use, at least one: `full`, `network`, `off`. |
| `default` | The mode the computer starts in. It must be one of `modes`. |
| `locked` | `true` makes this a managed computer: the network's file decides the mode, and the person cannot change it. |
| `gateways` | Machines that already tunnel for the network. On their LAN they stand in for the VPN. Each has a `name`, an `ip` and one or more `macs`. |
| `dns` | The network's resolvers. |
| `mesh` | The network's VPN subnets, the addresses that are reached through the network. |
| `domains` | The network's DNS domains, for example `home` for names like `nas.home`. |

All ten fields are required. A gateway needs at least one MAC address: a
gateway the network vouches for is trusted without you opting in, so the weak
match on the IP address alone, which a trusted node you add by hand may use,
is not offered here. A gateway whose address moves between machines (a
floating address) lists the MAC of every machine it can be on.

## The modes

There are three modes. Where names are looked up follows the mode.

| mode | what the kill switch does | what it does with the network's connection |
|---|---|---|
| `full` | Everything goes through the VPN. The kill switch is fail-closed: traffic leaves only through the network's connection, and every name is looked up at the network's resolvers inside it. If the connection is down, everything is blocked. On the LAN of one of the network's gateways, recognised by its IP address and one of its MAC addresses, that gateway stands in for the connection. | It becomes the default route, the mesh subnets are routed through it, and it connects by itself. |
| `network` | Only the network goes through the VPN. The mesh subnets go through the connection, or through a gateway on its LAN, and are blocked on every other interface, so they cannot leak onto a foreign LAN while the connection is down. Every name is still looked up at the network's resolvers (they carry the network's blocklist), and other resolvers cannot be reached. Everything else uses the local network as usual. | It is never the default route, the mesh subnets are routed through it, and it connects by itself. |
| `off` | The kill switch is off and changes nothing. | It is brought down once, and it no longer connects by itself. |

In `full` and `network` the kill switch also brings the connection up when it
is down, at most every 30 seconds. On the LAN of one of the network's gateways
it does not: the gateway stands in, so the connection is not brought up and
does not connect by itself either (one that is already up stays up). In
`network` mode, lookups are blocked until the connection (or a gateway) is
there.

**`network` is not leak protection.** Traffic outside the network leaves with
your real address. Quick Settings and the app never show it as protected.

A mesh subnet that overlaps a network the computer is already on, for example
a gateway's LAN inside the mesh, is not blocked on the other interfaces: that
would block the LAN itself. The journal says so.

## Picking a mode

In Quick Settings and in the app, the network's name replaces the list of VPN
connections, and the modes it allows are offered there. From a terminal:

```bash
kiwi-killswitch mode            # the network, this computer's mode, the modes it may use
kiwi-killswitch mode network    # switch to network
kiwi-killswitch status          # everything, the network's policy included
```

Turning the switch on picks the mode you were in, or the network's default if
that was `off`. Turning it off picks `off`, if the network allows it.

Your pick is kept across reboots. If the network's file no longer allows it,
the computer moves to the file's `default`, and the journal says why.

While the file is in force, the settings the network decides are refused with
a reason: `vpn`, `mode`, `trusted_node`, `auto_node`, `dns_mode`,
`dns_custom`, `dns_dot` and `dns_search`. They are kept for the time the
computer is no longer on the network.

## A locked computer

With `"locked": true` the computer always uses the file's `default`. In Quick
Settings and the app the modes are shown, marked "Set by your network", and
cannot be changed. Picking another mode, turning the switch off and arming
another connection are refused with the reason.

The settings that would let traffic leave outside the tunnel, or switch the
protection off unattended, are refused as well: `bypass_subnets`,
`allow_lan`, `mgmt_subnets`, `developer_mode`, `deadman_sec`, and `hardening`
set to `standard`. A change to one of them that was staged before the lock
came is dropped at Apply. The auto-disarm timer (deadman) does not turn a
locked computer off.

Root still has a way out: `kiwi-killswitchd --panic` (or `kiwi-killswitch
panic`) removes all protection and sets the network's current policy aside
until the network sends a different one. The file itself is not touched.

## A file that cannot be used

A file with any field the kill switch cannot use is refused as a whole. It is
not half applied. The same goes for a file that is not valid JSON, is larger
than 64 KiB, is a symbolic link, or can be written by a user other than root.

When a file is refused, the last good policy stays in force: the kill switch
never opens up because of a bad file. The reason is in the journal
(`journalctl -u kiwi-killswitchd`), in `network_error` in
`kiwi-killswitch status`, and in a banner in the app. If there never was a good
file, the kill switch behaves as if there were no file.

## When the file goes away

When the network removes the file, the computer is no longer on a Kiwi
network. Your own settings apply again, and the kill switch stays armed or
disarmed as it was, so a computer that was in `full` mode keeps blocking until
you pick a connection or turn it off. The network's connection is left as it
is. Your pick of a mode is forgotten with the file, so a network the computer
joins later starts at its own default.

## What the network's connection needs

The kill switch changes only the connection named in `vpn`, never another
one. For `full` mode to carry all traffic, the WireGuard peer of that
connection has to allow every address (`AllowedIPs = 0.0.0.0/0`); with only the
mesh allowed, WireGuard drops everything else and `full` mode blocks it. The
kill switch does not change a peer's allowed addresses.

If the connection has IPv6 switched off, which is how kiwi-server creates it,
IPv6 mesh subnets get no route. The journal says so.

## Known gaps

- `network` mode steers only this computer. Containers and virtual machines
  that route through it are not forced to the network's resolvers.
- The modes are tested on real hardware with `tests/hw-network.sh` (see
  [RUNBOOK.md](RUNBOOK.md#20-a-kiwi-networks-modes)), but `full` mode carrying
  the Internet through the tunnel has not been seen there yet: the test
  network's master did not forward the test machine's traffic, so that check
  passed on its other allowed outcome, everything blocked.
- The Quick Settings toggle and the app are tested against the real daemon
  (`tests/run.sh ext` and `gui`), but not by eye in a GNOME session on real
  hardware.
