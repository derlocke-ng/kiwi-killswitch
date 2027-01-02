# Changelog

Releases of kiwi-killswitch. The newest is on top; its heading is the
version in kiwi.manifest.

## 0.8.4 — 2027-01-02

Hardening, from a second outside review and our own tests, and the current
kit of kiwi-template. The update keeps your settings.

- **`disarm` and `panic` when the rules cannot be removed.** `disarm` ends
  with an error and the status says the rules still block; `panic` goes on to
  `--panic` instead of printing "disarmed". The daemon keeps trying to remove
  them, and keeps the management routes and DNS they need until it can.
  See [Recovery](docs/recovery.md).
- **Management ranges and the network's own range.** The rules for a wide
  management range now leave the network's own range out, as its routes
  already did. This holds for the answers of the way in on a locked
  computer and for the block at boot as well.
- **A locked computer shows the DNS-over-HTTPS servers and path as fixed** in
  the app, as the daemon already treated them.
- The rule that keeps an SSH session from before arming open is narrower.

- **The default DNS-over-HTTPS servers are 1.1.1.1 and 8.8.8.8.** 9.9.9.9
  filters what it answers, and no resolver that filters is a default. It also
  answers the kill switch's requests with an error now (HTTP 505). A setting
  that still has the old default, `1.1.1.1 9.9.9.9`, gets the new one. Any
  other value stays as it is.
- **An update waits for a new daemon that is still starting**, up to five
  minutes. One that stopped or was started again, or that still does not
  answer by then, is replaced by the previous version. The wait was 30
  seconds, so a slow computer went back to the previous version at every
  update. A daemon that hangs no longer stretches the wait. The rules stay in
  force throughout. See [Install](docs/install.md).
- **An update that cannot put the previous version back in full** (a full
  disk) keeps that version's files and says where. One that stops part-way,
  at a file it cannot write, says whether the previous version runs again.
  An uninstall whose rules cannot be removed stops before it deletes
  anything.
- An install that was stopped between swapping the app's old folder for the
  new one puts the old folder back first.
- The kit of kiwi-template 0.1.9 (kit 0.1.9): About credits kiwi-icons for the
  icon, and settings are written atomically.
- `tools/check-version.sh` checks that the version is the same in every file.
  The release check counts v1.2 and v1.2.0 as the same version.

## 0.8.3 — 2027-01-02

Hardening, from an outside review of 0.8.2 and our own list. The update keeps
your settings.

- **Off means off.** When the kill switch's rules cannot be removed, Disarm
  and `--panic` say so and keep it shown as blocking, instead of reporting
  "off".
- **A locked computer asks the default DNS-over-HTTPS servers.** The network's
  file has no setting for them, so `doh_servers` and `doh_path` take their
  defaults there. A value set before the lock is kept, but not used while the
  lock is in force.
- **Management ranges and the network's own ranges.** A wide management range
  no longer takes the network's own addresses off its tunnel. A management
  range that lies partly behind the VPN is now routed around it in full.
- **An SSH session through a way in that was open before arming stays up.**
- **Auto-connect switches VPN connections only**, never a Wi-Fi or cable
  connection chosen as protected.
- **Updates:** a new daemon that does not answer within 30 seconds is replaced
  by the previous version again, and no half-written file is left. An
  uninstall stops the daemon before it removes the rules.
- Link-local and multicast ranges of a VPN are no longer counted as networks
  of your own for *Only its networks*.

## 0.8.2 — 2027-01-01

Fixes from an outside review of 0.8.1. The update keeps your settings.

- **The settings and the rulesets are for root alone.** `config.json`, its
  copy and the rulesets in `/run` could be read by every user of the
  computer, and they name the network's gateways, servers and address ranges.
  They are mode `0600` now; the update changes the old files too, once more
  after the daemon restarts, since the old daemon saves until it stops. See
  [Install](docs/install.md).
- **A refused first network file holds the computer as it says.** While a
  network's file is refused and no good one came before, the settings the
  network decides, an own VPN, trusted nodes and Auto-connect cannot be
  changed, and a deadman timer does not turn protection off. Each refusal
  names the way out: root runs `kiwi-killswitch panic`. A file that says
  `"locked": false` refuses no setting. SSH from the management subnets
  keeps working while it holds, also with a VPN up beside it. See
  [Network](docs/network.md).
- **After root's panic, an administrator turns the network's protection back
  on** with the switch on the app's status card, where the network's file has
  a mode to turn on.
- **Leaving a trusted gateway's LAN closes the way in at once**, as it already
  closed the way out. The devices at home that a network allows through its
  node close at that moment too; before, they stayed open for a second or
  more.
- **An update from before 0.7.0 works on a Kiwi network with devices at
  home.** A setting of the wrong kind in the saved configuration is repaired
  instead of stopping the rules.
- Starting disarmed removes rules a previous run left behind.
- Turning protection off at the moment a network card's connection ends no
  longer leaves everything blocked under a status that says off.
- `kiwi-killswitch panic` run as root, with the daemon silent, runs the
  daemon's `--panic` itself. Before, on a system without `sudo`, `doas`,
  `run0` or `pkexec`, it only printed that command.
- A saved configuration that cannot be read, with a network file in force:
  the network's rules apply, and the status says that instead of "blocking".
- Also Restrict Inbound Replies (`strict_input`) holds while no tunnel is up.
- In node mode, lookups go to the node's resolver when it has one. Before,
  they could be sent to another resolver, which the node's rules dropped.
- Virtual machines and containers of this computer cannot ask a resolver on
  the LAN or a bypass subnet. Their lookups go through the tunnel.
- A computer held by a refused first file looks like a locked one in the
  settings app and in Quick Settings: nothing there can be changed, and the
  status card names the way out (`kiwi-killswitch panic` as root). A file that
  says `"locked": false` changes nothing there. The hardening page says Strict
  applies while it holds.
- In node mode the settings app no longer says that management networks do
  nothing.
- A gateway with an IPv6 address in the network's file is left out, and the
  status says so. It could never be matched. The rest of the file is used as
  before.
- A version 2 network in network mode sends names to a master with a WireGuard
  session when the preferred one has none, if that master has resolvers that
  can be asked. A master whose connection is down
  is looked for by its name, as one without a session is. Behind a trusted
  gateway it is not: there the network's agent may take it down.
- A node on a routed part of the home LAN is recognised.
- A management subnet wider than the LAN keeps its route out of the VPN, so
  SSH from a network behind the LAN's router keeps working. In node mode the
  management routes are kept in step too. Where the routing table already
  sends that same range into a tunnel at metric 90 or higher, that route is
  left alone.
- In full mode, the status while it waits for the network's connection says
  when a master is being looked for by its name.
- The boot block takes the answers of DHCP.
- OpenVPN servers separated by spaces are all used.
- Links of containers that are gone no longer pile up in the configuration.
- Paranoid: a missing egress table is noticed and loaded again.
- One of the daemon's watchers failing to start no longer stops the others.
- `install.sh` works where `$USER` is not set, and `--purge` keeps your own
  icons.

## 0.8.1 — 2026-12-26

- **Also Restrict Inbound Replies no longer takes the VPN down.** With
  `strict_input` on, the replies of the VPN's own server were dropped, because
  they arrive on the network card and not through the tunnel. Every VPN went
  dead while the status said protected. Nothing leaked. Now replies also come
  in from the places the kill switch lets traffic go around the tunnel: the
  VPN's server, the network's nodes, a resolver outside the tunnel and the
  bypass subnets. Only replies to connections this computer opened get in.
  See [Settings](docs/settings.md).

## 0.8.0 — 2026-12-26

For computers in a Kiwi network. Needs a later release of kiwi-server to
write the name.

- **A master whose address changed is found again by its name.** When no
  master answers, the kill switch looks up the name the network's file gives
  for the master's server, over DNS-over-HTTPS outside the VPN. Only its own
  lookups get out for that, to the DNS-over-HTTPS servers alone, so full tunnel
  stays closed for everything else. The status says what it found, for the
  network's agent, and the person reads that it is looking. See
  [A master that moved](docs/network-masters.md#a-master-that-moved).

## 0.7.0 — 2026-12-24

For computers in a Kiwi network. The first two need a later release of
kiwi-server.

- **At home, the VPN ends at your own node.** The VPN connection stays up all
  the time; on a LAN with one of the network's machines, that machine is its
  other end instead of the server on the Internet. The kill switch needs no
  trusted LAN for it: it lets only WireGuard's own packets out to the network's
  machines, and no other program gets there. See
  [At home through a node](docs/network-masters.md#at-home-through-a-node).
- **Other devices on the LAN are closed in full tunnel, at home too**, unless
  you allow them, or on a managed computer the network does (`lan_allow`). A
  device the network allows is open only at home, not at the same address on
  another LAN.
- **A new computer whose first network file cannot be used is closed.** The
  kill switch used to behave as if there were no file, so everything was open.
  Now only WireGuard gets out until a good file is here, which arrives through
  the VPN. A file that says `off` still leaves it off. See
  [A file that cannot be used](docs/network.md#a-file-that-cannot-be-used).
- `kiwi-killswitch status` ends with exit code 3 while the network's file is
  refused, and `network_refused` says whether the computer is closed or open.
- A version 2 file no longer needs `gateways`.

## 0.6.0 — 2026-12-24

- **Auto-connect.** When you turn it on, the kill switch turns your VPN off
  behind a trusted node, which tunnels for you already, and on everywhere else:
  on other Wi-Fi, another cable, mobile data. It happens by itself, and nothing
  leaves outside the node or the VPN while it changes. The switch is under your
  connection in Quick Settings, and in the app under *Trusted Node*. It is off
  by default, and without it the kill switch still never touches your
  connections. See [Auto-connect](docs/usage.md#auto-connect).

On a computer in a Kiwi network:

- **Auto-connect there is the network's.** Its agent switches the connections;
  the switch in Quick Settings appears once the network offers it, which needs
  a later release of kiwi-server. On a managed computer the network decides,
  unless it leaves the tunnel to the person. See
  [Auto-connect](docs/network.md#auto-connect).
- **The VPN may be off behind the network's gateway.** The gateway then carries
  everything, and when the computer leaves, nothing gets out until the VPN is
  up again. The kill switch does not bring it up there by itself.
- **A machine on the LAN is not taken for the master.** An agent can add the
  network's machines on the LAN to the VPN connection as WireGuard peers. The
  kill switch would have let WireGuard out to their LAN addresses on every LAN,
  also on one that nobody had checked, and such a machine hid that the master
  was gone. See
  [Other peers in a master's connection](docs/network-masters.md#other-peers-in-a-masters-connection).
- The guide says that a person's choice of the tunnel comes back when the
  network allows the choice again.

## 0.5.0 — 2026-12-22

For computers that a Kiwi network manages.

- **The network can leave the choice of the tunnel to the person.** With
  `"choice": true` in the network's file, the person switches between
  "everything through the network" and "only the network", and the rest stays
  locked: they cannot turn the kill switch off or use a VPN of their own. See
  [Leaving the choice to the person](docs/network.md#leaving-the-choice-to-the-person).
- **People without admin rights see the status on a managed computer**, in
  Quick Settings, in the app and with `kiwi-killswitch status`, and make that
  choice where the network allows it. All settings stay with administrators.
- **One app for everybody.** Root can install the settings app and the Quick
  Settings toggle once for all people on the computer. See
  [One copy for everybody](docs/install.md#one-copy-for-everybody).
- **Without admin rights, the toggle and the app no longer say that the daemon
  is not running.** They say that the kill switch is for administrators.

For everybody:

- **Virtual machines and hotspot guests get their address again.** With their
  network under Management Networks, as the guide says, a new guest still got
  no address while the kill switch was on: its first request comes from no
  address at all, and the rule did not match it. See
  [Virtual machines, containers and a shared connection](docs/usage.md#virtual-machines-containers-and-a-shared-connection).

## 0.4.6 — 2026-12-22

- **Deleted firewall rules are back at once.** When another program removed
  the kill switch's rules, for example a restart of `nftables.service`,
  traffic was not filtered until the next check, up to 15 seconds later. The
  kernel now tells the daemon, and it loads the same rules again within a
  fraction of a second.

## 0.4.5 — 2026-12-22

A security fix for everybody who uses a trusted kiwi-node or a network's
gateway; please update.

- **Another LAN with the same router address got traffic for about a
  second.** After a change from a trusted gateway's LAN to a LAN whose router
  has the same IP address, the old rules stayed until the kill switch had
  looked at the new network, and traffic could leave through that router. The
  gateway's rules now go the moment the network card loses its link or its
  address, and return when the gateway has been recognised again.
- **A cable that is out for a few seconds ends the trust in a network's
  gateway.** NetworkManager treats that as the same connection, so a check of
  the old LAN still counted for a new one.
- **A gateway that turns into another machine is noticed**, also when the LAN
  is swapped behind a switch and this computer keeps its link. See
  [Known limits](docs/limits.md#known-limits).
- A network with several masters can have up to 256 gateways and 64 ranges
  for each master ([The file](docs/network-masters.md#the-file)).
- `kiwi-killswitch status` shows the `version`.

## 0.4.4 — 2026-12-22

Security fixes; please update.

- **At a trusted kiwi-node or a network's gateway, traffic leaves only through
  that gateway.** Before, everything on that network card was let out, so
  another router on the same LAN, a forged route or a forged IPv6 router could
  carry traffic around it, from containers as well.
- **"Only its networks" blocks all of the VPN's networks while it is down.**
  The first network among the connection's own routes was left out, so traffic
  to it could leave over the LAN.
- **A locked computer ignores exemptions that were set before the lock**:
  Always-Allowed Destinations, Allow the Local Network, Standard hardening and
  the auto-disarm timer. They are kept, and count again when the lock ends.
- **SSH from the LAN to a locked computer is a setting of its own now.**
  Management Networks can be set there, and only let you in: the computer
  answers those networks on the open inbound ports and opens no connection to
  them. Only private networks are accepted. See
  [A locked computer](docs/network.md#a-locked-computer).
- **A LAN that uses the same addresses as your VPN's networks no longer opens
  them.** Devices on that part of the LAN cannot be reached; the status says
  so, and Always-Allowed Destinations can name them.
- **IPv6 through a trusted gateway**, when the gateway is the IPv6 router too:
  the kill switch compares the MAC addresses. Allow the Local Network covers
  the LAN's private IPv6 addresses, IPv6 management networks stay off the VPN,
  and the block at boot no longer stops IPv6 from finding its neighbours.
- **No more waiting for IPv6 that cannot work.** With a VPN that carries no
  IPv6, programs waited seconds for each site that has it. They are refused at
  once now, and use IPv4.
- Lists, values and trusted nodes have an upper limit. A trusted node's
  gateway address has to be IPv4.

## 0.4.3 — 2026-12-19

- **On a network with several masters, names no longer go to a master that
  cannot be reached.** The masters' connections usually have the same search
  domains. The kill switch left them on the connection that was not in use,
  and lookups for the network's own names went there alone: with that master
  away, none was found. Now only the master in use gets names, together with
  the domains its own connection sets, and another master gets just the
  `domains` the network file gives it. See
  [A network with several masters](docs/network-masters.md).
- **A connection gets its own search domains back.** After the kill switch
  was turned off, a connection with search domains of its own
  (`ipv4.dns-search`) stayed without them until NetworkManager next updated
  its name servers.

## 0.4.2 — 2026-12-18

- **The emergency way out no longer locks you out again.** When the kill
  switch could not save its settings, for example on a full or read-only
  disk, `--panic` removed the rules, said "done — this machine is NOT
  protected" and started the daemon again, which read the old settings and
  blocked everything within seconds. It now checks what is on the disk
  first. If a restart would block, the network stays open, the daemon stays
  stopped, and the command says why and ends with exit status 1. A reboot
  still blocks until the settings can be saved: make
  `/etc/kiwi-killswitch` writable and run `--panic` again. See
  [Recovery](docs/recovery.md#when-the-daemon-does-not-answer).
- `--panic` also says so, instead of "done", when the daemon does not start
  again.

## 0.4.1 — 2026-12-18

- **A gateway's check no longer survives a reboot.** NetworkManager numbers
  its connections from 1 again whenever it starts, so the record of the
  agent's check in a version 2 network file could match again after a
  reboot, on a LAN that copies the gateway's addresses, before the agent
  had checked anything. The record now also names NetworkManager's current
  run (`nm_invocation`), which is new after every reboot and every restart
  of NetworkManager; a record without it is refused. Found in the review of
  kiwi-server's agent.
- For the network's agent, the status now has each master's state
  (`network_master_states`) and whether a gateway is trusted, or why not
  (`network_gateway`).
- `kiwi-killswitch status` no longer shows those new, empty lines on a
  computer that is not on a Kiwi network.

## 0.4.0 — 2026-12-18

- **A Kiwi network with several masters.** Version 2 of the network's
  policy file names every master, each with its own connection, VPN ranges,
  resolvers and domains, and all of them may be up at once. The network's
  machine agent decides which one carries traffic, by the default route;
  the kill switch allows every master's connection out, so a switch between
  them changes no rules and opens nothing. Each master's own domains go to
  its own resolvers. With version 2 the kill switch changes none of the
  masters' connections: they are the agent's. See [A network with several
  masters](docs/network-masters.md).
- **Home is recognised by the network's own check.** With version 2, a
  gateway stands in for the masters only when the agent has checked that
  LAN, on that network card, in its current connection. Unplugging,
  reconnecting, resuming or joining other Wi-Fi ends that trust at once.
  Until the agent has checked again, only its check may reach the LAN: as
  root, to the address and port the file names.
- Version 1 files work exactly as before.

## 0.3.6 — 2026-12-18

- **The status says when the protected WireGuard connection has no
  session.** A WireGuard connection stays up when its server stops
  answering, and the toggle and the app went on saying "protected" while
  nothing got through: 18 minutes on the test machine. It now reads "…
  but *the connection* has no WireGuard session (its server is not
  answering), so nothing gets through", and the same for **Only its
  networks**. Still protected: nothing leaks. The note goes again about
  half a minute after the server answers.
- **Back to normal at once after disarming.** While armed, the kill switch
  blocks NetworkManager's Internet test on each network card, because it
  would go out from your real address. NetworkManager then ranks those
  cards lower, which lasted up to five minutes after disarming, and with
  two cards it could send traffic the other way. The kill switch now asks
  NetworkManager to test again whenever it lets a card out again: after
  disarming, on a trusted node, with **Only its networks**, or in a Kiwi
  network's `network` mode.
- The [limits](docs/limits.md#two-network-cards) say what two network cards
  mean for the VPN, and what to set.

## 0.3.5 — 2026-12-18

- **The settings app no longer fills the journal while the daemon is not
  running.** With its window open, it asked the daemon every second and
  logged each failed attempt as a full error report, for as long as the
  daemon was stopped. Now it asks less and less often, up to every 30
  seconds, logs nothing for it, and still shows the daemon's state again as
  soon as the daemon is back.
- The hardware test for a Kiwi network (`tests/hw-network.sh`) checks what
  0.3.2 to 0.3.4 changed on a gateway's network: the network's connection
  beside the gateway, names through the gateway while that connection has
  no WireGuard session, and names back inside it afterwards.

## 0.3.4 — 2026-12-18

- **Names go only into the network's connection again once it has a
  session.** When names moved from one network link to another (into the
  network's connection on a gateway's LAN, or back out to the gateway while
  that connection had no WireGuard session), the link they left kept the
  network's resolvers and its catch-all routing domain. systemd-resolved
  sends every name to a link with that domain, so lookups went out both
  ways. They only ever reached the network's own resolvers, and the
  firewall allowed nothing else, but names were not back inside the
  tunnel. The link they leave now gets NetworkManager's own DNS settings
  back. A link left in that state by 0.3.3 is put right once after the
  update.

## 0.3.3 — 2026-12-18

- **Names resolve again behind a Kiwi network gateway whose tunnel swallows
  ours.** Since 0.3.2 the network's connection stays up on a gateway's LAN
  and every name is looked up through it. A gateway that sends its LAN's
  traffic into its own tunnel also takes that connection's own packets, so
  WireGuard never got a session and no name resolved at all, while the
  status said "protected". Now, while WireGuard has no session on the
  connection, names go to the network's resolvers through the gateway (it
  is a permitted exit, so this opens nothing), and the status says "no
  WireGuard session on …". As soon as there is a session, names go back
  into the connection. Full and network mode; the firewall rules are the
  same either way.

## 0.3.2 — 2026-12-18

- **On a Kiwi network gateway's LAN, the network's services that are limited
  to some groups work again.** The gateway carried everything there, and it
  sends its LAN's traffic on with its own address, so the network saw the
  gateway instead of this computer: admin pages and other group-limited
  services refused it. Now the network's connection stays up there for the
  network's own addresses and name lookups only (never the default route),
  and the gateway carries the Internet. The kill switch allows that
  connection for the network's subnets and nothing else.
- **A full or read-only `/run` no longer means no firewall.** Rulesets were
  loaded from a file in `/run`, and when that file could not be written
  nothing was loaded at all, the lockdown fallback included. nft now gets the
  ruleset directly; the file is only a copy to read.
- **A change that cannot be saved is refused, not reported as done.** With a
  full or read-only disk, staging, Apply, Discard, nodes and "Only its
  networks" said they had worked, and the change was gone after the next
  restart. Now nothing changes and the reason is given. Arming still works on
  a full disk; the status field `unsaved` says what a restart would lose.
- **The command line keeps names exactly.** `list`, `config`, `split` and
  `vpn` mangled names with apostrophes, parentheses or quotes (`split on`
  saved a second entry under a quoted name). `set` and `vpn` now say
  `applied` instead of `staged` when `instant_apply` is on, and `pending`
  says `nothing staged`.
- **Quick Settings says when the daemon is not running** ("Not running —
  state unknown") instead of keeping its last answer, cannot be switched
  meanwhile, and comes back by itself. Opening the menu reads your
  connections again, so a new one shows up. Picking the network from Off
  follows a changed default. With **Only its networks** on but the connection
  still carrying everything, it no longer says "internet direct" (new status
  field `split_route`).
- **The app:** a refused choice is put back in the list and header; it opens
  while the daemon is restarting and picks it up when it returns, with
  nothing clickable meanwhile; it reads your connections again when it comes
  to the front; the hardening page marks the level in effect as IN USE and a
  staged one as STAGED; "No VPN" asks before applying other staged changes;
  an edited node's address shows in the picker; a node keeps its name when
  edited.
- **Reinstalling restores an app icon chosen in Preferences**, or falls back
  to the stock icon with a warning; it used to leave no icon.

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
