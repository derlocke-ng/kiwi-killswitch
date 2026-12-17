# Development

This page is for people who change the kill switch's code: where the parts
are, how to test a change, and how a release is made.

## The parts

| Path | What it is |
|---|---|
| `daemon/kiwi-killswitchd` | The root daemon, in Python with PyGObject and the standard library only. It is the only part that changes the firewall. |
| `bin/kiwi-killswitch` | The command-line tool, a Bash script that calls the daemon with `gdbus`. |
| `extension/` | The GNOME Shell extension: the Quick Settings toggle. |
| `src/kiwi_killswitch/` | The settings app, a GTK 4 Python package. `kit/` in it is kiwi-template's kit. |
| `gui/kiwi-killswitch-settings` | Starts the settings app from a checkout. The installer does not install it. |
| `data/` | The D-Bus policy, the systemd units, the desktop entry, the icon and the screenshots. |
| `install.sh` | The installer for both halves ([Install](install.md)). |
| `tests/` | The tests (below). |
| `tools/` | `kit-check.sh` and `kit-update.sh` for the app's kit. |
| `design/` | The design and the status log (below). |

## Tests

```bash
tests/run.sh             # every group
tests/run.sh mgmt arp    # only these groups
tests/run.sh gui         # the settings app, on a headless display of its own
```

`tests/run.sh` needs no root and changes nothing on the machine. Every group
runs in its own throwaway user, network and mount namespace, with the real
daemon file, real nftables and real routing inside it. The calls to
`nmcli`, `wg`, `resolvectl` and `systemctl` are answered with canned text, so
the tests cannot reach the host's NetworkManager, resolved or systemd. Run it
after any change, then follow [Verify that it is leak-proof](verify.md) on
hardware: the real NetworkManager, resolved and hardware are not in the
tests.

It needs `unshare`, `nft`, `ip` and `python3`. Some groups need more and are
skipped without it:

| Group | Also needs |
|---|---|
| `dbus`, `netdbus` | `dbus-run-session` |
| `ext` | `dbus-run-session` and `gjs`; it runs the real extension against the real daemon |
| `gui` | `mutter` and `dbus-run-session`; [The settings app](app.md#tests) says what it checks |

`tests/gui_shots.py` takes pictures of every page of the app in light and
dark, to look at.

`tests/hw-network.sh` checks a Kiwi network's modes on a real **test**
machine, as root. It installs the checkout's daemon:
[A Kiwi network's modes](verify.md#20-a-kiwi-networks-modes).

## The app's kit

The folder `src/kiwi_killswitch/kit` is copied unchanged from a
[kiwi-template](https://github.com/derlocke-ng/kiwi-template) release and is
the same in every Kiwi app. Do not edit it here. `tools/kit-check.sh` checks
that it is unchanged, and `tools/kit-update.sh` brings a newer release
(`tools/kit-update.sh v0.2.0` for a given tag).

## Releases

A release is a signed version tag. The version is in `kiwi.manifest`
(`VERSION=`), and `pyproject.toml` and `src/kiwi_killswitch/__init__.py`
(`__version__`) have the same number. Add a section for it
at the top of
[CHANGELOG.md](https://github.com/derlocke-ng/kiwi-killswitch/blob/main/CHANGELOG.md),
headed `## <version> — <date>`.

A maintainer makes and signs the tag; CI never does. When a `v*` tag is
pushed, the
[release workflow](https://github.com/derlocke-ng/kiwi-killswitch/blob/main/.github/workflows/release.yml)
checks that the tag is annotated, signed by a key in `.github/allowed_signers`,
equal to the version in `kiwi.manifest` and newer than every other release.
Then it publishes the GitHub release with the changelog's section as its
notes. kiwi updates the system half without a password only to a signed
release.

The site kiwi-network.eu shows the pages of `docs/` at the latest release
tag, so a change to these pages reaches the site with the next release.

## Design and status

- [The design](https://github.com/derlocke-ng/kiwi-killswitch/blob/main/design/ARCHITECTURE.md)
  (`design/ARCHITECTURE.md`) covers the firewall, the interfaces, DNS, the
  state on disk, the boot order, a Kiwi network's policy, and what is
  deliberately not done. Read it before you change the firewall or the
  routing: several rules look redundant and are not.
- [The status log](https://github.com/derlocke-ng/kiwi-killswitch/blob/main/design/TODO.md)
  in `design/` is dated. It says what was done and tested, what is next, and
  the known limits. Keep it current in the same change as the code.

## Where it comes from

The kill switch is derived from three earlier tools by the same author:
`gnome-vpn-killswitch` (the boot order), `kiwi-vpn-monitor` (the detection of
gateways) and `nova-killswitch` (the daemon's architecture and its fixes for
leaks found in use; see the design above).
