# Changelog

Releases of kiwi-killswitch. The newest is on top; its heading is the
version in kiwi.manifest.

## 0.3.1 — 2026-12-09

- **A kiwi-hotspot works while the kill switch is armed.** Armed, the kill
  switch let this computer ask for an address but not hand one out, so a
  phone joining a kiwi-hotspot got no address; with `strict` or `paranoid`
  hardening its packets were also dropped on the way into the hotspot's
  tunnel. kiwi-hotspot (0.1.5 and later) now leaves a note for other
  firewalls in `/run/kiwi-hotspot/firewall.json`, and in the full kill
  switch three things are let through while it is there: DHCP on the access
  point, forwarding between the access point and the hotspot's tunnel
  device, and with `paranoid` what the access point's card sends to its
  clients. None of it leaves the computer another way: the hotspot's devices
  still go out through their kiwi-proxy exit, which is filtered like
  everything else here. The note is ignored unless root wrote it, its tunnel
  is a tun device, its access point is a Wi-Fi card that carries none of
  this computer's own traffic, and its network is a private one.
  `design/ARCHITECTURE.md` has the rules.

## 0.3.0 — 2026-11-28

- **A Kiwi network's policy.** On a computer that belongs to a Kiwi network,
  the kill switch follows the policy kiwi-server's agent writes to
  `/etc/kiwi-killswitch/network.json`: the network's connection, the modes it
  offers (`full`, `network`, `off`) and its default, the gateways that stand
  in for the VPN on their LAN, the resolvers, subnets and domains. Without the
  file nothing changes. See `docs/network.md`.
- **The file adds; it never takes away.** Your own VPN (any of your
  connections, OpenVPN or WireGuard), your trusted nodes and your DNS settings
  stay available beside the network's modes as `own`, exactly as without a
  network, and so does Off. Only a computer the network locks is limited to
  the network's modes.
- **Three modes, and DNS follows them.** `full` is the kill switch: everything
  through the network's connection (or a gateway on its LAN). `network` sends
  only the network's subnets through it and leaves the Internet open; it is
  never shown as protected. In both, every name is looked up at the network's
  resolvers and no other resolver can be reached. `off` turns the switch off
  and brings the connection down. Quick Settings keeps one list: the network
  ("home (Kiwi network)", with an "Only the network" switch for `network`),
  your own connections, Off. Your pick is kept across reboots.
- **Locked computers.** A network can lock a computer to one mode. Quick
  Settings and the app show only the network's entry, as "Set by your network";
  changing the mode, using your own VPN, turning the switch off and opening
  holes around the tunnel are refused with the reason. `--panic` still works
  and sets the policy aside.
- **A bad file changes nothing.** It is refused as a whole, the last good
  policy stays in force, and the reason is in the journal, the status and the
  app.
- **`kiwi-killswitch mode full|network|own|off`** shows the network and
  switches modes; `status` shows the network's policy. `vpn`, `set` and
  `apply` work as before.
- **Your settings apply in the network's modes too**: always-allowed and
  management networks, LAN access and hardening also in `network` mode, and
  the deadman also when you pick a mode from Off. `docs/network.md` has the
  table of which setting applies where.
- **Only its networks.** For your own VPN that carries only some networks (a
  work VPN), a switch per connection: its networks only through it, its DNS
  domains to its resolver, everything else direct. The kill switch reads what
  the connection carries and never changes it. `kiwi-killswitch split`.
- **The status tells the truth about such a VPN without the switch**: it
  used to say "protected via …" while everything but the VPN's networks was
  blocked; it now says "blocking" and why.
- **The settings app on kiwi-template's kit**, like the other Kiwi apps: the
  header bar with Refresh, Preferences (the app's icon, the window size) and
  the menu (Help, About); the window remembers its size. The front page has
  the same one list as Quick Settings: the network with its "Only the
  network" switch and its settings (read only), your own connections (each
  opens to "Only its networks", with its networks and domains), "No VPN (a
  trusted node only)" when a trusted node can stand in, and Off. A tick acts
  at once. The settings pages are grouped by where they apply, and
  a line on top of a group says what does not apply with the entry ticked
  now, by the table in `docs/network.md`. Every setting the daemon has is in
  the app; the Paranoid deadline (`hardening_confirm_sec`) is new there.
  Pages show changes made elsewhere without being reopened. The command is
  still `kiwi-killswitch-settings`; the app is now a Python package in
  `~/.local/lib/kiwi-killswitch`, and `uninstall --purge` (user scope) also
  removes `~/.config/kiwi-killswitch`. See `docs/app.md`.
- `tests/run.sh gui` changes every setting through the app against the real
  daemon and checks it is staged, applied and shown. It runs on a runtime
  folder of its own with buses that cannot start anything: no second
  document portal on the desktop's `/run/user/$UID`.
- `uninstall --purge` keeps `network.json`: it belongs to the network.
- `tests/hw-network.sh` checks every mode on a real test machine by itself,
  with a safety net and a clean-up.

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
