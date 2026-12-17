# Limits

This page says where the kill switch stops: what it cannot run beside, its
known limits, what it does not protect against, and what has not been tested
yet. It is for administrators and security staff. [Security](security.md)
describes what it does protect against.

## Other firewalls on the same computer

**firewalld can stay on.** Its chains run at priority 10 and the kill
switch's at −10. A packet that one chain drops is dropped for good, while a
packet that one chain accepts still passes through the next one. So the kill
switch blocks what it must, and firewalld still filters everything the kill
switch lets through. `firewall-cmd --reload` does not remove the kill
switch's tables. If anything ever does, the daemon loads them again at its
next check, at most 15 seconds later.

Do **not** run the kill switch together with another kill switch
(`nova-killswitch`, `nova-vpn`). Two programs that each manage a table that
drops outgoing traffic work against each other.

Leave **`nftables.service`** alone if you do not use it. Fedora's unit runs
`nft flush ruleset` whenever it stops, which removes every table on the
machine, the kill switch's and firewalld's. The daemon notices and loads its
rules again, but there is no reason to open that gap.

## Known limits

- **A VPN with a hostname as its server cannot reconnect while the kill
  switch is armed**, unless `dns_mode` is `custom` ("A resolver I choose").
  The kill switch allows the server's address, but NetworkManager and OpenVPN
  look the name up themselves through the system resolver, which is blocked
  while no tunnel is up. Connections with an IP address as their server are
  not affected.
- **A resolver you choose is reachable outside the tunnel** while the tunnel
  is down. The point above relies on this. Turn on DNS-over-TLS for it.
- **A trusted node saved without a MAC address** is matched on its gateway
  address alone, and any network that hands out that address opens the kill
  switch.
- **Allow the Local Network** means private IPv4 ranges only. A network that
  calls a public range "local" is not believed. Add such a range under
  Always-Allowed Destinations if you really mean it.
- `paranoid` filters the network cards that exist when the rules are loaded.
  A card that appears later is covered by the other layers until the rules
  are loaded again.
- The `node` mode, and a Kiwi network's `network` mode, are not leak
  protection, and the toggle and the app never show them as protected.
- A Kiwi network has known gaps of its own: [Known gaps](network.md#known-gaps).

## What it does not protect against

The kill switch is not Tails or Whonix. It stops leaks at the network level.
It does nothing against browser fingerprinting, WebRTC, or a program that
deliberately sends data to its maker through the tunnel.

It is a personal tool and has not been independently audited.

## Not tested yet

These have not been tested on real hardware yet:

- IPv6 on a real network. The automated tests cover IPv6 in network
  namespaces; the test LAN has IPv4 only.
- A second physical network card. The tests used a virtual second uplink.
- Looking up a VPN server's name over DNS-over-HTTPS against a real server.
  Only the certificate check against 1.1.1.1, 9.9.9.9 and 8.8.8.8 was tested
  from the test machine.
- A trusted kiwi-node that really tunnels. The tests used the LAN's router in
  its place.
- A kiwi-hotspot with real Wi-Fi.
