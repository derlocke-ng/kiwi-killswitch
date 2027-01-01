# kiwi-killswitch — status log

Newest first. Dates absolute (YYYY-MM-DD). Keep this current in the same change
as the code.

## Done

### 2026-12-22 — a person's own OpenVPN, guests of this computer, a restart

On a test VM of its own, with Riseup's OpenVPN over TCP and everything that
leaves both cards captured. Nothing left outside the VPN in any step: VPN down,
coming up while armed, OpenVPN killed, tunnel down or deleted, a server that
goes silent, another VPN instead, daemon killed, rules flushed, resolved and
NetworkManager restarted, card lost, containers and hotspot guests, and a
restart while armed (captured from before NetworkManager; 250 attempts dropped,
protected again by itself through `connection.secondaries`).

- **Found and fixed:** a guest whose network is in `mgmt_subnets` got no address
  while armed: DHCP starts from 0.0.0.0, which no subnet rule matches
  (`Firewall._guest_dhcp`; lab: `fwd` +5). docs/usage.md now names containers
  and shared connections as well, which need the same setting for names.
- Not ours, the same with the kill switch off: OpenVPN does not leave a silent
  server while its tunnel is the default route; 9.9.9.9 refuses queries from
  Riseup's exits; over UDP that VM's uplink loses large packets.

### 2026-12-22 — managed desktops: a choice for the person, rights for people who are no admins, one app for everybody

The owner's decisions: on a managed desktop a person picks between full and
split only, and only where the network allows it; without admin rights they see
the status and make that pick, nothing else; in the office the gateway still
carries the Internet, also for a forced full tunnel.

- `choice` in network.json version 2, `network_choice` in the status.
- Bus policy: everyone may call `GetNetworkStatus` and `ChooseMode`, by name.
- The toggle and the app told a person without admin rights that the daemon was
  not running. They say "For administrators only" now.
- `install.sh`: `/etc/kiwi-killswitch/gui-for-all` puts one copy of the app and
  the toggle into `/usr/local`; the per-person install of kiwi-server's agent 45
  would not run under its fapolicyd rules.
- Lab: new groups `netchoice`, `rights` (the shipped bus policy on a real
  dbus-daemon, seen without admin rights) and `forall`; `gui` +7.

### 2026-12-22 — deleted rules came back only at the next tick

kiwi-server's session deleted the table as root on a test desktop: 8 s open in
one run, 1 s in the next, depending on where in the 15 s the tick was. It does
not take an attacker: `nft flush ruleset` and stopping `nftables.service` do
it. `TableMonitor` now listens on a netlink socket (NFNLGRP_NFTABLES) for
deleted tables, and `KillSwitch.reassert` loads the text that was in force
before anything is worked out again. Dev VM: 5 to 16 ms. The tick stays as the
safety net. Each of our own reloads is heard as well and costs one `nft list`.
Lab: `monitor` +12.

### 2026-12-22 — a trusted gateway was let out for a second after the LAN had changed

Found with kiwi-server's session in a sealed lab on the dev VM: a container
with real NetworkManager, resolved, kiwi-server's agent and the kill switch,
a good LAN, and a hostile one whose router has the gateway's IP and MAC.
Everything that leaves the card is captured outside the container.

- **The leak:** connected to the hostile LAN, a program's TCP connection went
  out through its router 1.4 s after the new lease, twice in two runs. Events
  are debounced (1.2 s, up to 5), and the old rules named the next hop by
  address only. The gateway's rules now stand in chains of their own
  (`via_gate`, `via_gate_dns`), and `KillSwitch.link_event` empties them from
  `LinkMonitor`'s thread when the card loses its link or its IPv4 address, or
  when nobody watches any more. An apply that was already running empties them
  again (`_ended` against `_ended_then`). Not on a deleted default route:
  NetworkManager swaps it when the metric changes.
- **The same activation on another LAN.** NetworkManager keeps an activation
  when a cable is out for a few seconds (8 s in the lab), so `verified` still
  counted. It now carries `link_losses`, the kernel's count of lost links; a
  record without it is held to the count first seen.
- **A LAN swapped behind a switch** gives no event at all. Every 15 s the
  daemon compares the MAC the kernel uses for the gateway (`Net.gate_moved`);
  measured 30 s, since the kernel asks for the address again only after a while.
  With a copied MAC only the agent can tell: it repeats its check.
- Limits for a network of many sites: 256 gateways, 64 ranges for each master,
  256 KiB. `version` in the status, for the agent.
- `gateway` is a reserved word in nft: a chain cannot have that name.
- Lab: new group `gatecut`.

### 2026-12-22 — findings of an outside security scan

Each reproduced on 0.4.3 with real packets first, then fixed.

- **A trusted gateway let out its whole card.** Another router on the same
  LAN (a more specific route, a redirect), an address range claimed to be
  on-link, and any IPv6 router advertisement got around it; containers too.
  The exit is now its address: `rt ip nexthop` in `output`, for established
  connections and in `forward` (`Firewall._gate_matches`), plus devices in the
  LAN's private range.
- **IPv6 through a trusted gateway**, asked for by the owner: an IPv6 router
  is let out when its neighbour entry has the gateway's MAC
  (`Situation._gate_routers6`), so with the same certainty as IPv4. The MACs
  of the routers on that card are part of the fingerprint. Everything else in
  IPv6 is refused at once while there is an exit, a VPN included: programs
  waited 4 s for each name with an IPv6 address (TCP needs a reset: a
  connecting socket ignores the ICMP error until its first retry, 1 s).
  `allow_lan` takes in ULA and link-local, IPv6 management networks behind a
  VPN are pinned (their route never was: the IPv4 gateway was used), the block
  at boot lets neighbour discovery through, and listener reports (MLD) go out,
  or a switch that filters multicast cuts IPv6 off after a while.
- **A lock did not cover what was set before it.** `refuse_setting` only
  refuses changes. `locked_settings()` now takes `bypass_subnets`,
  `allow_lan`, `standard` hardening and the deadman out of the settings in
  effect: in the rules, the fallback block and the block at boot.
  `mgmt_subnets` becomes a way in only (private networks, answers of
  `allow_in_ports`), and may be set while locked: the owner wants SSH from the
  LAN when it is allowed, not all the time.
- **A LAN picks its own range.** One that overlaps the mesh, or the VPN's own
  networks, took them out of the block (`Net.local_overlap`, gone) or was
  opened by `allow_lan`. The overlap now stays closed, and the status says so.
  Networks this computer makes itself stay open, pinned to their device. With
  "Only its networks", the LAN's own resolvers stay reachable, or no name
  would resolve there.
- **No limits on lists and nodes.** Now 256 entries a list (ports 128, DoH
  servers 16), 16 KiB a value, 64 nodes.
- Found on the way: **"Only its networks" lost the first network of a
  connection's own routes.** `nmcli -t` prints `ipv4.routes:10.1.0.0/16, …`,
  and the pattern took the colon along. With the VPN down, that network went
  out over the LAN. WireGuard peers' `allowed-ips` were read correctly, and
  the lab only had those.
- Not changed: a gateway is still recognised by IP and MAC, which can be
  forged on the same LAN. A version 2 network adds the agent's check of the
  place, also with a single master.
- Lab: new groups `nexthop`, `wayin`, `lanrange`, `limits`; `netlocked` +5,
  `ownsplit` +1. 963 → 1037. Dev VM: new `tests/hw-gateway.sh`, 19 checks,
  4 failing on 0.4.3.

### 2026-12-19 — version 2: names went to a master that was away

kiwi-server measured it on a test desktop with 0.4.2: its agent writes no
`domains` (the masters share them, and a domain belongs to one master in the
file) and sets `~.,~internal,~home` on every master's connection. The exit's
link got `~.` only, the other master's link kept NetworkManager's list, and
resolved prefers the most specific domain: every internal name went to the
other master alone. With it unreachable, none was found.

- `Eval.dns_masters`: a master's link that is not served gets no domains
  (`resolvectl domain <link> ""`), is recorded in `dns_served` and handed
  back like the rest. `Dns.intact` watches those links too.
- `Eval.dns_own`: the exit also gets the domains its own connection sets
  (`Net.split_domains`), minus those the file gives another master.
- Found on the way: `Net.device_domains` read only IP4.DOMAIN (handed out by
  DHCP or a VPN), not IP4.SEARCHES (the connection's `dns-search`), so a link
  that was handed back lost its own domains until NetworkManager pushed
  again. Both now, in NetworkManager's order (measured: SEARCHES replace
  DOMAIN). Only `clear()` gives them back; a link replaced while names are
  still steered gets its servers only, or a VPN's own `~.` would be beside
  ours.
- Lab: new group `netv2dns` (15 checks, 11 failing on 0.4.2), `churn` +2.
  946 → 963.
- Dev VM, `tests/hw-masters.sh` with a new phase: 0.4.2 fails 4 of its
  checks, among them the lookup itself; fixed, all pass.

### 2026-12-18 — `--panic` when the configuration cannot be saved

An outside code review (its F-20) found it, and it reproduced in the lab:
`panic()` ignored `cfg.save()`'s result, started the daemon again and said
"done — this machine is NOT protected" with exit 0, while that daemon read
the old file and blocked everything. The review named locked networks; it
was every armed computer, because `armed: true` stayed on the disk too.

- `blocks_at_start()`: the boot unit's question, now shared. After saving,
  `panic()` asks it of a fresh `Config()`. A failed save, a policy that
  could not be set aside or a yes: rules down, daemon left stopped, the
  reason and what a reboot will do, exit 1. A daemon that does not start
  again is an error too, not "done".
- Lab: `failclosed`, 8 checks, 6 of them failing on 0.4.1.
- Dev VM, `/etc/kiwi-killswitch` mounted read-only, armed with the VPN down:
  0.4.1 said "done", and 8 s later the table was back and the Internet
  blocked; fixed, the network stayed open, exit 1, and `--panic` again with
  the folder writable ended disarmed with the daemon running.

### 2026-12-18 — 0.4.1: a gateway record bound to NetworkManager's run

kiwi-server's review of its agent side (its PR #915) found it: the
activation path in `verified` (ActiveConnection/N) counts from 1 again when
NetworkManager starts, in the same order at boot, so a record left in the
file matched again after a reboot — on a LAN copying the gateway's address
and MAC, before the agent had checked anything.

- `verified.nm_invocation` (required): systemd's InvocationID of
  NetworkManager.service, new on every start; `Net.nm_invocation`. Chosen
  over a boot ID, which misses a restart of NetworkManager within one boot.
- Status for the agent: `network_master_states` (JSON: name, vpn, state),
  refreshed by the reconcile tick (`KillSwitch.v2_states`), and
  `network_gateway` ("trusted" or why not).
- The CLI's plain status hid only `network_<word>` lines off a network;
  `network_master_states` has two words. Its pattern takes both now.
- Lab: `netv2` 36 → 47 checks; the restart check fails on 0.4.0.
  927 → 938.

### 2026-12-18 — version 2 of network.json: several masters

kiwi-server's machine agent (its backlog 196) switches between a network's
masters when the computer changes place; the owner asked for the kill
switch's side. Draft: design/network-v2.md; contract:
docs/network-masters.md.

- `NetworkPolicy._from_v2`: `masters` (1–8; name, vpn, mesh, dns inside its
  own mesh, domains; nothing shared between two), optional `prefer` and
  `verified`, a gateway's optional `check`. Version 1 parsing split into
  helpers, unchanged; a bad v2 file is refused like a bad v1 file.
- `KillSwitch._v2_view` / `_v2_finish`: the master in use is the one the
  kernel's default route uses (the agent decides it there); every master's
  tunnel is an exit (`ev.extra_exits`), so switching needs no rule change;
  other masters' endpoints allowed; their domains to their resolvers on
  their links (`ev.dns_extra`, Dns.apply keeps them served). No NetConn
  call for v2. Status: `network_version`, `network_masters`, `network_exit`.
- Home: a gateway counts only with `verified` = its name, the card, and the
  card's NetworkManager activation path (`Net.active_path`, new on every
  replug, resume or Wi-Fi). Until then the agent's `check` address:port is
  open for root on that card (`Firewall._check_rules`, netdev for paranoid).
- Lab: `netv2` (36 checks), version 2 shapes in `rulesets`; `netbad` now
  uses version 3 as its unknown version.
- On the dev VM with 0.4.0 installed by kiwi (hashes equal the tag):
  `tests/hw-network.sh` 76/76 (version 1 unchanged), and the new
  `tests/hw-masters.sh` 27/27 with two real WireGuard masters: switch with
  an identical exit rule and an empty leak capture, names following, the
  gateway trusted only with the agent's record, and a re-activation of the
  card ending it at once. The first run's one failure was the capture
  counting Tailscale's NAT-PMP to the libvirt router, which lies in the VM's
  management range: allowed on purpose, so the capture now leaves out what
  the person allows. Not yet with kiwi-server's agent writing the file.

### 2026-12-18 — the Kiwi tools under the kill switch, and a VPN that died quietly

- Compatibility run on the dev VM with 0.3.5 and kiwi-proxy 0.30.0, kiwi-fox
  0.19.0, kiwi-custodia 0.9.0, kiwi-hotspot 0.2.0, plugin-tor 0.6.1 and
  plugin-vpn 0.8.0. Four exits (direct, tor, WireGuard, OpenVPN), a kiwi-fox
  profile, a custodia box (TCP, UDP, blocklists) and the hotspot on hwsim
  with a DHCP phone, in each mode: disarmed, full through a VPN (strict and
  paranoid), trusted node, only its networks, a Kiwi network.
- Under the armed kill switch kiwi's exits work and leave through the VPN;
  one that was up before arming moves to the VPN by itself; nothing leaked
  (both uplinks' outgoing capture empty). No pasta leak: containers on pasta
  and on the rootless bridge leave through the VPN with the switch off too.
- The full-tunnel rows failed because the VM's VPN died. Armed, the ruleset
  drops NetworkManager's per-card connectivity test; NetworkManager marks
  both cards limited (+20000 metric), enp1s0 (100, via papaya) beats enp7s0
  (101), and WireGuard's fwmarked packets follow the main table to papaya,
  which drops a LAN's WireGuard like mango did. The status read "protected"
  for 18 minutes while nothing got through.
- Now the status says so: `Net.wg_state`, `Eval.exit_wg`/`exit_silent`,
  "protected via … — but … has no WireGuard session (its server is not
  answering), so nothing gets through", the same for only its networks;
  `watch_exit` in the reconcile tick, with the nudge. And `_uplink_opened`:
  when an apply or a disarm lets a card out after a time it was not, `nmcli
  networking connectivity check` once, in a thread. docs/limits.md, "Two
  network cards".
- On the VM with the new daemon: the note came 5 min 22 s after arming,
  with the handshake 190 s old; after disarm enp7s0 was back to metric 101
  and "full" within a second.
- Hotspot rows: the phone got a lease and names but no connection, also
  disarmed. kiwi-hotspot 0.2.0's bug (NetworkManager 1.54 forwards per
  device, kh-tun had forwarding off), fixed on its side, not released yet.
- Lab: netfull and ownsplit, 11 checks, failing on 0.3.5. 879 → 890.

### 2026-12-18 — the dev VM again: hw-network.sh for 0.3.2–0.3.4, and the app's retries

- `tests/hw-network.sh` still expected the network's connection down on a
  gateway's LAN; since 0.3.2 it comes up beside the gateway. Now: never the
  default route, the mesh into it, the Internet to the gateway with a
  transfer; the server blocked by a table of the test's own (no WireGuard
  session: names through the gateway, with the note); unblocked (names
  back, the LAN interface NetworkManager's own again); and a restart with
  the LAN interface left as 0.3.3 left it. The own VPN's "host in its
  networks" is now inside the networks it carries, not its resolver.
- Dev VM, 0.3.4, `id-bluefin-dev` as the network's connection, a
  full-tunnel WireGuard connection as the own VPN, the libvirt NAT router
  as the gateway: 76/76. The own VPN has to be a full tunnel: one that
  carries only its own /24 makes `own` block, correctly, and the
  full-tunnel check fails.
- The settings app in the VM's GNOME session through a daemon stop and
  start: "Daemon unavailable · state unknown", everything greyed, back by
  itself. But it asked the daemon every second while it was gone, and the
  kit's worker printed each failure as a traceback (7 in 6 s; into the
  journal when started from the desktop). `_fetch` returns the `GLib.Error`
  now and the retries back off from 1 to 30 s; the name watch brings the
  window back (on the VM 4 s after the start, no traceback). `gui`: two
  checks, both failing on the old code. 877 → 879 checks.
- Extension: ACTIVE in the VM's Shell, no JS error through the outage. Its
  menu was not looked at: no screenshot of the Shell over SSH.

### 2026-12-18 — 0.3.4: hand the old DNS link back when names move

kiwi-server's session ran 0.3.3 on office-1 behind mango (gateway 1.2.2):
the fallback note and the return into the tunnel both passed. After the
return, `resolvectl` showed enp1s0 still holding the resolver and `~.` with
"Default Route: no", so names went both ways. Older than the fallback: the
same happened in 0.3.2 whenever the tunnel came up after lookups had
started on the LAN link.

- `Dns.served` (`runtime.dns_served`, persisted like `dns_links`): the
  links we gave our resolvers. `apply()` restores NetworkManager's settings
  on every other one before it takes them out of the default route; `~.`
  outranks "Default Route: no".
- A record from 0.3.3 has no such list: on the first apply after a start,
  a touched link that carries `~.` counts as served, once.
- Lab (`netgateway`): hand-back on the way into the tunnel, on the
  fallback and on the return, and the 0.3.3 leftover cleaned once and not
  again. 872 → 877 checks.
- On hardware (kiwi-server's session, office-1 behind mango, the daemon
  checked against the tag): with a session, only the network's tunnel
  carries the resolver and `~.`; with no session for about 5 minutes, the
  note appears and the uplink takes both, while the tunnel keeps its server
  but no domains; with the session back, after about 50 s, the uplink is
  NetworkManager's own again. Names resolved in each step. The one-time
  cleanup of a 0.3.3 leftover ran only in the lab: on office-1 the leftover
  was already gone before the update.

### 2026-12-18 — 0.3.3: names through the gateway while the network's tunnel has no session

kiwi-server's session ran 0.3.2 on kiwi2 VMs (gateway mango, a managed
desktop behind it): steps 1–4 of the gateway checklist passed, and the
control page logged the desktop's own VPN address. But only after a fix on
the gateway: with mango as the LAN's default route, the desktop's WireGuard
packets to the master's endpoint went into mango's own tunnel and were
dropped, so kiwi-internal never handshook (14,800 bytes out, 0 in), and with
every lookup inside it nothing resolved. Every kiwi-server gateway had that
drop; its fix ships with kiwi-modules later, and 0.3.2 was already Latest.

- `Net.wg_silent()`: no peer ever handshaked, or a keepalive peer has none
  within `WG_REJECT_SEC` (180 s). A quiet peer without keepalive is idle,
  not dead. Unreadable or not WireGuard: not silent.
- `_pick_dns_network` (full) and `_apply_open` (network) put the resolvers
  on the gateway's uplink while the tunnel is silent (`ev.dns_detour`); the
  rules do not depend on the DNS link there. Status detail says so.
- `Service._tunnel_changed()`: a session comes and goes without a link,
  address or route event, so the reconcile loop compares `ks.watch` every
  tick, and while silent sends one lookup for "." bound to the tunnel
  (`Net.nudge`) so a peer without keepalive tries a handshake.
- Lab: `wg show <if> latest-handshakes|persistent-keepalive` answered from
  `FAKE["wg"]`; ten `wg_silent` cases in `classify`; the fallback, the
  nudge, the return and network mode in `netgateway`. `probe(dev=)` sends
  the way resolved does (IP_UNICAST_IF), which is what proves the gateway
  path while kiwi-home holds the mesh route. 850 → 872 checks.
- Not on hardware yet. A session that worked and then broke is caught only
  for a peer with persistent keepalive (asked kiwi-server whether its
  client config sets one).

### 2026-12-18 — 0.3.2: the fix plan of 2026-12-18 worked through, and the gateway report

Every item of the plan, each reproduced by a test first. 767 checks before,
850 after (`tests/run.sh`).

- Saves: `Config.save()` records whether the file was replaced (`last_save`)
  and a sticky `unsaved` reason; `Config.change()` makes requested edits all
  or nothing. Arm, Disarm and SetMode are never refused for a full disk. Lab:
  monkeypatched `os.replace` / folder fsync in `failclosed`, and the real
  service on a read-only bind mount in `dbus`.
- Found on the way: `nft_apply` gave up when it could not write
  `/run/kiwi-killswitch.nft`, so a full or read-only `/run` loaded no
  ruleset at all, the lockdown included. nft reads stdin now.
- CLI: one embedded PyGObject helper (`python3 -I`) for every call; no more
  sed over gdbus's GVariant text or gdbus's argument parser. `netdbus` round
  trips apostrophes, parentheses, quotes, commas and backslashes.
- GTK: `_reconcile_list` puts ticks and the network switch back when the
  answer is unchanged; `_on_only_net` ignores values equal to the daemon's
  (an `Adw.SwitchRow` notifies after the refresh that set it). Name watch,
  `_offline`, no blocking check at launch. Teardown hooks `unrealize` and
  `close-request`: GTK 4 emits `destroy` only at dispose, which never came
  while Python held the window, so the old unsubscribe never ran.
- Extension: `in-panel` property for the panel icon, unknown state when the
  name is gone, refresh on menu open, `network_default` in the menu key,
  `split_route` wording. `ext` runs a second gjs pass with no daemon until it
  prints WAITING.
- Installer: a custom icon missing after a plain uninstall is made again by
  the kit's own `icon.apply`; group `install`. `tests/run.sh` checks it can
  build a namespace first (exit 3 when not) and lists skipped groups.
- Owner's report, 2026-12-18: on a gateway's LAN in `full`, group-limited
  services failed. kiwi-server's session: groups are VPN subnets, enforced by
  source address (masters' firewalls, nodes' nginx); a gateway MASQUERADEs
  LAN clients to its own VPN address. Fix agreed with it (option a): NetConn
  keeps the network's connection up on a gateway's LAN with never-default,
  `Eval.mesh_tun`, the full ruleset accepts it for `mesh` only, DNS on its
  link when the resolvers are in the mesh. Lab: `netgateway`, `rulesets`.
  Not run on hardware: the dev VM did not answer (no ARP reply) that day.
- kiwi-server (asked its session, 2026-12-18): nothing there parses the CLI
  or calls D-Bus; its agent writes `network.json` (`clientagent.py`,
  `killswitch_policy()`); 38 policies from that code, own and managed, pass
  `NetworkPolicy.parse`. Open on its side: two masters give a desktop two
  connections, the file names one (a version 2 question).

### 2026-11-28 — 0.3.0: a Kiwi network's policy

kiwi-killswitch enforces a Kiwi network's per-computer policy, which
kiwi-server's client agent writes to `/etc/kiwi-killswitch/network.json`
(the contract: [network.md](../docs/network.md); the design: ARCHITECTURE.md, "A Kiwi
network's policy"). Without the file nothing changes: the 195 checks from
before pass unchanged, and `netabsent` checks that no NetworkManager connection
is touched and no setting refused.

- Three modes, DNS following them: `full` (the kill switch, the network's
  gateways standing in on their LAN, matched on IP and any of several MACs),
  `network` (open; the mesh only through the network; every name to its
  resolvers, which carry its blocklist), `off`. The person's pick is kept
  across reboots, among the file's modes. The first draft (PR #6) had `vpn`,
  `split` and `dns`; the owner found two "network-ish" modes that differed only
  in DNS unreadable, so they became one, and the draft's words are refused.
- **Only its networks** (fifth round), asked for by the owner: for a person's
  own VPN that carries only some networks, a per-connection switch — its
  networks only through it, its domains to its resolver, the rest direct; the
  connection is read, never changed. `WriteSplit`/`ListSplit`, status `split`,
  `split_subnets`, `split_domains`, CLI `split`, a switch in Quick Settings.
  Also: such a VPN without the switch was reported "protected via …" while
  everything else was blocked; the status now says "blocking" and why. Lab
  group `ownsplit`; on hardware a split step in `hw-network.sh`.
- **Every setting audited** (fourth round): each setting in `SETTABLE` in each
  case, no file / `own` / `full` / `network` / locked, is now a lab check
  (`netsettings`, 117 checks) and a table in network.md. Against the daemon
  before the audit 6 cells failed: in `network` mode `bypass_subnets`,
  `allow_lan` and `mgmt_subnets` did nothing (the mesh block dropped them),
  `hardening` gave forwarded traffic no rules at all, and picking a mode from
  Off did not start the deadman. Fixed. The Quick Settings menu became one
  list again: the network as an entry with an "Only the network" switch, your
  own connections, Off.
- **The file adds, it does not take away.** The second cut refused the
  person's own settings under any file and offered only the network's modes:
  a computer that joined a network lost its own VPN, nodes and DNS without
  being asked. The owner said so plainly. Now `own` (never in the file) is the
  standalone kill switch with the person's settings, and with `off` it is
  always available unless the file is locked; the settings are refused only
  when locked. Quick Settings shows the network's modes, the person's own
  connections, then Off; the app keeps every page. Also fixed: the status kept
  naming the network's connection after the file went away while disarmed.
- `locked`: SetMode (`own` too), Disarm, Arm with another connection, the
  settings of `own` and the hole-opening settings are refused with a reason;
  the deadman does not disarm. `--panic`
  sets the policy aside by its hash until the network sends a new one.
- A bad file is refused as a whole, the last good policy stays (kept in
  `config.json`), the reason is in the journal and the status.
- The one exception to "never drive a connection": the network's own, through
  `NetConn` (never-default, dns-search, mesh routes, autoconnect, up/down).
- D-Bus `SetMode`; CLI `kiwi-killswitch mode full|network|own|off`.
  `install.sh uninstall --purge` keeps `network.json`.
- Tests: 10 `net*` groups (real nftables and traffic in namespaces, small
  stand-ins for NetworkManager's profile and resolved's domains) and `ext`, the
  first test of the extension: the real `extension.js` under gjs against the
  real daemon. It found a bug on its first run (a refusal notification read
  "true"). 419 checks, also on the test box.
- **Tested on real hardware** (the test box, Bluefin 44, NetworkManager 1.56,
  a clone of a real Kiwi WireGuard connection, the real LAN gateway):
  `tests/hw-network.sh`, which runs docs/verify.md §20 by itself, 33 of 33 checks.
  Its first runs found three daemon bugs, fixed here:
  1. On a gateway's LAN the tunnel came up anyway: the daemon set autoconnect
     on, and NetworkManager starts such a profile the moment the flag is set.
     Autoconnect is now off while a gateway stands in.
  2. After the daemon re-activated the connection, NetworkManager's own push
     to resolved could land after ours and remove `~.`; nothing re-asserted it
     until the 5-minute resync. The reconcile tick now checks it.
  3. A connection still down after the 30-second wait was not asked for again
     until some event came along; a timer comes back now.
  Also: a mode picked for a network is forgotten when its file goes.

Not verified on hardware: the Internet through the network's tunnel in `full`
mode (the test network's master did not forward the test box's traffic, so the
check passed as "blocked", the other allowed outcome); the extension and the
app by eye in a GNOME session.

### 2026-10-28 — 0.2.3: the kiwi-icons icon

The settings app had a generic theme icon (`channel-secure-symbolic`), and
kiwi-updater's explorer drew a placeholder tile until PR #1 shipped kiwi-icons'
`svg/classic/kiwi-killswitch.svg` (kiwi-icons 162cbb1) as
`data/kiwi-killswitch.svg` and named it in `ICON=`. This finishes what that PR
left out: the icon is installed into hicolor under the app id,
`eu.kiwinetwork.KiwiKillSwitch`, as kiwi-updater does with its own, so the
desktop entry, the hicolor icon and the window all agree and GNOME can match a
running window to its launcher. Nothing is fetched at install time. The user-scope installer puts it into hicolor and refreshes the
caches; uninstall removes it. `tests/run.sh gui` checks that the four places
agree and that the file renders. Checked on the test box: GTK resolves the
name to the installed SVG.

The Quick Settings toggle keeps its symbolic state icons on purpose — in the
panel the icon *is* the status (open padlock, closed padlock, warning, error).

### 2026-10-05 — 0.2.2: what delivering 0.2.0 through kiwi-updater showed

0.2.0 was installed on the test box by `kiwi update` (kiwi-updater 2.0.0, both
halves, the system half through its passwordless wrapper). It worked — and it
said "the daemon is not answering" while doing so.

- **The installer called its own CLI by name.** The passwordless path runs the
  root installer through pkexec, which resets PATH to `/usr/sbin:/usr/bin` — no
  `/usr/local/bin`. The readiness check could therefore never succeed: ten
  seconds of waiting, then a warning that reads like a dead kill switch, on
  every update. The daemon had been up and enforcing the whole time. Our own
  tools are called by full path now.
- **A false "network drifted" line fifteen seconds after every start**, and
  after every arm: the first reconcile tick had no snapshot to compare against
  and called that drift. It takes its baseline quietly.

Checked before tagging: the installer under pkexec's PATH (1.9 s, no warning),
no drift line after a restart, 191 checks in `tests/run.sh`.

**There is a `v0.2.1` tag and it is identical to `v0.2.0`.** It was created on
the wrong commit: the release command chained a "no private addresses in the
diff" check that exits non-zero when it finds nothing, so the commit before it
never ran — and the tag and push after it, on their own lines, did. A published
tag is not something to move quietly, so it stays, and these fixes are 0.2.2.

### 2026-10-05 — 0.2.0: a review pass, and what it found

A full read of the code, checked against the journals of two machines that had
been running 0.1.0, then against the test box and an isolated lab. Every item
was reproduced before it was fixed and re-tested after. The lab is now in the
repo — `tests/run.sh`, 188 checks, no root — because the earlier harnesses lived
in a scratch directory and were gone when they were needed.

**Armed, with nothing blocking**

1. **A typo in a setting removed the firewall.** `allow_in_ports = "22 99999"`,
   or a netmask-style subnet, passed our checks (`"99999".isdigit()`,
   `ipaddress` accepting `/255.255.0.0`), was rejected by nft — and so was the
   hard-block fallback, which embedded the same value. On the test box:
   `armed=true, enforcing=false`, traffic flowing, the CLI printing "armed". The
   boot unit failed the same way. Values are now validated when set and
   sanitised again when emitted, and below the hard block there is a lockdown
   built from no setting at all.
2. **Any exception inside `apply()` left `armed` saved, no table, and status
   reading "disarmed"** — then crashed the daemon on its next start. One
   malformed endpoint hostname did it (`getaddrinfo` raises `UnicodeError`, not
   `OSError`). `apply()` no longer raises; it ends in a block and says so.
3. **An unreadable `config.json` booted unprotected, silently.** A file that
   failed to parse was treated as "no config". It now falls back to the last
   good copy, and without one the machine is treated as armed. Saves are
   fsynced.
4. **Our own unit pulled in a service that flushes the ruleset.**
   `Wants=nftables.service` started Fedora's unit on machines that had it
   disabled; its stop action is `nft flush ruleset`. Both machines' journals
   showed the order at shutdown: NetworkManager, our daemon, then the flush.
5. **A bridge, bond or VLAN uplink could become the "tunnel".** `is_tunnel()`
   meant "no sysfs device", which is true of all three. Tunnels are now
   identified positively, and uplinks are their own class.

**Holes wider than they needed to be**

6. **The DoH exception was open to every process, always** — even with only
   literal-IP endpoints, where DoH is never used. An ordinary user's
   `curl https://1.1.1.1/dns-query` was answered from the real address while the
   switch said "blocking everything". Now: root only, and only while a hostname
   endpoint needs resolving with no tunnel up.
7. **The endpoint rule was address-only**, so anything to the VPN server's
   address left around a dead tunnel. Now limited to the tunnel's protocol and
   port, parsed from the connection (WireGuard, OpenVPN incl. per-remote ports
   and proxies), with the address-only rule as the fallback when unknown.
8. **DoH certificates were not verified, on a premise that was false.** The
   public resolvers carry IP SANs; verification works against the bare address.
   The "cross-check against the cache" the old comment described never existed.
9. **`allow_lan` believed the network about what the LAN is.** A `/1` lease
   became `ip daddr 0.0.0.0/1 accept`. Private ranges only now.
10. **The resolver had an interface-less accept rule even when it was reached
    through the tunnel**, and the tunnel's own subnets were accepted on *any*
    interface (for OpenVPN that included `fe80::/64`). Both gone.

**Lockouts, and things that could not work**

11. **The management rule was never restored once it was gone** — the daemon
    asked its saved record whether the rule existed. A reboot while armed was
    enough to lose it; with a full tunnel that cut SSH. Now checked against the
    kernel on every apply, the off-link pin included.
12. **IPv6 endpoints were unreachable**: the output chain dropped neighbour
    discovery, so no IPv6 next hop could be resolved.
13. **A MAC-bound node could not be recognised behind our own block**: the MAC
    was learned by pinging the gateway, and the block dropped the ping. One raw
    ARP request now.
14. **Guests could send to an allowed LAN and never hear back** at `strict`:
    the forward chain had no rule for the replies.

**Trust boundary**

15. **`WriteNode` put the node's resolver into the ruleset as typed.** With a
    newline in it, any `wheel` process could write arbitrary nft statements as
    root, and with `include` read root-only files through the journal. Interface
    names were also written between quotes unchecked.

**Churn**

16. **A full re-apply every 15 seconds on any DHCP machine.** The reconcile
    snapshot included the lease countdown. 145 of the test box's 392 logged
    applies were this. Each one reset the drop counters, flushed the resolver
    cache and signalled the front-ends — and the Shell extension answered every
    signal with two *synchronous* D-Bus calls inside the compositor. The
    snapshot ignores lifetimes; an apply that changes nothing reloads nothing,
    flushes nothing and signals nobody; the extension is fully asynchronous.

**What the UI said**

17. **Node mode was shown as a green "Protected"** in the app and with the
    closed padlock in the extension, although the internet is open in that mode
    — and with no node on the network it also blocked all lookups while saying
    "DNS forced to the node". Status now carries one word, `state`, that all
    three front-ends switch on, and node mode says what it is.
18. **`kiwi-killswitch arm` printed "armed" and exited 0 when nothing was
    enforced.** It reports the outcome and fails when there is none.
19. **OpenVPN conflicted with itself.** With a plugin VPN up, NetworkManager
    lists two active entries: the connection (`riseup-ovpn`, type vpn, on the
    uplink) and a generated one for its tun device (`tun0`, type tun). The
    second was reported as `conflicting tunnel: tun0` — on the connection it
    belongs to — and offered in the list as something to tick. Found the first
    time OpenVPN was actually the protected connection end to end. A tun that
    no active VPN owns still counts. The same pass fixed connection names
    containing a colon, which `nmcli -t` escapes and we split in the wrong
    place.
20. **The toggle did not notice the daemon stopping or coming back** — an
    update restarts it — and went on showing its last answer. It watches the
    bus name now.

For kiwi-updater 2.0.0: `install.sh uninstall --purge` (`KIWI_PURGE=1`) removes
the saved settings as well, and an uninstall that finds the daemon dead runs its
panic path first, so resolver overrides and management rules do not outlive it.

Also: `Restart=always` (a lost bus connection ends the process with SIGTERM,
which `on-failure` treats as clean); the selected connection is reported while
disarmed; stale "profile" wording removed; three unused helpers removed; the
PyGObject deprecation warnings at start are gone.

Re-verified on the test box (Bluefin 44) with the new build: 50 s armed and idle
— zero applies, zero signals, counters intact; the management rule deleted by
hand and restored on the next sync; DoH and the VPN server's other ports
unreachable while blocking; bad values refused at `set`; WireGuard up while
armed with the narrowed endpoint rule, traffic through the tunnel, killed at the
link level, back; **a reboot while armed** — block 140 ms before NetworkManager,
management rule restored, MAC-bound node recognised, `nftables.service` no
longer started.

Then, with a renewed RiseupVPN certificate: **OpenVPN as the protected
connection, end to end** — armed first, connected over TCP/1194 through the
per-port endpoint rule (`Initialization Sequence Completed`), `protected via
tun0`, exit address in France, lookups through the tunnel's resolver, the admin
LAN still on the uplink; `tun0` taken down at the link level → blocking, named
as an NM/kernel disagreement, control request dropped. `--panic` run while
armed left a clean, disarmed machine. `uninstall --purge` while armed, invoked
with kiwi's environment, left nothing behind and DNS working; reinstall and a
restored config came back armed.

The extension **loads and runs in GNOME Shell 50.3** (state ACTIVE, no JS errors
in the session journal) and its code was driven under gjs against the live
daemon through arm, disarm and a daemon restart.

Not verified, and why:

- **The extension and the settings app by eye.** They run; nobody has looked at
  the toggle in a panel or clicked through the app since the changes.
- **The settings app by hand.** `tests/run.sh gui` builds the real window on a
  headless display for every state the daemon can report, and every page.

### 2026-10-01 — the settings app, redesigned

The connection list is now the front page: one checkable row per VPN with a
state pill (PROTECTING / CONNECTED / OFF), under a hero card that states the
answer in one word and one colour (green protected, red NOT PROTECTED, amber
blocking, grey off). Conflicting tunnels and provisional paranoid hardening
moved to an `Adw.Banner`. Nav rows gained icons. A small stylesheet keyed to
libadwaita's named colours, so it follows the user's theme and accent.

Single selection is enforced by hand rather than with a radio group, because a
radio group cannot express "none" — a real choice when a trusted node is
standing in for the VPN.

Verified by rendering the window and looking at it (`shoot_x11.py`), not by
reading the code.

**Operational note that cost a round:** `sudo ./install.sh install` updates only
the daemon. The settings app and extension are the *user* scope. Updating one
and not the other leaves a new daemon driving an old UI.

### 2026-10-01 — dropped the profile layer

The first cut modelled every setting as belonging to a named profile. That was
the wrong shape and the user said so plainly: the point of the application is
picking **which VPN connection is protected**, and profiles put bookkeeping in
front of it — to the point where DNS could not be set at all until a profile
existed.

Now there is one live configuration and one flat settings namespace. The VPN
connection list sits on the settings app's front page with a radio button per
connection, and in the Quick Settings menu. `SetPending`/`Apply` staging is
unchanged — that part was asked for and works. Removed: `ListProfiles`,
`GetProfile`, `WriteProfile`, `DeleteProfile`, `active_profile`, `auto_profile`,
per-node `profile` field. Added: `trusted_node` and `auto_node` as plain
settings, and `GetConfig` now reports only what is *in effect* (staged values
come from `GetPending`), because a `config` listing that showed unapplied values
as live would recreate the confusion staging exists to prevent.

Re-verified on the test box after the refactor: fail-closed with the VPN down,
auto-sync on VPN up, the one-VPN rule (`riseup-ovpn` still could not establish
and was named in `conflicts`), staging, and a full disarm restore.

### 2026-10-01 — v0.1.0, built and verified on hardware

Daemon (`daemon/kiwi-killswitchd`, ~1000 lines): `Config` (staged + active,
persisted runtime ownership), `Resolver` (DoH, stdlib DNS wire codec), `Net`,
`Eval`/`Profile`, `Firewall` (inet output/input/forward + netdev egress), `Dns`,
`KillSwitch`, `NMMonitor`, `LinkMonitor`, reconcile, `Service` (D-Bus).
Plus the gdbus CLI, GTK4 settings app, GNOME Quick Settings extension, bus
policy, two systemd units, dual-scope installer.

Verified on **Bluefin 44.20260929 at the test machine** against real WireGuard
(`id-bluefin-dev`) and real OpenVPN (`riseup-ovpn`), with firewalld active:

- fail-closed with no VPN (HTTPS, HTTP, ICMP, raw TCP, DNS all blocked; admin
  path alive)
- auto-sync on VPN up, exit IP `the machine's real address` → `the VPN's exit address`, confirmed by
  `wg transfer` counters and `ip route get`
- tunnel killed at link level → no leak, and status names the NM/kernel
  disagreement
- one-VPN rule: `riseup-ovpn` could not establish while armed for WireGuard; no
  `tun0` ever appeared; reported as `conflicts`
- DNS: queries resolved `-- link: id-bluefin-dev`; a packet at the LAN resolver
  hit the backstop
- second uplink (macvlan, stealing the default route at metric 10) could not leak
- forward chain: container reached the internet at `standard` with the host
  blocked; blocked at `strict`
- netdev egress: raw `AF_PACKET` frame left the machine at `strict`, was dropped
  at `paranoid`, with the inet counter at 0 in both cases
- paranoid watchdog auto-reverts when not confirmed
- trusted node satisfied a profile; a wrong MAC broke trust immediately
- external `nft delete table` → `NOT PROTECTED` instantly, re-asserted next tick
- `firewall-cmd --reload` did not remove our tables
- reboot: boot unit finished 370 ms before NetworkManager started
- disarm restored nftables, DNS and routes completely

Local harnesses (no root, no network changes): 31 ruleset variants generated and
loaded under `unshare -rn`; config/profile/DNS-selection logic; the full D-Bus
surface driven over the session bus.

### 2026-10-01 — two more found on a two-uplink machine

8. **A trusted node on a second uplink was invisible.** `_match_node()` asked
   `Net.default_gw()`, which returns only the *lowest-metric* default route.
   With two NICs up — coming back onto the node's LAN while a tether or a NAT
   uplink is still connected — the node's route is frequently not the winner,
   so the node was never recognised, the switch fell back to demanding the VPN,
   and the other uplink's WAN carried traffic. Reported from the field, then
   reproduced on the test box with `enp7s0` (libvirt NAT) alongside `enp1s0`
   (gateway `the node's gateway address`, the real node). Now every default route is checked,
   routes through a tunnel are skipped, and whether the kernel actually prefers
   that uplink is reported separately as `node_not_preferred`.
9. **Route preference was judged by metric.** Metrics are not the authority:
   policy rules outrank them (this box has a Tailscale rule at priority 5270),
   and NetworkManager rewrites metrics on reactivation — observed going from
   `20106` to `106` minutes apart on the same link. `Net.route_dev()` now asks
   the kernel's FIB with `ip route get` against a TEST-NET address, which sends
   no packets.
10. **`ip route del <prefix>` deleted the wrong route — and cut the admin LAN.**
    `_del_mgmt_routes()` issued a bare prefix delete. When our pin is already
    gone (NM reapplied, link bounced, machine rebooted) that matches the
    kernel's own on-link route instead, so the startup cleanup removed
    `192.168.0.0/16` and the test machine dropped off its LAN mid-install.
    Pins are now recorded with gateway, device and an explicit metric, and
    deleted exactly; a record from an older version is dropped without touching
    the routing table, because there is no safe way to delete it.

11. **A libvirt/podman bridge is not a tunnel, but `is_tunnel()` says it is.**
    `is_tunnel()` works by "no backing device in sysfs", which is right for
    spotting a tunnel and also true of every bridge. `routed_via_tunnel()`
    therefore answered *yes* for a NAT'd VM's own subnet, so putting that subnet
    in `mgmt_subnets` — the documented way to let a VM reach the host's DHCP and
    DNS — would have pinned the VM network out the physical NIC and severed the
    host from its guests. `Net.is_onlink()` now refuses to pin any attached
    network, which protects the admin LAN for the same reason.

12. **A full tunnel swallowed the management subnet, and the session died.**
    A VPN installs a policy rule sending everything into its own table, so a
    connected route in `main` is never consulted and an on-link admin LAN ends
    up inside the tunnel. The old code tried to fix this by pinning the subnet
    `via <gateway>`, which is wrong for an attached network — and once the
    on-link guard (11) correctly stopped doing that, nothing kept the LAN out of
    the tunnel at all, so bringing a VPN up cut SSH. Every management subnet now
    gets `ip rule add to <subnet> lookup main priority 90`, which restores the
    connected route without touching any route; the `via <gateway>` pin is kept
    only for subnets that are genuinely off-link. Measured in a namespace:
    without the rule `ip route get the admin workstation` answers `dev wg0 table
    52241`; with it, `dev lan0`, while `1.1.1.1` still goes to the tunnel.

14. **A trusted node and the selected VPN could both be up, and the node won.**
    The node matched first and became the exit, while the connected VPN quietly
    owned the default route — so every packet left on an interface the ruleset
    did not permit and everything was blocked. Connecting your VPN made things
    strictly worse. The exit is now whichever path the kernel is *actually*
    routing through, with the tunnel preferred when neither matches. Verified on
    the test box: `trusted node m1` before the VPN comes up, `protected via
    id-bluefin-dev` after, with the admin LAN staying on `enp1s0` throughout.

13. **`dns_path` reported "blocked" when DNS was working.** With
    `dns_mode=system` on a network that is not a trusted node, the daemon
    deliberately stops steering resolved and leaves NetworkManager's
    configuration standing. With a full tunnel up that points resolved into the
    tunnel, and the nft backstop sits *after* the exit accept — so lookups
    resolve, and still cannot reach the local network's resolver. Reported as
    `fallback` now — it uses the resolver the tunnel provides and says the
    network is not trusted. Leaving it unsteered also worked, but resolved then
    kept retrying local resolvers the backstop was dropping, costing a timeout
    per lookup. `unmanaged` remains for the case where the tunnel pushes no DNS
    at all.

### Measured: what each subnet setting actually does

Asked in the field, so it was answered with rules rather than prose. Same
subnet, a NAT'd guest built with veth + netns + masquerade (the shape libvirt
gives a VM):

| setting | rules | guest → a host service |
|---|---|---|
| `bypass_subnets` | `ip daddr … accept` in output and forward | blocked |
| `mgmt_subnets` | the above plus `ip saddr … accept` in **input** | HTTP 200 |

Guest → internet returned the VPN exit address in both cases, i.e. forwarded
out the tunnel and still covered. `allow_lan` is `bypass_subnets` with the
on-link subnets filled in automatically — same mechanism, same direction.

### `auto_node` now overrides a specific pick

With a node named in `trusted_node`, turning on `auto_node` previously did
nothing — the name filter still applied. A switch labelled "accept any trusted
node" that silently does nothing is worse than either behaviour, so it now
means what it says and the settings app greys out the picker while it is on.

### Bugs found by testing and fixed — do not regress

1. **Bus policy denied root.** Only group `wheel` could call the daemon, so
   `install.sh`'s readiness check and — much worse — `install.sh uninstall`'s
   `disarm` failed *silently*, and root had no TTY recovery. Root now has send
   access; it grants nothing new, since root can already rewrite the config.
2. **Object registered after the name was claimed.** The bus grants the name
   immediately, so a client watching for it could call in the gap and get
   "object does not exist at path". Register the object first, then request the
   name.
3. **`iface_up()` never returned False.** `ip link show <dev> up` exits 0 with no
   output for a device that is down. A downed tunnel keeps its address, so it
   still resolved as the exit and status reported "protected" while nothing was.
   Parse the interface flags instead.
4. **Node trust was inferred, not opted into.** Any profile was satisfied by any
   configured node that happened to be the gateway — so being on a known LAN
   silently disabled the VPN the user had selected. Trust now requires the
   profile to name the node.
5. **The paranoid watchdog never fired.** It was re-armed on every apply, and
   apply runs on every link event and reconcile tick, so the deadline was
   perpetually postponed. Set once, and left alone while running.
6. **Runtime-owned state was in memory only.** The daemon restarts on failure and
   across reboots; a restart orphaned the resolved overrides and pinned routes,
   so disarm left `enp1s0` with `Default Route: no` and DNS broken system-wide.
   Now persisted under `runtime` in the config and cleaned up at startup.
7. **`resolvectl revert` is not a clean undo.** It drops NetworkManager's servers
   too and NM never re-pushes them, not even on `nmcli device reapply`. `clear()`
   now restores NM's own answer, read from `nmcli device show`.
8. EAPOL (`ether type 0x888e`) added to the netdev chain — `wpa_supplicant` sends
   it via `AF_PACKET`, so WPA-Enterprise could not associate at all.
9. CLI dict formatting produced unbalanced quotes; `nodes` was unformatted.
10. Status kept stale `mode`/`hardening`/`profile` after disarm.

## Next

- [ ] The points of the outside review of 2026-12-29 that 0.8.2 leaves open.
      They are kept in a private list until each is fixed and released.
- [ ] Run `tests/hw-network.sh` against a network whose master forwards the
      test box's traffic, so `full` mode is seen carrying the Internet through
      the tunnel, not only blocking. Look at the toggle and the app in a GNOME
      session while a policy is in place.
- [ ] kiwi-server's agent: for `full` mode the network's connection needs a peer
      with `AllowedIPs 0.0.0.0/0` (the kill switch does not change peers), and
      IPv6 mesh subnets need IPv6 enabled on the profile.
- [ ] Confirm the repo/org name and D-Bus name before first publish. Currently
      assumed: `github.com/derlocke-ng/kiwi-killswitch`,
      `eu.kiwinetwork.KillSwitch`, extension `kiwi-killswitch@kiwi-network.eu`.
- [ ] Click through the GTK app and the GNOME extension in a real desktop
      session. Every page is built automatically (`tests/run.sh gui`) and the
      extension has been driven under gjs with stubbed shell modules, but
      neither has been driven by hand.
- [ ] **Make a hostname endpoint usable while armed.** The daemon already has
      the verified answer; the missing half is getting it to the VPN client,
      which asks the system resolver. Candidate: a managed, clearly marked block
      in `/etc/hosts`, written while armed and removed on disarm. It touches a
      system file, so it wants a decision, not a drive-by.
- [ ] Decide whether the deadman should also arm on `Apply`, and whether it
      should survive a daemon restart. Today it covers `arm` only and is lost
      on restart.
- [ ] Test with a genuine second physical NIC (the macvlan test is a good proxy,
      not the real thing) — ideally wifi + ethernet, or a USB tether.
- [ ] Test a kiwi-node that actually is the default gateway and does tunnel
      (the node's gateway address / .251), rather than the LAN router standing in for one.
- [ ] Exercise the DoH resolver against a real hostname endpoint. Certificate
      verification against 1.1.1.1, 9.9.9.9 and 8.8.8.8 was checked from the
      test box; the lookup itself has still only run against fakes.
- [ ] IPv6 on a real network. The lab covers an IPv6 endpoint over a veth
      (handshake, neighbour discovery); the test LAN is v4-only.

## Known limits

- Paranoid mode ties the netdev chain to NICs that exist at apply time. A NIC
  appearing later is covered by the inet layer until `LinkMonitor` rebuilds.
- Trusted-node MAC binding does not stop an on-link attacker forging a MAC.
- A VPN with a **hostname endpoint cannot reconnect while armed** unless
  `dns_mode=custom`: we permit the address, but the client resolves the name
  through the system resolver, which is blocked while no tunnel is up.
- `dns_mode=custom` reaches its resolver **outside the tunnel** while the tunnel
  is down. Deliberate — see the point above — and worth DoT.
- A trusted node saved **without a MAC** is matched on its gateway address alone.
- Any `wheel` process can disarm without a password. That is what "no prompt,
  ever" means; the bus policy is the boundary.
- Node mode (`mode=node`) is not leak protection and the UI says so. Neither
  is a Kiwi network's `network` mode.
- A network's `network` mode steers this computer only: forwarded
  traffic (containers, VMs) is not forced to the network's resolvers.
- `install.sh uninstall` on a locked computer goes through `--panic`, which sets
  the network's policy aside; a reinstall stays off until the network sends a
  new file.
- Two enforcers fight. Do not run this alongside `nova-killswitch` / `nova-vpn`.
