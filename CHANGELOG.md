# Changelog

Releases of kiwi-killswitch. The newest is on top; its heading is the
version in kiwi.manifest.

## 0.3.0 — 2026-11-28

- **A Kiwi network's policy.** On a computer that belongs to a Kiwi network,
  the kill switch follows the policy kiwi-server's agent writes to
  `/etc/kiwi-killswitch/network.json`: the network's connection, the modes the
  computer may use (`vpn`, `split`, `dns`, `off`) and its default, the
  gateways that stand in for the VPN on their LAN, the resolvers, subnets and
  domains. Without the file nothing changes. See `docs/network.md`.
- **Modes.** `vpn` is the full kill switch through the network's connection.
  `split` sends only the network's subnets and names through it, `dns` only the
  lookups; both leave the Internet open and are never shown as protected.
  `off` turns the switch off and brings the connection down. Your pick is kept
  across reboots.
- **Locked computers.** A network can lock a computer to one mode. Quick
  Settings and the app show the modes as "Set by your network"; changing the
  mode, turning the switch off and opening holes around the tunnel are refused
  with the reason. `--panic` still works and sets the policy aside.
- **A bad file changes nothing.** It is refused as a whole, the last good
  policy stays in force, and the reason is in the journal, the status and the
  app.
- **`kiwi-killswitch mode`** shows the network and switches modes; `status`
  shows the network's policy.
- `uninstall --purge` keeps `network.json`: it belongs to the network.

## 0.2.5 — 2026-11-21

- **GNOME 51.** The Quick Settings toggle declares GNOME Shell 51; GNOME
  showed it as out of date and did not load it. It uses none of the APIs
  GNOME 51 removed or changed, so the code itself is the same.
- **Signed releases.** Release tags are signed with the Kiwi release key
  (`.github/allowed_signers`), and the release workflow only publishes a
  signed tag; it no longer makes tags itself. kiwi updates the system half
  (the root daemon) without a password only to a signed release. Earlier
  releases were unsigned, so the first update to 0.2.5 still asks for your
  password once: kiwi then trusts the key, and later updates need none.
