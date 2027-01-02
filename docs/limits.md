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
switch's tables. If a program ever does (restarting `nftables.service`
removes all tables), the kernel tells the daemon, and it loads them again at
once, within a fraction of a second.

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
- **A second router on a trusted gateway's LAN is not a way out.** Add the
  networks behind it under Always-Allowed Destinations. For IPv6 the gateway
  has to be the IPv6 router too, with the same MAC address; otherwise there is
  no IPv6 there, and programs use IPv4.
- **A LAN that is swapped behind a switch looks unchanged to this computer.**
  The network card keeps its link, so nothing tells the kill switch. If the
  new LAN's router has the trusted gateway's address but another MAC address,
  the kill switch notices within about a minute: this computer has to ask for
  the address again first. If the MAC address is copied as well, it does not
  notice; on a Kiwi network with several masters, the network's agent can, by
  repeating its check.
- **Allow the Local Network** means private ranges only. A network that
  calls a public range "local" is not believed. Add such a range under
  Always-Allowed Destinations if you really mean it.
- `paranoid` filters the network cards that exist when the rules are loaded.
  A card that appears later is covered by the other layers until the rules
  are loaded again.
- The `node` mode, and a Kiwi network's `network` mode, are not leak
  protection, and the toggle and the app never show them as protected.
- A Kiwi network has known gaps of its own: [Known gaps](network.md#known-gaps).
- **A WireGuard connection's own state is not a kill switch question.** Its
  interface stays up when its server stops answering. The status then says
  "has no WireGuard session … so nothing gets through"; the kill switch keeps
  blocking. For a connection without persistent keepalive it can tell only
  when there has never been a session: such a connection is quiet whenever
  there is nothing to send.

## Two network cards

NetworkManager tests each network card's Internet access every five minutes,
with a request it sends out of that card. While the kill switch is armed it
drops that request, because it would leave from your real address.
NetworkManager then marks the card "limited" and adds 20000 to the metric of
its default route.

On a computer with one card this changes nothing. With two cards that both
have a default route (Ethernet and Wi-Fi, a docking station, a phone shared
over USB), both lose 20000, and their own metrics decide again which one
carries traffic, including the VPN's own packets to its server. If that is
the card you did not mean, and that network cannot reach the server (it
blocks VPNs, needs a login page, or is a Kiwi gateway that sends its LAN's
traffic into its own tunnel), the VPN has no session and the kill switch
blocks everything. The status says so (see above).

Give the card the VPN should use the lower route metric, for example
`nmcli connection modify "<its connection>" ipv4.route-metric 50` and then
reconnect it, or disconnect the other card while you rely on the kill switch.

When the kill switch lets a card out again (disarmed, a trusted node, **Only
its networks**, a Kiwi network's `network` mode), it asks NetworkManager to
test again at once, so the penalty does not last until the next test.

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
  Only the lookups and the certificate check against 1.1.1.1 and 8.8.8.8 were
  tested, from the workstation.
- A trusted kiwi-node that really tunnels. The tests used the LAN's router in
  its place.
- A kiwi-hotspot with real Wi-Fi.
