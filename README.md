# kiwi-killswitch

kiwi-killswitch is a VPN kill switch for GNOME desktops on Fedora Atomic
(Silverblue, Bluefin). A kill switch blocks all network traffic that does not
go through your VPN, so that a dropped VPN connection, a reboot or a change
of network never sends your traffic out with your real address. This one is
*fail-closed*: when something fails, traffic is blocked, not let through.

It protects one VPN connection at a time, WireGuard or OpenVPN. It does not
connect the VPN for you: you connect in GNOME Settings, and the kill switch
builds its firewall around the connection that is really up. A root daemon,
`kiwi-killswitchd`, is the only part that changes the firewall. A Quick
Settings toggle, a GTK 4 app and a command-line tool send it requests over
the D-Bus system bus, and members of the admin group are never asked for a
password.

It is part of the Kiwi desktop, and on a computer in a
[Kiwi Network](https://kiwi-network.eu) it follows the network's policy.

- Latest release: **v0.4.5**, in the [Kiwi catalog](https://github.com/derlocke-ng/kiwi-catalog)
- Tested on real hardware on Bluefin 44; other systems are not tested yet
- License: GPL-3.0-or-later

> [!NOTE]
> Made with the help of AI (Anthropic's Claude, GitHub Copilot) and tested before every release.
> Mistakes can still happen: please [tell us](https://github.com/derlocke-ng/kiwi-killswitch/issues).

## What it does

- It blocks everything but the protected tunnel, in and out, IPv4 and IPv6.
  A new interface, such as USB tethering, is blocked too.
- With `strict` hardening, the default, it also blocks traffic the computer
  forwards for containers, virtual machines and Waydroid.
- It keeps DNS lookups inside the tunnel, or sends them to a resolver you
  choose.
- It stays in force across reboots: a boot unit loads a block before the
  network starts.
- A trusted kiwi-node, a gateway that already tunnels your traffic, can stand
  in for the VPN on its own network, if you choose it.

[Security](docs/security.md) explains how, and [Limits](docs/limits.md) says
where it stops.

## Install

```bash
kiwi install kiwi-killswitch   # both halves, with kiwi-updater
```

Or from a checkout:

```bash
git clone https://github.com/derlocke-ng/kiwi-killswitch.git
cd kiwi-killswitch
sudo ./install.sh install     # root daemon, CLI, D-Bus policy, systemd units
./install.sh install          # Quick Settings toggle and settings app
```

It needs `nftables`, `iproute`, `NetworkManager`, `python3` and PyGObject.
Your user must be in the admin group (`wheel`, or `sudo` on Debian and
Ubuntu). Log out and log in again so that GNOME loads the toggle.
[Install](docs/install.md) has the details and how to uninstall.

## Quick start

Connect your VPN in GNOME Settings. Then open **Kill Switch** in Quick
Settings and click the connection to protect, or from a terminal:

```bash
kiwi-killswitch list           # your VPN connections
kiwi-killswitch arm my-vpn     # protect my-vpn
kiwi-killswitch status         # what is enforced right now
```

Arming cuts SSH sessions from networks you have not allowed: read
[Before you arm on a machine you reach over SSH](docs/usage.md#before-you-arm-on-a-machine-you-reach-over-ssh)
first. If you are locked out, `kiwi-killswitch disarm` works from a text
console ([Recovery](docs/recovery.md)).

## Documentation

| Page | What it covers |
|---|---|
| [Install](docs/install.md) | supported systems, what it needs, where files go, uninstall |
| [Using the kill switch](docs/usage.md) | protecting a connection, staged settings, split VPNs, SSH, virtual machines |
| [The settings app](docs/app.md) | the app's pages |
| [Commands and status](docs/commands.md) | every command and status field |
| [Settings](docs/settings.md) | every setting and its default |
| [On a Kiwi network](docs/network.md) | a Kiwi network's policy and modes |
| [Recovery](docs/recovery.md) | getting the network back |
| [Security](docs/security.md) | how it blocks, and what happens when something fails |
| [Limits](docs/limits.md) | other firewalls, known limits, what is not tested yet |
| [Verify that it is leak-proof](docs/verify.md) | the checks, with the correct answers |
| [Development](docs/development.md) | tests, releases, the design |

The same pages are on [kiwi-network.eu](https://kiwi-network.eu/docs/desktop/kiwi-killswitch/).

## License

GPL-3.0-or-later; see [LICENSE](LICENSE).
