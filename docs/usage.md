# Using the kill switch

You control the kill switch in three places: the **Kill Switch** toggle in
GNOME Quick Settings, the app **Kiwi Kill Switch**, and the command
`kiwi-killswitch`. All three only send requests to the daemon, which checks
each request and changes the firewall, so what you do in one shows in the
others. This page is for everyone who uses the kill switch.
[Commands and status](commands.md) lists every command for a terminal or a
script.

Two words are used throughout. To **arm** the kill switch is to switch it on:
from then on, traffic leaves the computer only through the protected
connection. The **protected connection** is the one VPN connection,
WireGuard or OpenVPN, that the kill switch lets traffic through. It is a
connection you set up in NetworkManager (GNOME Settings, Network, VPN).

## Protect a VPN connection

1. Connect your VPN in GNOME Settings as usual. The kill switch never
   connects or disconnects your own connections.
2. Open Quick Settings and open the menu of **Kill Switch**. It lists your VPN
   connections; a ✓ marks the ones that are connected now.
3. Click the connection to protect. The kill switch arms for it at once.

The **Kill Switch** toggle itself turns the kill switch on and off.
**Settings…** in the menu opens the app, whose front page has the same list
([The settings app](app.md)).

From a terminal:

```bash
kiwi-killswitch list           # the VPN connections NetworkManager knows
kiwi-killswitch arm my-vpn     # protect my-vpn, and arm
kiwi-killswitch status         # what is enforced right now
kiwi-killswitch disarm         # remove all rules and restore normal networking
```

`arm` reports what is really enforced. If the kill switch is armed but no
firewall is loaded, it prints `ARMED BUT NOT PROTECTED` and exits with status
1, so that a script can tell. The command needs no network, so it also works
from a text console when everything is blocked.

On a computer in a Kiwi network, the list also has the network itself, and
the network may lock the computer to its own connection: see
[On a Kiwi network](network.md).

## What the toggle says

The line under **Kill Switch** in Quick Settings says what is enforced now:

| Line | What it means |
|---|---|
| Protected, or the daemon's detail such as `protected via wg0` | Traffic leaves only through the protected connection, or through a trusted kiwi-node on its own network. |
| protected via *wg0* — but *your connection* has no WireGuard session (its server is not answering), so nothing gets through | Nothing leaks, but nothing gets out either: the WireGuard connection is up and its server does not answer. NetworkManager still shows it as connected. Check the server, or the network you are on; on a computer with two network cards, see [Two network cards](limits.md#two-network-cards). The line goes back to the plain detail within about half a minute of the server answering again. |
| Blocking everything | The kill switch is armed, but there is no permitted way out, for example because the VPN is down. Everything is blocked. |
| NOT PROTECTED | The kill switch is armed, but no firewall is loaded, so traffic is not filtered. A notification says so and names `journalctl -u kiwi-killswitchd`. When the rules were deleted, the daemon loads them again at once; otherwise it tries again at its next check, at most 15 seconds later. |
| DNS only — not protected | The mode is `node`: only DNS lookups are forced to a trusted kiwi-node, and the Internet is open ([Settings](settings.md#mode-and-trusted-node)). |
| Only *your connection*'s networks — internet direct | **Only its networks** is on for the protected connection (see below). |
| *your connection* carries everything — no kill switch | **Only its networks** is on, but the connection is still set to carry all traffic: everything goes through it, and out directly if it drops. Set the connection to carry only its own networks in GNOME Settings. |
| Only *network* — internet direct | A Kiwi network's mode `network` ([On a Kiwi network](network.md#the-modes)). |
| Off | The kill switch is off. |
| For administrators only | Your account is not in the admin group, and no Kiwi network manages this computer. Only administrators can see and use the kill switch here ([Install](install.md#what-it-needs)). |
| Not running — state unknown | The daemon does not answer, for example while an update restarts it. The rules it last loaded stay as they are, so nobody can say what is blocked. The toggle cannot be switched and the menu offers nothing until the daemon is back; it comes back by itself. |

"· unapplied changes" at the end means that changed settings wait for Apply.

## Staged settings

A changed setting does not take effect at once. It is **staged**: kept aside
until you apply it. In the app, a bar at the bottom of the window says how
many changes are staged; **Apply** puts all of them in effect in one step,
and **Discard** forgets them ([Staged changes](app.md#staged-changes)). From
a terminal, `kiwi-killswitch pending` shows what is staged, `apply` puts it
in effect, and `revert` discards it.

```bash
kiwi-killswitch vpn my-vpn                     # stage which one is protected
kiwi-killswitch set mgmt_subnets 192.168.2.0/24
kiwi-killswitch set dns_mode tunnel
kiwi-killswitch pending                        # what is queued
kiwi-killswitch apply                          # one atomic transaction
```

This lets you change your setup safely. For example, you can change from
"home LAN and a kiwi-node" to "tethering and a VPN" *while you are already on
tethering*, and then apply. The change happens in one atomic transaction, and
the kill switch is never disarmed in between.

Picking a connection in Quick Settings or in the app, `arm <name>`, and the
**Only its networks** switch act at once; they are not staged. To turn
staging off for everything, set `instant_apply` to `1`.

## A VPN that carries only some networks

A work VPN often carries only the company's networks and names, and the rest
of your traffic should go out directly. For such a connection, turn on
**Only its networks**: the switch under it in Quick Settings and in the app,
or `kiwi-killswitch split on <name>`. Then the kill switch does three things:

- It sends the connection's networks only through it. While the connection is
  down, they are blocked, not sent onto the LAN.
- It sends only the connection's DNS domains to its resolver.
- It leaves everything else as it is.

This is not a kill switch, and it is never shown as one. The kill switch reads
which networks and domains the connection carries; it never changes the
connection. You can name them yourself with `kiwi-killswitch split subnets`
and `split domains`. Without the switch, such a VPN is protected as a full
kill switch: everything else is blocked, and the status says so.

## Auto-connect

**Auto-connect**, the switch under your connection in Quick Settings and in the
app under *Trusted Node*, turns your VPN off and on for you:

- Behind a [trusted node](settings.md#mode-and-trusted-node) your VPN goes off.
  The node tunnels for you, so everything goes through it, and you reach the
  LAN there.
- Everywhere else your VPN comes on: on other Wi-Fi, on another cable, on
  mobile data. If it does not come up, it is tried again, at growing intervals.

It is off by default. It works while the kill switch is on, and nothing leaves
outside the node or the VPN while it changes. With two cards in use, such as
Wi-Fi and mobile data, the one your computer sends through decides: the VPN
goes off only when that one leads to the node.

It switches only a VPN connection (WireGuard, OpenVPN and the other VPN types
of NetworkManager). A Wi-Fi or cable connection chosen as protected is never
switched. If you start the VPN by hand behind the node, it stays on until you
come there the next time. Without a trusted node in the kill switch, your VPN is always
on. The connection has to be able to start without asking you for a password:
in GNOME Settings, store it for all users. From a terminal:

```bash
kiwi-killswitch set auto_connect 1
kiwi-killswitch apply
```

On a computer in a Kiwi network, the network has an Auto-connect of its own
([Auto-connect](network.md#auto-connect)).

## Before you arm on a machine you reach over SSH

Arming pins the rule for established connections to the exit interface, so a
session from a subnet that is not in `mgmt_subnets` **will be cut**. That is
correct kill-switch behaviour. Set the network you administer from first:

```bash
kiwi-killswitch set mgmt_subnets 192.168.0.0/16
kiwi-killswitch set allow_in_ports 22
kiwi-killswitch apply
```

[Recovery](recovery.md#before-you-work-on-a-remote-machine) has more ways to
keep a remote machine reachable.

## Virtual machines, containers and a shared connection

A **bridged** virtual machine has its own address on the LAN and never sends
its traffic through the host, so the kill switch does not touch it with
`standard` or `strict` hardening. Avoid `paranoid` for it: that level filters
at the physical network card, which is where the virtual machine's frames
leave, so they would be dropped.

A virtual machine behind **NAT** sends its traffic through the host. `strict`
(the default) forwards that traffic out through the tunnel and blocks it when
the tunnel is down, which is usually what you want. The same goes for system
containers (Podman as root, Docker) and for phones and computers that use this
one's Internet, through a hotspot or a shared connection in GNOME Settings.

They also ask the host itself for something: an address (DHCP) and names (DNS;
containers find each other by name this way). Those requests come *in* to the
host, and the kill switch drops them. Add the guests' subnet to
`mgmt_subnets`, and they reach the host again, for example:

| Guests | Their subnet, unless you changed it |
|---|---|
| virtual machines in GNOME Boxes or virt-manager | `192.168.122.0/24` |
| a hotspot or shared connection from GNOME Settings | `10.42.0.0/24` |
| a Podman network as root | `podman network inspect <name>` shows it |

`bypass_subnets` and `allow_lan` do not help here: they only allow traffic
*out*. A guest's lookups go through the tunnel, or to the resolver the host
itself uses, never to another resolver on those subnets. A person's own containers (Podman without root) need nothing. On a
computer that a Kiwi network locks, `mgmt_subnets` only lets administrators
in, so guests there get no address and no names from the host.

| Setting | Outbound | Inbound | Kept off the tunnel |
|---|---|---|---|
| `allow_lan` | Yes; the subnets are filled in automatically. | No | No |
| `bypass_subnets` | Yes | No | No |
| `mgmt_subnets` | Yes | Yes | Yes |
