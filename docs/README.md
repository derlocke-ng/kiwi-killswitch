# kiwi-killswitch documentation

kiwi-killswitch is a VPN kill switch for GNOME desktops on Fedora Atomic. It
blocks all network traffic that does not go through your VPN, so that a
dropped VPN connection never sends your traffic out with your real address.
It is *fail-closed*: when something fails, traffic is blocked, not let
through. To *arm* the kill switch is to switch it on, and the *protected
connection* is the one VPN connection it lets traffic through. A *trusted
kiwi-node* is a gateway on a LAN that already tunnels your traffic and can
stand in for the VPN there.

| Page | For | What it covers |
|---|---|---|
| [Install](install.md) | administrators | supported systems, what it needs, what is installed where, update and uninstall |
| [Using the kill switch](usage.md) | everyone | protecting a connection, what the toggle says, staged settings, VPNs that carry only some networks, SSH and virtual machines |
| [The settings app](app.md) | everyone | the app's front page, its settings pages and where it is installed |
| [Commands and status](commands.md) | administrators | every command of `kiwi-killswitch` and every field of its status |
| [Settings](settings.md) | administrators | every setting with its default and what it does |
| [On a Kiwi network](network.md) | people on a Kiwi network, and whoever writes its policy | the network's policy file, its modes, locked computers |
| [A network with several masters](network-masters.md) | whoever writes a network's policy | version 2 of the policy file: several masters, recognising home |
| [Recovery](recovery.md) | everyone | how to get the network back when the kill switch blocks too much |
| [Security](security.md) | administrators, security staff | how it blocks, hardening levels, DNS, what happens when something fails, control without a password |
| [Limits](limits.md) | administrators, security staff | other firewalls, known limits, what it does not protect against, what is not tested yet |
| [Verify that it is leak-proof](verify.md) | whoever checks a machine | the checks, in order, with the correct answer for each |
| [Development](development.md) | contributors | the parts, tests, the app's kit, releases, the design |

These pages are also on
[kiwi-network.eu](https://kiwi-network.eu/docs/desktop/kiwi-killswitch/),
where they are pulled from this folder at every release.
