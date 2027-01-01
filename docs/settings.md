# Settings

This page lists every setting of the kill switch: the row in the app, the key
for `kiwi-killswitch set`, the default, and what it does. It is for
administrators who set the kill switch up for a computer.

You change a setting in the app, on the pages behind the front page, or with
`kiwi-killswitch set <key> <value>`. Either way the change is staged until you
apply it ([Staged settings](usage.md#staged-settings)). The daemon keeps the
settings in `/etc/kiwi-killswitch/config.json`; `kiwi-killswitch config`
shows the ones in effect.

How values are written:

- A **switch** takes `1` or `0`; `true`, `yes` and `on` or `false`, `no` and
  `off` work too.
- A **list** is separated by spaces or commas. Networks are written in CIDR
  notation, for example `192.168.1.0/24`.
- A value the daemon cannot use is refused when you set it, with the reason.

On a computer in a Kiwi network, some settings are not used in the network's
modes, and a locked computer refuses some of them:
[Which setting applies where](network.md#which-setting-applies-where).

## The protected connection

| Row in the app | Key | Default | What it does |
|---|---|---|---|
| the list "Protected Connection" on the front page | `vpn` | empty | The name of the NetworkManager connection the kill switch protects. Up to 128 characters; it must not start with `-`. `kiwi-killswitch vpn <name>` stages it, and `arm <name>` sets it at once. |

## DNS

Programs send their DNS lookups to the local resolver of systemd-resolved.
These settings decide where that resolver sends them. Every other lookup is
dropped by a firewall rule.

| Row in the app | Key | Default | What it does |
|---|---|---|---|
| Send Lookups | `dns_mode` | `tunnel` | `tunnel` ("Through the VPN"): lookups go through the tunnel to the resolver the VPN provides. `system` ("The network's own"): on the network of a trusted kiwi-node, lookups go to the node's resolver; on any other network they go to the VPN's resolver while the tunnel is up, and are blocked while it is down. `custom` ("A resolver I choose"): lookups go to the resolver in `dns_custom`. |
| Resolver Address | `dns_custom` | empty | The IP address of the resolver for `custom`. While the tunnel is down, it is reached outside the tunnel ([Known limits](limits.md#known-limits)). |
| DNS-over-TLS | `dns_dot` | `0` | Encrypts the lookups with DNS-over-TLS. Turn it on for a public resolver; leave it off for a resolver you run yourself on a trusted path. |
| Routing Domains | `dns_search` | empty | Extra routing domains. For example, `~kiwi` sends lookups of `*.kiwi` names to the chosen resolver, so internal names resolve the same at home and away. |

## Mode and trusted node

A **trusted kiwi-node** is a gateway on a LAN that already sends your traffic
through a tunnel. On its own network it can stand in for the VPN. It is
recognised by its IP address and its MAC address together, and it is only
used when you choose it here.

| Row in the app | Key | Default | What it does |
|---|---|---|---|
| Mode | `mode` | `full` | `full` is the kill switch: nothing leaves except through the protected connection. `node` ("Node access") only forces DNS lookups to the trusted kiwi-node's **Resolver on This Node** and leaves the Internet open. With no resolver set for the node, away from the node, or while the VPN carries the traffic, lookups go where the DNS settings send them; where that is nowhere, they are blocked and the status says so. `node` is not leak protection, and the app and the toggle say so. |
| Satisfied by This Node | `trusted_node` | empty | The name of the trusted kiwi-node that may stand in for the VPN. With none, and **Accept Any Trusted Node** off, the VPN is always required. |
| Accept Any Trusted Node | `auto_node` | `0` | Any trusted kiwi-node that is the gateway may stand in for the VPN. It overrides `trusted_node`. |
| Auto-connect | `auto_connect` | `0` | The kill switch turns the protected connection off behind a trusted node, and on everywhere else ([Auto-connect](usage.md#auto-connect)). |

The nodes themselves are a list, not a setting. You add, change and remove
them on the app's page **kiwi-nodes** (the + button), with four fields:
**Name** (up to 64 characters), **Gateway IP**, **Gateway MAC** and
**Resolver on This Node** (an IP address, optional). A node without a MAC
address is matched on its IP address alone, which is weaker: any network can
then impersonate it. Changes to nodes take effect at once.
A node keeps its name: to rename one, add it under the new name and remove
the old one. `kiwi-killswitch nodes` lists them. Up to 64 can be saved.

## Reachable while armed

Every entry here is a hole in the kill switch, so keep the lists short. A
list takes up to 256 entries, the inbound ports up to 128.
[Virtual machines, containers and a shared connection](usage.md#virtual-machines-containers-and-a-shared-connection) compares the three subnet
settings.

| Row in the app | Key | Default | What it does |
|---|---|---|---|
| Allow the Local Network | `allow_lan` | `0` | Allows outgoing traffic to the subnets your network cards are on, such as printers and a NAS. Only private ranges count: `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16` and `169.254.0.0/16`, and for IPv6 `fc00::/7` and `fe80::/10`. A part of the LAN that uses the addresses of your VPN's networks is left out. |
| Always-Allowed Destinations | `bypass_subnets` | empty | Networks this computer may reach outside the tunnel. Outgoing only: replies come back, but nothing on these networks can open a connection to the computer. |
| Inbound Ports to Keep Open | `allow_in_ports` | `22` | TCP ports that accept incoming connections on every interface while the kill switch is armed. Port numbers from 1 to 65535. |
| Management Networks | `mgmt_subnets` | empty | Networks that may open connections to this computer, and that it may reach. Their traffic is kept off the tunnel: the kill switch adds a route and a policy rule (priority 90) so that it uses the physical uplink. A network wider than the LAN the computer is on gets them too. No route is added, and one added before is removed, where the routing table already sends that same network into a tunnel at metric 90 or higher: someone routes it there on purpose. Put the network you administer from over SSH here, and the subnet of a virtual machine behind NAT. |
| Also Restrict Inbound Replies | `strict_input` | `0` | Accepts replies to this computer's connections only on the exit interface, and from the few places the kill switch lets traffic go around it: the VPN's own server, the network's nodes, a resolver outside the tunnel, and the bypass subnets. A reply to anything else, such as a connection opened before arming, stays out. The same holds while the tunnel is down, so the VPN can still come up. This is tighter, but it raises the risk of cutting a remote session. Leave it off on a machine you administer over the network. |

## Hardening

| Row in the app | Key | Default | What it does |
|---|---|---|---|
| Level | `hardening` | `strict` | How deep the kill switch filters: `standard`, `strict` or `paranoid`. [Hardening levels](security.md#hardening-levels) explains what each level adds and costs. |
| Seconds to Confirm Paranoid | `hardening_confirm_sec` | `90` | The first apply of `paranoid` is provisional. Confirm it within this many seconds (15 to 3600), with Confirm in the app's banner or `kiwi-killswitch confirm`, or the kill switch goes back to `strict` by itself. |
| (Confirm in the banner) | `hardening_confirmed` | `0` | Whether `paranoid` has been confirmed. Confirming sets it; changing to `paranoid` from another level clears it again. |

## Advanced

### Staging

| Row in the app | Key | Default | What it does |
|---|---|---|---|
| Apply Changes Immediately | `instant_apply` | `0` | Skips staging: every change applies at once. You lose the guarantee that a change of setup lands as one transaction. |

### Endpoint lookup

A VPN's server can be given as a name instead of an IP address. While the
kill switch is armed, the system resolver is blocked, so the daemon looks the
name up itself, over HTTPS to the servers below
([How it handles a server given as a name](security.md#a-vpn-server-given-as-a-name)).

| Row in the app | Key | Default | What it does |
|---|---|---|---|
| DNS-over-HTTPS Servers | `doh_servers` | `1.1.1.1 9.9.9.9` | The DNS-over-HTTPS servers, as IP addresses. A hostname would need a lookup first, which is the problem this solves. Each address may be followed by `#name`, the name its certificate is checked against. |
| Query Path | `doh_path` | `/dns-query` | The path of the query on those servers. |

### Developer mode

These are recovery aids for a machine you can only reach over the network.
They can switch your protection off, so the app hides them until you turn on
developer mode.

| Row in the app | Key | Default | What it does |
|---|---|---|---|
| Show Recovery Aids | `developer_mode` | `0` | Shows the auto-disarm timer in the app. The timer only works while this is on. |
| Seconds Before Auto-Disarm | `deadman_sec` | `0` | The auto-disarm timer, 0 to 86400 seconds; `0` turns it off, and less than 30 counts as 30. |

**Warning.** With the auto-disarm timer on, the kill switch **disarms itself**
after arming unless you run `kiwi-killswitch confirm` within that time. It
exists so that a wrong rule on a remote machine cannot leave you locked out,
and it means the machine stops protecting you, unattended. The timer starts
when you arm, and on a Kiwi network when you pick a mode from Off; Apply does
not start it. It is kept in the daemon's memory, so a restart of the daemon
cancels it. On a computer that its Kiwi network locks, it never turns the
kill switch off.
