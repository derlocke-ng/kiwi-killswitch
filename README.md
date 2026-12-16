# kiwi-killswitch

A **fail-closed VPN kill switch** for GNOME on Fedora Silverblue / Bluefin, built for
the [Kiwi Network](https://kiwi-network.eu). One root daemon owns the firewall; a GNOME
Quick Settings toggle, a GTK4 app and a CLI drive it over the D-Bus system bus — with no
password prompt, ever.

It protects **one** VPN connection at a time, WireGuard or OpenVPN. It does not connect
your VPN for you: you bring connections up in GNOME Settings, and the kill switch builds
a leak-proof firewall around whatever is actually alive.

```
┌─ your session (unprivileged) ─────────────┐   ┌─ root ──────────────────────┐
│  GNOME Quick Settings toggle              │   │  kiwi-killswitchd           │
│  kiwi-killswitch-settings (GTK4)          │──▶│   nftables  (inet + netdev) │
│  kiwi-killswitch (CLI)                    │   │   systemd-resolved steering │
└───────────────────────────────────────────┘   │   NM + kernel event watcher │
             D-Bus system bus, admin group      └─────────────────────────────┘
```

A GNOME extension is an unprivileged process: it *cannot* and *must not* touch the
firewall. So enforcement lives in the daemon, and the UI only asks.

> [!NOTE]
> Made with the help of AI (Anthropic's Claude, GitHub Copilot) and tested before every release.
> Mistakes can still happen: please [tell us](https://github.com/derlocke-ng/kiwi-killswitch/issues).

## What it does

- **Fail-closed.** `policy drop` on output, input and forward, IPv4 and IPv6, swapped
  atomically. Traffic leaves only through the protected tunnel. If the VPN drops, you
  reboot, or you switch Wi-Fi → tethering, everything stays blocked until a permitted
  path is back.
- **New interfaces cannot leak.** Plug in USB tethering or turn on Wi-Fi while armed and
  it is blocked by default, not allowed by omission.
- **Three enforcement depths.** *Standard* filters output and input. *Strict* (default)
  also filters **forwarded** traffic — containers, VMs and Waydroid route through the
  host, and forwarded packets never pass the output hook. *Paranoid* adds a **netdev
  egress** chain on each NIC, the only layer that sees raw-socket traffic.
- **A kiwi-hotspot keeps working.** While
  [kiwi-hotspot](https://github.com/derlocke-ng/kiwi-hotspot) (0.1.5 and later) runs an
  access point, its DHCP and the way into its own tunnel device are let through, and
  nothing else. Its devices still leave only through their kiwi-proxy exit.
- **DNS cannot wander off.** Choose: through the VPN, the network's own
  (trusted kiwi-nodes only), or a resolver you pick — applied through
  systemd-resolved's per-link settings, with an nftables backstop that drops every other
  lookup.
- **Hostname endpoints are pinned, not trusted to DNS.** A VPN whose server is a hostname
  never gets that name into the ruleset. The daemon resolves it itself over
  **DNS-over-HTTPS**, to a pinned IP with a verified certificate, and caches every
  answer. (The VPN client still has to resolve the name too — see *Known limits*.)
- **Bad input cannot take the firewall down.** Every value is checked when you set it
  and again when it is written into a ruleset; if a ruleset is rejected anyway, a hard
  block loads, and below that a lockdown no setting can break.
- **Pick a connection; settings wait for Apply.** The app's front page lists your VPN
  connections; ticking one protects it at once. Changed settings are staged, so you
  can reconfigure from "home LAN + kiwi-node" to "tethering + VPN" *while already on
  tethering* and then hit Apply — one atomic transaction, no window, never a disarm
  in between.
- **Trusted kiwi-nodes.** A gateway that already tunnels for you, matched on IP **and**
  MAC, can stand in for the VPN on its own network. Opt-in — never inferred.
- **One VPN, enforced.** Only the selected connection's server is reachable. Any other
  tunnel you start simply cannot connect, and the UI names it.
- **Survives everything.** Reboot, logout, login, NetworkManager restarts: the rules
  stay. A separate unit installs a hard block *before the network comes up*.

## Install

Requires `nftables`, `NetworkManager`, `python3-gobject` and (for WireGuard)
`wireguard-tools` — all present on Silverblue/Bluefin. Nothing is written to the
immutable `/usr`.

```bash
git clone https://github.com/derlocke-ng/kiwi-killswitch.git
cd kiwi-killswitch
sudo ./install.sh install     # root daemon, CLI, bus policy, systemd units
./install.sh install          # GNOME extension + settings app
```

Log out and back in so GNOME loads the extension. Your user must be in the admin group
(`wheel`; `sudo` on Debian and Ubuntu) — that is
what the bus policy authorizes.

Via [kiwi-updater](https://github.com/derlocke-ng/kiwi-updater):
`kiwi install kiwi-killswitch` — it installs both halves.

Uninstall with `sudo ./install.sh uninstall` — it disarms first, so it cannot leave you
locked out. Add `--purge` to drop the saved settings too.

## Use

**Quick Settings** → *Kill Switch* to arm, disarm and pick which VPN is protected.
**Kiwi Kill Switch** in the app grid for everything else — the connection list is on
its front page. [docs/app.md](docs/app.md) describes the app.

```bash
kiwi-killswitch status                   # what is enforced right now
kiwi-killswitch list                     # VPN connections NM knows about
kiwi-killswitch vpn lime                 # stage which one is protected
kiwi-killswitch set mgmt_subnets 192.168.2.0/24
kiwi-killswitch set dns_mode tunnel
kiwi-killswitch apply                    # one atomic transaction
kiwi-killswitch arm                      # or: arm <vpn>
kiwi-killswitch disarm
```

Settings are **staged** until you apply. `kiwi-killswitch pending` shows what is queued,
`revert` discards it. Turn staging off with `set instant_apply 1` if you prefer.

### A VPN that carries only some networks

A work VPN often carries only the company's networks and names, and the rest of your
traffic should go out directly. For such a connection turn on **Only its networks**
(the switch under it in Quick Settings and in the app, or `kiwi-killswitch split on <name>`). Then the
kill switch sends its networks only through it (they are blocked, not sent onto the
LAN, while it is down), sends only its DNS domains to its resolver, and leaves
everything else as it is. This is not a kill switch, and it is never shown as one.
The kill switch reads which networks and domains the connection carries; it never
changes the connection. You can name them yourself with `kiwi-killswitch split subnets`
and `split domains`. Without the switch, such a VPN is protected as a full kill switch:
everything else is blocked, and the status says so.

### Before you arm on a machine you reach over SSH

Arming pins the established-connections rule to the exit interface, so a session from a
subnet that is not in `mgmt_subnets` **will be cut**. That is correct kill-switch
behaviour. Set it first:

```bash
kiwi-killswitch set mgmt_subnets 192.168.0.0/16
kiwi-killswitch set allow_in_ports 22
kiwi-killswitch apply
```

### Virtual machines

A **bridged** VM has its own address on the LAN and never routes through the
host, so the kill switch does not touch it — at `standard` or `strict`. Avoid
`paranoid`: that layer filters at the physical card, which is where the VM's
frames leave, so they would be dropped.

A **NAT'd** VM routes through the host. `strict` (the default) forwards it out
the tunnel and blocks it when the tunnel is down — which is usually what you
want. Add its subnet (e.g. `192.168.122.0/24`) to `mgmt_subnets` as well, so its
DHCP and DNS can reach the host: those arrive *inbound*, and `bypass_subnets` /
`allow_lan` are outbound-only.

| setting | outbound | inbound | pinned off the tunnel |
|---|---|---|---|
| `allow_lan` | yes (auto) | no | no |
| `bypass_subnets` | yes | no | no |
| `mgmt_subnets` | yes | yes | yes |

### Recovery

The CLI needs no network, so a TTY is always enough:

```bash
kiwi-killswitch disarm
```

If the daemon itself is gone:

```bash
sudo nft delete table inet kiwi_ks
sudo nft delete table netdev kiwi_ks_egress
```

## With a Kiwi network

On a computer that belongs to a [Kiwi Network](https://kiwi-network.eu), kiwi-server's
client agent writes the network's policy for this computer to
`/etc/kiwi-killswitch/network.json`: the network's own WireGuard connection, the
modes it offers, the gateways that already tunnel for the network, and its resolvers.
Without that file nothing changes.

**The file adds the network's modes. It never takes away your own VPN, your trusted
nodes or your DNS settings**, unless the network locks the computer (a managed
computer). On every other computer you can still protect any of your own
connections, OpenVPN or WireGuard, with your own settings, exactly as without a
network.

| mode | what happens |
|---|---|
| `full` | Everything through the network's VPN, fail-closed as described above, and every name is looked up at the network's resolvers. On the LAN of one of the network's gateways (matched on IP and MAC), that gateway stands in for the VPN. |
| `network` | Only the network's subnets go through its VPN, and every name is still looked up at the network's resolvers. Everything else uses the local network directly. |
| `own` | Your own VPN and your own settings, exactly as without a network. |
| `off` | The kill switch is off and the network's connection is down. |

`network` is not a kill switch: traffic outside the network leaves with your real
address, and the toggle never shows it as protected.

```bash
kiwi-killswitch mode            # the network, this computer's mode, the modes it may use
kiwi-killswitch mode network    # switch to another one
kiwi-killswitch arm my-vpn      # protect your own connection: mode own
```

Quick Settings and the app keep one list, as before: the network ("home (Kiwi network)"), your own
VPN connections, Off. When the network is the pick, a switch under it, "Only the
network", chooses between `full` and `network`. A network can lock a computer to one
mode; then only the network's entry is shown, marked "Set by your network", and
nothing can be changed. Which of your settings apply in which mode is in
[docs/network.md](docs/network.md#which-setting-applies-where). A file
that cannot be used is refused as a whole and the last good policy stays in force.
Details are in [docs/network.md](docs/network.md).

## Verifying it is leak-proof

```bash
kiwi-killswitch arm
curl -s ifconfig.me                       # your VPN's address
sudo nmcli connection down <your-vpn>     # simulate a drop
curl -s --max-time 5 ifconfig.me          # must TIME OUT, not show your real IP
sudo nft list table inet kiwi_ks          # counters named ks-drop-* show what was blocked
```

Do **not** judge this by comparing exit IPs. If your LAN already egresses through the
same gateway as your VPN, a tunnelled and an untunnelled request return the same
address. Prove tunnel use with `wg show <iface> transfer` before and after, or
`ip route get 1.1.1.1`. The full sequence is in [docs/RUNBOOK.md](docs/RUNBOOK.md).

## Coexistence

**firewalld can stay on.** Its chains run at priority 10; ours at −10. A `drop` is
terminal across base chains while an `accept` only ends the current one, so the kill
switch blocks what it must and firewalld still filters everything it lets through.
`firewall-cmd --reload` does not remove our tables, and if anything ever does, the
daemon re-asserts them within seconds.

Do **not** run this alongside another kill switch (`nova-killswitch`, `nova-vpn`). Two
processes owning an output-drop table will fight.

Leave **`nftables.service`** alone if you are not using it. Fedora's unit runs
`nft flush ruleset` whenever it stops, which removes every table on the machine —
ours and firewalld's. The daemon notices and reloads within seconds, but there is no
reason to open that window.

## Known limits

- **A VPN with a hostname endpoint cannot reconnect while armed**, unless DNS is set to
  *A resolver I choose*. The kill switch permits the server's address, but
  NetworkManager and OpenVPN look the name up themselves through the system resolver,
  which is blocked while no tunnel is up. Connections with a literal IP are unaffected.
- **A resolver you choose is reachable outside the tunnel** while the tunnel is down —
  that is what the point above relies on. Turn on DNS-over-TLS for it.
- **A trusted node saved without a MAC** is matched on its gateway address alone, and
  any network that hands out that address opens the switch.
- **Allow the local network** means private address ranges only. A network that calls a
  public range "local" is not believed; add it under always-allowed destinations if
  you really mean it.

## Tests

```bash
tests/run.sh          # no root, changes nothing: every group runs in its own namespace
```

It loads the real daemon and exercises it with real nftables and real routing. Run it
after any change, then follow [docs/RUNBOOK.md](docs/RUNBOOK.md) on hardware.

## Security notes

- Passwordless control is the D-Bus **bus policy** for the admin group (`wheel`; `sudo` on
  Debian and Ubuntu, filled in at install time)
  ([data/dbus](data/dbus/eu.kiwinetwork.KillSwitch.conf)) — not a pkexec rule, and not
  sudoers. The daemon exposes a fixed set of validated methods, never "run this as root".
  Don't loosen it. It also means any program running as you can turn the switch off
  without asking — that is the price of never being prompted.
- **Trusted-node MAC binding** raises the bar against a hostile network handing out your
  router's IP. It does not stop an attacker already on the wire from forging a MAC.
  A deliberate tradeoff.
- **Paranoid hardening is provisional on first apply.** A wrong allow-rule in the netdev
  chain takes the machine fully offline, so it reverts itself unless you confirm.
- This is not Tails or Whonix. It stops network-level leaks; it does nothing about
  browser fingerprinting, WebRTC, or an application that deliberately phones home
  through the tunnel.
- Personal tool. Not independently audited.

Derived from the author's `gnome-vpn-killswitch` (boot ordering), `kiwi-vpn-monitor`
(gateway intelligence) and `nova-killswitch` (the daemon architecture and its
hard-won leak fixes — see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)).

## License

GPL-3.0-or-later — see [LICENSE](LICENSE).
