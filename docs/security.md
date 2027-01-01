# Security

This page is for administrators and security staff who need to know what the
kill switch protects against, and how. It describes the current release.
[Limits](limits.md) says where it stops, and
[Verify that it is leak-proof](verify.md) shows how to check each point on a
machine.

## One part changes the firewall

```
┌─ your session (unprivileged) ─────────────┐   ┌─ root ──────────────────────┐
│  GNOME Quick Settings toggle              │   │  kiwi-killswitchd           │
│  kiwi-killswitch-settings (GTK4)          │──▶│   nftables  (inet + netdev) │
│  kiwi-killswitch (CLI)                    │   │   systemd-resolved steering │
└───────────────────────────────────────────┘   │   NM + kernel event watcher │
             D-Bus system bus, admin group      └─────────────────────────────┘
```

A GNOME Shell extension runs without root rights, so it cannot change the
firewall, and it must not be able to. The daemon `kiwi-killswitchd` runs as
root and is the only part that changes the firewall. It also steers
systemd-resolved and watches NetworkManager and the kernel for changes. The
Quick Settings toggle, the settings app and the command-line tool only send
it requests over the D-Bus system bus.

## How it blocks

The kill switch is **fail-closed**: everything is blocked unless a rule allows
it, so when something fails, traffic is blocked and not let through.

- The firewall is an nftables table, `inet kiwi_ks`, with `policy drop` on
  outgoing, incoming and forwarded traffic, for IPv4 and IPv6. Traffic leaves
  only through the protected tunnel. If the VPN drops, if you reboot, or if
  you change from Wi-Fi to tethering, everything stays blocked until a
  permitted way out is back.
- A new set of rules replaces the old one in one atomic transaction, both
  tables together. There is no moment without rules in between.
- **New interfaces are blocked too.** If you plug in USB tethering or turn on
  Wi-Fi while the kill switch is armed, the new interface is blocked by
  default, not allowed because no rule mentions it.
- The VPN's exit must be a tunnel. The daemon recognises a tunnel by what the
  kernel reports about the interface (WireGuard, tun and tap devices, the
  kernel's own tunnel types), never by its name. A network card, a bridge or
  a bond is never taken for a tunnel. Only on the network of a trusted
  kiwi-node is the LAN interface the exit instead.
- The daemon watches NetworkManager and the kernel's link events, and reacts
  within 5 seconds. When its rules are deleted, the kernel says so and the
  daemon loads them again at once. Every 15 seconds it checks this again, and
  that the network has not changed without an event, and every 5 minutes
  it works everything out again from the start.

While the kill switch is armed, the computer accepts incoming traffic on the
exit interface (the tunnel, or the LAN of a trusted kiwi-node), TCP
connections on the ports in `allow_in_ports` (by default `22`) on every
interface, and connections from the networks in `mgmt_subnets`
([Settings](settings.md#reachable-while-armed)).

## Hardening levels

Each level adds a layer that the one below cannot see. `strict` is the
default.

| Level | What it adds | What it costs |
|---|---|---|
| `standard` | It filters what this computer sends and receives. It is the least likely to break anything. | Containers, virtual machines and Waydroid can still reach the Internet when the computer itself is blocked. |
| `strict` | It also filters **forwarded** traffic. Containers, virtual machines and Waydroid send their traffic through the host, and forwarded packets never pass the output filter, so this closes that hole. | A container is offline whenever the tunnel is down, instead of using the normal connection. |
| `paranoid` | It adds a filter on each physical network card (a `netdev` egress chain in the table `netdev kiwi_ks_egress`). This is the only layer that sees traffic from raw sockets, which bypass the IP stack. | One wrong allow-rule takes the computer fully offline. |

**`paranoid` is provisional on its first apply.** Because one wrong rule can
take the computer offline, it goes back to `strict` by itself unless you
confirm it within `hardening_confirm_sec` seconds (90 by default). Changing to
`paranoid` again asks for a new confirmation, even for a setup confirmed
before. Avoid `paranoid` with bridged virtual machines
([Virtual machines, containers and a shared connection](usage.md#virtual-machines-containers-and-a-shared-connection)).

## DNS

DNS lookups cannot bypass the tunnel. The kill switch sets systemd-resolved's
settings per network link: the link it chose sends every lookup, and every
other link is told not to. As a second safeguard, a firewall rule (the "dns
backstop") drops every other DNS lookup. You choose where lookups go with
`dns_mode` ([Settings](settings.md#dns)). The resolver of the network you are
on is only used on the network of a trusted kiwi-node, because an untrusted
router's resolver can watch every name you look up.

## A VPN server given as a name

A VPN whose server is given as a hostname never gets that name into the
ruleset. The daemon looks the name up itself over DNS-over-HTTPS: it connects
to a fixed IP address from `doh_servers` and verifies the server's
certificate. It allows every address in the answer, so a name with several
addresses works, and it keeps every answer on disk, so the daemon has the
addresses when it starts, before the network can be used. It asks about one
name at most every 120 seconds. The VPN client still has to look up the name
too: see [Known limits](limits.md#known-limits).

## Only one VPN

Only the server of the protected connection can be reached. Any other tunnel
you start cannot connect, and the status names it under `conflicts`. The kill
switch never brings your connections down to enforce this; the firewall alone
does it. The one time it switches a connection is
[Auto-connect](usage.md#auto-connect), when you turned that on, and only the
connection it protects.

## When a ruleset is refused

Bad input cannot take the firewall down:

- Every value is checked when you set it, and again when it is written into a
  ruleset.
- If the kernel refuses a ruleset anyway, the daemon loads a **hard block**
  that only keeps the management networks reachable. Below that is a
  **lockdown** that allows only loopback and DHCP and is built from no setting
  at all, so no setting can break it.
- DNS steering and management routes are set after the ruleset is loaded. If
  one of them fails, that is logged and the ruleset stays.
- If `/etc/kiwi-killswitch/config.json` exists but cannot be read, the daemon
  uses the last good copy, `config.json.bak`. If there is none, the computer
  is treated as armed with nothing allowed, until you disarm it. On a computer
  with a Kiwi network's file, the network's rules still apply, with your own
  settings at their defaults, and the status says which.

## After a reboot

The rules stay in force after a reboot, after you log out and log in, and
after NetworkManager restarts. The boot unit `kiwi-killswitch-boot.service`
runs before NetworkManager starts: if the kill switch was armed, or a Kiwi
network's mode asks for protection, it loads the hard block before any
network comes up. The daemon then replaces it with the real ruleset. Anything
the daemon changes on the system (DNS settings, management routes) is
recorded on disk, so it can be undone after a restart.

## Trusted kiwi-nodes

A trusted kiwi-node is only used when you choose it
([Settings](settings.md#mode-and-trusted-node)); the kill switch never decides
by itself that a gateway is trusted. It is matched on its IP address **and**
its MAC address. The MAC binding protects against a hostile network that
hands out your router's IP address. It does not stop an attacker who is
already on your LAN and forges the MAC address. That is a deliberate
trade-off.

A trusted gateway is the way out, not its whole LAN. Traffic leaves through
that network card only when the gateway is its next hop, or when it goes to a
device in the LAN's private address range. A route through another router on the
same LAN is blocked. IPv6 works when the gateway is the IPv6 router as well:
the kill switch compares the MAC address of each IPv6 router on that card with
the gateway's, and lets IPv6 out only through a router that has the same one.
Any other IPv6 router stays blocked.

The trust ends with the connection it was given on. The moment the network
card loses its link or its IPv4 address, the daemon removes the gateway's
rules, and nothing leaves through that card. About a second later it looks at
the network again, and the gateway's rules return only if the gateway is
recognised there. The same happens when the program that reports these changes
(`ip monitor`) stops.

## A kiwi-hotspot

[kiwi-hotspot](https://github.com/derlocke-ng/kiwi-hotspot) makes this
computer a Wi-Fi access point whose devices go out through a kiwi-proxy exit.
With kiwi-hotspot 0.1.5 or later, the kill switch lets three things through
while the hotspot runs: DHCP on the access point, forwarding between the
access point and the hotspot's tunnel device, and with `paranoid` what the
access point's card sends to its devices. Nothing else is let through, and
the devices still leave only through their kiwi-proxy exit.

The kill switch reads this from `/run/kiwi-hotspot/firewall.json`, and only
believes it if root wrote it, the tunnel is a tun device, the access point is
a Wi-Fi card that carries none of this computer's own traffic, and the
hotspot's network is a private one. With real Wi-Fi this is not tested yet;
the automated tests cover it.

## Control without a password

Members of the admin group control the kill switch without a password. This
works through the D-Bus policy
[`eu.kiwinetwork.KillSwitch.conf`](https://github.com/derlocke-ng/kiwi-killswitch/blob/main/data/dbus/eu.kiwinetwork.KillSwitch.conf),
not through a pkexec rule or sudoers. The group is `wheel`, or `sudo` on
Debian and Ubuntu, filled in when you install. The daemon offers a fixed set
of checked methods, never "run this as root". Do not loosen the policy.

Everyone else can call exactly three methods. `GetNetworkStatus` tells whether
and how the computer is protected, without the network's gateways, resolvers
and address ranges. `ChooseMode` switches between a Kiwi network's modes `full`
and `network`, and `ChooseAutoConnect` turns
[Auto-connect](network.md#auto-connect) on and off. The daemon answers them
only on a computer that its network locks, and the last two only when the
network's file leaves the choice to the person
([Without admin rights](network.md#without-admin-rights)). None can turn the
kill switch off or change a setting. Where the choice is allowed, any
program on that computer can make it too: leave `choice` out when everything
must go through the network.

It also means that any program running as a member of that group can turn the
kill switch off without asking. That is the price of never being asked for a
password.
