# On a Kiwi network

A computer that belongs to a [Kiwi Network](https://kiwi-network.eu) gets a
policy from that network: which of the network's modes it offers, which one
the computer starts in, and whether the computer is managed (locked). The kill
switch enforces that policy. kiwi-server's client agent, which runs as root on
the computer, writes it to one file. Without that file the kill switch behaves
exactly as it does on any other computer.

**The file adds the network's modes. It never takes away the person's own VPN,
trusted nodes or DNS settings**, unless the network locks the computer. On
every computer that is not locked, the person can still protect any of their
own connections with their own settings, exactly as without a network: that is
the mode `own`. Only a locked computer is limited to the network's modes.

This page is for people whose computer is on a Kiwi network, and for whoever
writes the file.

## The file

The policy is `/etc/kiwi-killswitch/network.json`. It must be a regular file
owned by root that only root can write, and it is replaced whole by a rename,
never edited in place. Mode `0600` is best, so that only root can read it too;
`0644` is taken as well. The kill switch only reads it and never changes its
mode.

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
| `version` | The format: `1`, described here, or `2` for a network with several masters ([A network with several masters](network-masters.md)). |
| `network` | The network's short name, shown in Quick Settings, the app and the status. |
| `vpn` | The network's own NetworkManager connection (WireGuard). It is the protected connection. |
| `modes` | The network's modes it offers this computer, at least one: `full`, `network`, `off`. (`own` is never in the file: it is the person's.) |
| `default` | The mode the computer starts in. It must be one of `modes`. |
| `locked` | `true` makes this a managed computer: the network's file decides the mode, and the person can neither change it nor use their own VPN. A version 2 file can leave them the choice between `full` and `network` ([Leaving the choice to the person](#leaving-the-choice-to-the-person)). |
| `gateways` | Machines that already tunnel for the network. On their LAN they stand in for the VPN. Each has a `name`, an IPv4 address `ip` and one or more `macs`. A gateway with an IPv6 address is left out and the rest of the file is used: a gateway's MAC address cannot be checked over IPv6. The status says which gateway was left out. |
| `dns` | The network's resolvers. |
| `mesh` | The network's VPN subnets, the addresses that are reached through the network. |
| `domains` | The network's DNS domains, for example `home` for names like `nas.home`. |

All ten fields are required. A gateway needs at least one MAC address: a
gateway the network vouches for is trusted without you opting in, so the weak
match on the IP address alone, which a trusted node you add by hand may use,
is not offered here. A gateway whose address moves between machines (a
floating address) lists the MAC of every machine it can be on.

## The modes

The network has three modes, and where names are looked up follows the mode.
The person's own `own` comes on top of them.

| mode | what the kill switch does | what it does with the network's connection |
|---|---|---|
| `full` | Everything goes through the VPN. The kill switch is fail-closed: traffic leaves only through the network's connection, and every name is looked up at the network's resolvers inside it. If the connection is down, everything is blocked. On the LAN of one of the network's gateways, recognised by its IP address and one of its MAC addresses, that gateway carries the Internet instead, and the network's own addresses still go through the connection. | It becomes the default route, the mesh subnets are routed through it, and it connects by itself. On a gateway's LAN it is not the default route. |
| `network` | Only the network goes through the VPN. The mesh subnets go through the connection, or through a gateway on its LAN, and are blocked on every other interface, so they cannot leak onto a foreign LAN while the connection is down. Every name is still looked up at the network's resolvers (they carry the network's blocklist), and other resolvers cannot be reached. Everything else uses the local network as usual. | It is never the default route, the mesh subnets are routed through it, and it connects by itself. |
| `own` | The kill switch exactly as without a network: the person's own VPN (any of their connections, OpenVPN or WireGuard), their trusted nodes and their DNS settings. The network's connection, gateways and resolvers are not used. | It is brought down once (unless it is the connection the person picked), and it no longer connects by itself. |
| `off` | The kill switch is off and changes nothing. | It is brought down once, and it no longer connects by itself. |

In `full` and `network` the kill switch also brings the connection up when it
is down, at most every 30 seconds, also on the LAN of one of the network's
gateways. There the gateway carries the Internet, but the network's own
addresses and its name lookups go through the connection, so this computer
keeps its own VPN address. The network decides by that address what a device
may reach (its group), and a gateway sends its LAN's traffic on with its own
address, so through the gateway alone, services limited to some groups, such
as the network's admin pages, refuse this computer. Until the connection is
up, the network's addresses go through the gateway. While the connection is
up but WireGuard has no session on it, name lookups go through the gateway
too, and the status says so ("no WireGuard session on …"). This happens when
a gateway sends its LAN's traffic into its own tunnel, the connection's own
packets included. As soon as the connection has a session, lookups go back
into it. In `network` mode, lookups are blocked until the connection (or a
gateway) is there.

**`network` is not leak protection.** Traffic outside the network leaves with
your real address. Quick Settings and the app never show it as protected.

A LAN can use the same addresses as the mesh, by chance or on purpose. The
mesh stays blocked there: devices on that part of the LAN cannot be reached,
the Internet through its router still works, and the status says so. If you do
need one of those devices, add its address under **Always-Allowed
Destinations** (`bypass_subnets`). Networks this computer makes itself, for
containers and virtual machines, stay reachable.

## Picking a mode

Quick Settings and the app show one list of things to protect, as without a network:
the network itself first ("home (Kiwi network)"), then your own VPN
connections, then Off. When the network is the pick, one switch under it,
"Only the network", chooses between its two modes: off is `full`, on is
`network`. Picking one of your own connections protects it with your own
settings: that is `own`. From a terminal:

```bash
kiwi-killswitch mode            # what is protected now, and every choice
kiwi-killswitch mode full       # the network, everything through it
kiwi-killswitch mode network    # the network, only the network
kiwi-killswitch arm my-vpn      # your own connection my-vpn: mode own
kiwi-killswitch mode off        # off
kiwi-killswitch status          # everything, the network's policy included
```

### Auto-connect

When the network offers it, the menu in Quick Settings has a second switch,
"Auto-connect". With it on, everything goes through the network's local
gateway where there is one, and you reach the LAN there. Everywhere else
everything goes through the VPN. The change happens by itself when you come
or leave. With it off, everything goes through the VPN on that LAN too.

The network's agent moves the connections. The kill switch keeps your choice,
and it lets traffic out on a LAN only when it trusts the gateway there. On a
computer that the network locks, the switch is there only if the network
[leaves the choice to you](#leaving-the-choice-to-the-person).

### Your own settings

Your own settings (`vpn`, `mode`, `trusted_node`, `auto_node`, `auto_connect`,
`dns_mode`, `dns_custom`, `dns_dot`, `dns_search` and the rest) are changed with
`kiwi-killswitch set` and `apply`, or in the app, as always. They are used in
`own`; the network's modes use the network's connection, gateways and
resolvers instead.

Turning the switch on picks the mode you were in, or the network's default if
that was `off`. Turning it off picks `off`: on a computer that is not locked
that is always possible, whether the file lists `off` or not.

Your pick is kept across reboots. If the network's file no longer offers a
network mode you picked, the computer moves to the file's `default`, and the
journal says why. `own` and `off` are never taken away that way.

## Which setting applies where

Every setting of the kill switch, in each case: without a network's file (as
before 0.3.0), in `own`, in the network's `full` and `network` modes, and on a
locked computer (which is in `full` or `network`). "Stored" means the value is
kept and used in `own` and without a network, while the network's own
connection, gateways and resolvers are used in its modes. `tests/run.sh
netsettings` checks every cell of this table.

| setting | without a file, and in `own` | `full` | `network` | locked |
|---|---|---|---|---|
| `vpn` | the connection this kill switch protects | stored; the network's connection is protected | stored; the network's connection carries the network | refused |
| `mode` | `full` (kill switch) or `node` (DNS only) | stored; the network's mode | stored; the network's mode | refused |
| `trusted_node`, `auto_node` | your trusted nodes may stand in for your VPN | stored; the network's gateways stand in | stored; the network's gateways carry the network | refused |
| `auto_connect` | your VPN is off behind your trusted node, on elsewhere | stored; the network's own [Auto-connect](#auto-connect) counts | stored; the network's own counts | refused |
| `dns_mode`, `dns_custom`, `dns_dot`, `dns_search` | where your lookups go | stored; every name goes to the network's resolvers | stored; every name goes to the network's resolvers | refused |
| `bypass_subnets`, `allow_lan` | reachable around the tunnel, outbound | applies | applies: reachable around the mesh block, never for DNS | refused; a value set before is kept, but not used |
| `mgmt_subnets` | reachable both ways, kept off the tunnel | applies | applies: outbound around the mesh block, and the routing rule, less the network's own ranges | applies, but only as a way in: private networks only, and this computer can answer them but not connect to them |
| `allow_in_ports`, `strict_input` | what may come in | applies | nothing inbound is filtered in this mode | applies |
| `hardening` | standard, strict (forwarded traffic), paranoid (the network card) | applies | `strict` gives forwarded traffic the same DNS and mesh rules; `paranoid` acts as `strict` | `strict` and `paranoid` apply; `standard` is refused |
| `hardening_confirmed`, `hardening_confirm_sec` | confirming paranoid, and its deadline | applies | nothing to confirm: no paranoid layer | applies |
| `instant_apply` | changes apply at once | applies | applies | applies |
| `developer_mode`, `deadman_sec` | the auto-disarm after arming | applies, also when you pick a mode from Off | applies, also when you pick a mode from Off | refused, and the timer never turns a locked computer off |
| `doh_servers`, `doh_path` | looking up a VPN server's name while everything is blocked | applies, for the network's server | nothing is blocked in this mode | refused: the default servers and path are used |

**Only its networks**, for one of your own connections, is not one of the
settings above but a choice per connection (`kiwi-killswitch split on <name>`,
or the switch under the connection in Quick Settings and in the app). It applies without a
file and in `own`; in `full` and `network` it is kept but not used, because the
network's own connection is in use; on a locked computer it is refused.

## A locked computer

With `"locked": true` the computer always uses the file's `default`. In Quick
Settings and the app only the network's entry is shown, marked "Set by your
network", and nothing can be changed. Picking another mode, `own` included,
turning the switch off and arming another connection are refused with the
reason, and so are the settings of `own`: `vpn`, `mode`, `trusted_node`,
`auto_node`, `auto_connect`, `dns_mode`, `dns_custom`, `dns_dot` and
`dns_search`.

The settings that would let traffic leave outside the tunnel, or switch the
protection off unattended, are refused as well: `bypass_subnets`,
`allow_lan`, `developer_mode`, `deadman_sec`, `hardening` set to
`standard`, and `doh_servers` and `doh_path`, whose lookups leave beside the
tunnel (a locked computer asks the default servers). A change to one of them that was staged before the lock
came is dropped at Apply. A value that was in effect before the lock came is
kept, but not used while the computer is locked: `standard` counts as
`strict`, the DNS-over-HTTPS settings as their defaults, and the others as
empty or off. `kiwi-killswitch config` shows what
is in effect. The auto-disarm timer (deadman) does not turn a locked computer
off.

### Leaving the choice to the person

A version 2 file can say `"choice": true` next to `"locked": true`. The person
then switches between the file's `modes`, which may be only `full` and
`network`: everything through the network, or only the network. `default` is
where the computer starts. Everything else stays locked as described above.
They cannot turn the kill switch off or use their own VPN.

| The network wants | `modes` | `default` | `locked` | `choice` |
|---|---|---|---|---|
| everything through it, always | `["full"]` | `full` | `true` | not needed |
| only the network through it, always | `["network"]` | `network` | `true` | not needed |
| the person to choose | `["full", "network"]` | either | `true` | `true` |

The pick stays through restarts and new files, also when `default` changes.
When the network takes the choice back, the computer uses `default` again at
once. The pick is not forgotten: if the network allows the choice again later,
the computer returns to it. In `full` mode the network's gateways still stand in for the VPN on
their LAN. Leave `gateways` empty only if every computer must always leave
through the master.

A kill switch older than 0.5.0 ignores `choice` and keeps the computer on
`default`.

### Without admin rights

On a computer that is not locked, only members of the admin group can see and
use the kill switch. On a locked one, everyone who uses the computer can see
whether and how it is protected, in Quick Settings, in the app and with
`kiwi-killswitch status`, and can switch between `full` and `network` where the
file leaves that to them. They do not see the network's gateways, resolvers or
address ranges, and every setting stays with the admin group. After a switch
they have to wait two seconds for the next one.

### Getting in and out

To administer a locked computer over SSH from the LAN, allow it: put the LAN
under **Management Networks** (`mgmt_subnets`), and keep the port under
**Inbound Ports to Keep Open** (`allow_in_ports`, 22 by default). Both can be
set while the computer is locked. There they only let you in: the computer
answers connections from those networks on those ports and opens none to them,
and only private networks are accepted. Through the network's own connection
you can always reach it on those ports.

Root still has a way out: `kiwi-killswitchd --panic` (or `kiwi-killswitch
panic`) removes all protection and sets the network's current policy aside
until the network sends a different one. The file itself is not touched.
An administrator turns the network's protection back on with
`kiwi-killswitch arm`, or with the switch on the app's status card, which can
be used for this and nothing else.

## A file that cannot be used

A file with any field the kill switch cannot use is refused as a whole. It is
not half applied. The same goes for a file that is not valid JSON, is larger
than 256 KiB, is a symbolic link, or can be written by a user other than root.

When a file is refused, the last good policy stays in force: the kill switch
never opens up because of a bad file. The reason is in the journal
(`journalctl -u kiwi-killswitchd`), in `network_error` in
`kiwi-killswitch status`, and in a banner in the app.

If there never was a good file, on a new computer for example, the kill switch
closes the computer, from the start of the boot on. Only this gets out:

- WireGuard's own packets, known by the mark (`wireguard.fwmark`) of the
  WireGuard connections NetworkManager has, and everything that goes into those
  connections. So the VPN comes up, and the network can send a good file
  through it. It is used at once, without a restart.
- DHCP, and what IPv6 needs to find its neighbours and routers.
- Connections from your management networks (`mgmt_subnets`) to the inbound
  ports in `allow_in_ports`, and their answers. Only management networks in
  private ranges count, and nothing on this computer can open a connection to
  them. So an administrator can still log in over SSH from there, when SSH's
  port is among the inbound ports.

No address in the refused file is used for this. The file's `default` decides
only one thing: when it can be read and says `off`, the kill switch stays off.
On a computer whose file says `"locked": false`, you can turn the kill switch
off as usual. Otherwise only root can, with `kiwi-killswitch panic`, until the
network sends another file. If you already protect a connection of your own,
its rules stay in force instead.

Until then, on a computer whose file does not say `"locked": false`, the
settings a locked computer's network decides are refused too, and the message
names the way out: your own VPN, the mode, DNS, trusted nodes, the split
tunnel, `bypass_subnets`, `allow_lan`, the auto-disarm, and `hardening`
`standard`. A file that says `"locked": false` refuses no setting.

The status says `network_held = true` while the computer is held this way. The
settings app then shows it like a locked computer: the switch on the status
card and the settings above cannot be changed, and the card names the way out,
`kiwi-killswitch panic` as root. The Quick Settings menu says the same, and its
switch does not try to turn the kill switch off.

`kiwi-killswitch status` ends with exit code 3 while the network's file is
refused. `network_refused` says what that means at the moment: `closed` when
nothing gets out beside the VPN or a trusted gateway, `open` when it does
because the mode is `off` or `network`. Without a refused file it is empty.

## When the file goes away

When the network removes the file, the computer is no longer on a Kiwi
network. Your own settings apply again, and the kill switch stays armed or
disarmed as it was, so a computer that was in `full` mode keeps blocking until
you pick a connection or turn it off. The status shows your own connection at
once. The network's connection is left as it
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
- A Wi-Fi with a sign-in page, in a hotel or on a train, cannot be used
  directly on a computer the network locks, and the kill switch makes no
  exception for it. In `full` nothing but the VPN gets out. In `network` mode
  the web is open, but no name can be looked up while the VPN is down, so the
  sign-in page does not load either. The way around it is a phone: the phone
  joins the Wi-Fi and signs in on its page, then shares that connection with
  the computer by USB tethering. The computer needs no sign-in page then, and
  its VPN comes up through the phone. An Android phone can share its Wi-Fi
  over USB; an iPhone shares only its mobile data, which works too. This has
  not been tried with the kill switch yet. The last resort is an
  administrator's `kiwi-killswitch panic`; after signing in,
  `kiwi-killswitch arm` turns the network's protection back on.
- The modes are tested on real hardware with `tests/hw-network.sh` (see
  [Verify that it is leak-proof](verify.md#20-a-kiwi-networks-modes)), but
  `full` mode carrying the Internet through the tunnel has not been seen there
  yet: the test network's master did not forward the test machine's traffic, so
  that check passed on its other allowed outcome, everything blocked.
- The Quick Settings toggle and the app are tested against the real daemon
  (`tests/run.sh ext` and `gui`), but not by eye in a GNOME session on real
  hardware.
