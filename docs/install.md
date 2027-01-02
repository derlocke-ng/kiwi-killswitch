# Install

This page is for whoever installs the kill switch on a workstation. It says
what the kill switch needs, what is installed where, and how to remove it
again.

The kill switch has two halves. The **system half** runs as root: the daemon
`kiwi-killswitchd`, the command-line tool, the D-Bus policy and two systemd
units. The **user half** runs in your desktop session: the Quick Settings
toggle (a GNOME Shell extension) and the settings app. Both are needed for
the desktop; on a machine without a desktop the system half is enough.

## Supported systems

| System | Status |
|---|---|
| Bluefin 44 (Fedora Atomic) with NetworkManager 1.56 | Tested on real hardware, with WireGuard and OpenVPN connections and firewalld active. |
| Fedora Silverblue | Not tested on its own yet. |
| Other distributions with GNOME, NetworkManager, systemd and nftables | Not tested yet. The installer knows their admin groups and kiwi knows their package names. |

The Quick Settings toggle declares GNOME Shell 45 to 51.

## What it needs

The system half checks for these tools and stops with the missing ones named:

- `nft` (nftables), `ip` (iproute), `nmcli` (NetworkManager) and `python3`
- PyGObject, the Python bindings for GLib (`python3-gobject` on Fedora,
  `python3-gi` on Debian and Ubuntu)

Two more are optional, and the installer warns when they are missing:

- `wg` (wireguard-tools): without it, the daemon's detection of a WireGuard
  connection's server is limited.
- `resolvectl` (systemd-resolved): without it, the kill switch does not steer
  DNS.

The user half needs GTK 4. Without it, the installer skips the toggle and the
app and says so.

Your user must be in the system's **admin group**. The installer takes the
first of `wheel`, `sudo` and `admin` that exists: `wheel` on Fedora, Arch,
openSUSE and Alpine, `sudo` on Debian and Ubuntu. Members of that group
control the kill switch without a password ([Security](security.md#control-without-a-password)).
If none of the three exists, only root can control it. The user half warns if
you are not in the group and names the fix:
`sudo usermod -aG <group> $USER`, then log in again. On a computer that its
Kiwi network manages, people outside the group can see the status and, where
the network allows it, pick a mode
([Without admin rights](network.md#without-admin-rights)).

## Install with kiwi

kiwi-killswitch is in the [Kiwi catalog](https://github.com/derlocke-ng/kiwi-catalog),
so [kiwi-updater](https://github.com/derlocke-ng/kiwi-updater) installs both
halves:

```bash
kiwi install kiwi-killswitch
```

kiwi offers to install missing packages. Release tags are signed, and kiwi
updates the system half without a password only to a signed release.

## Install from a checkout

```bash
git clone https://github.com/derlocke-ng/kiwi-killswitch.git
cd kiwi-killswitch
sudo ./install.sh install     # the system half
./install.sh install          # the user half
```

Run as root, `install.sh` installs the system half; run as your user, the user
half. `KIWI_SCOPE=system` or `KIWI_SCOPE=user` picks one explicitly, and
`KIWI_GUI=0` skips the toggle and the app. The system half does not ask for
root by itself: run it with `sudo`.

Log out and log in again so that GNOME loads the toggle.

## What is installed where

Nothing is written to `/usr` itself, which is read-only on Fedora Atomic. The
root parts go to `/usr/local`, which is writable there.

The system half:

| Path | What |
|---|---|
| `/usr/local/sbin/kiwi-killswitchd` | the daemon, the only part that changes the firewall |
| `/usr/local/bin/kiwi-killswitch` | the command-line tool |
| `/etc/dbus-1/system.d/eu.kiwinetwork.KillSwitch.conf` | the D-Bus policy, with this machine's admin group filled in |
| `/etc/systemd/system/kiwi-killswitchd.service` | the daemon's unit, enabled and started; it restarts the daemon whenever it stops |
| `/etc/systemd/system/kiwi-killswitch-boot.service` | the boot unit, enabled; it loads a block before the network starts if the kill switch was armed |
| `/etc/kiwi-killswitch/config.json` | the settings and the armed state; created as an empty JSON object if it does not exist |

While it runs, the daemon writes the ruleset it loads to
`/run/kiwi-killswitch.nft`, and the boot unit to `/run/kiwi-killswitch-boot.nft`.
Only root can read these files and `config.json` (mode `0600`): they name your
VPN servers, your networks and the machines you allow. An install or update
sets that mode on files an older version left readable.

The user half:

| Path | What |
|---|---|
| `~/.local/share/gnome-shell/extensions/kiwi-killswitch@kiwi-network.eu/` | the Quick Settings toggle, enabled by the installer |
| `~/.local/lib/kiwi-killswitch/` and three more files | the settings app; see [Where it is installed](app.md#where-it-is-installed) |

### One copy for everybody

On a managed computer, root can install the toggle and the app once for
everybody instead. Create the empty file `/etc/kiwi-killswitch/gui-for-all`
before you install or update the system half:

```bash
sudo mkdir -p /etc/kiwi-killswitch
sudo touch /etc/kiwi-killswitch/gui-for-all
sudo ./install.sh install
```

While that file exists, the system half also installs these, and each update
replaces them:

| Path | What |
|---|---|
| `/usr/local/share/gnome-shell/extensions/kiwi-killswitch@kiwi-network.eu/` | the Quick Settings toggle |
| `/usr/local/lib/kiwi-killswitch/` | the settings app |
| `/usr/local/bin/kiwi-killswitch-settings` | the command that starts the app |
| `/usr/local/share/applications/`, `/usr/local/share/icons/` | the app's launcher and icon |

The installer cannot enable the toggle for everybody. Do that with a dconf
default for `enabled-extensions` in `org.gnome.shell`, or let each person
enable it in the Extensions app.

A person's own copy in the home folder would hide the shared one. When the
user half is installed or updated on such a computer, it removes that copy and
installs nothing. When the file `gui-for-all` is gone, the next update of the
system half removes the shared copy.

## Update

`./install.sh update` does the same as `install` and keeps your settings.
kiwi-updater runs it when it updates the app.

If the kill switch's daemon answered before the update and the new one does
not, the update puts the previous version back and ends with an error. It
waits up to five minutes for a new daemon that is still starting. It does not
wait for one that stopped or was started again, and each question to the
daemon ends after five seconds, so a daemon that hangs does not stretch the
wait. The kill switch's rules stay in force throughout: the update does not
touch them, and a daemon that stops leaves them loaded.

If a file of the previous version cannot be put back, for example because the
disk is full, the update says which one and where the previous version's
files are kept (a folder under `/run`), and leaves that folder in place.

## Uninstall

```bash
sudo ./install.sh uninstall   # the system half
./install.sh uninstall        # the user half
```

The system half **disarms first**, so removing it cannot leave you blocked.
If the daemon does not answer, it runs the daemon's `--panic` instead
([Recovery](recovery.md#when-the-daemon-does-not-answer)). Then it removes the
files above and keeps `/etc/kiwi-killswitch` with your settings, so a new
install starts where you left off. If the rules cannot be removed, the
uninstall stops before it deletes anything and tells you to run `--panic`.

Add `--purge` to remove the settings too. `--purge` never removes
`/etc/kiwi-killswitch/network.json`: that file belongs to your Kiwi network.
It keeps `/etc/kiwi-killswitch/gui-for-all` as well.
For the user half, `--purge` also removes the app's window size and icon
choice from `~/.config/kiwi-killswitch`. Pictures you put in its `icons`
folder stay, and so does the folder.

On a computer that its Kiwi network locks, the uninstall goes through
`--panic`, which sets the network's policy aside. A new install stays off
until the network sends a new policy.
