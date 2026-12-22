# Verify that it is leak-proof

This page is for whoever has to prove that a machine is protected. It lists
the checks in order, with the commands and the correct answer for each. It is
the sequence that was run on a Bluefin 44 test machine. Several checks look
like failures when they work, so every check says what the correct answer is.

For a quick check, run [the leak test](#4-the-leak-test). The checks need
`sudo` for `nft`, `nmcli` and `ip`; the kill switch itself is controlled
without a password.

## Before you start

**Set the admin path first, or arming will cut your session.** The rule for
established connections is pinned to the exit interface, so an SSH connection
from a subnet that is not in `mgmt_subnets` is dropped the moment you arm.
That is correct kill-switch behaviour, and it is also how you lock yourself
out of a remote machine.

```bash
kiwi-killswitch set mgmt_subnets 192.168.0.0/16
kiwi-killswitch set allow_in_ports 22
kiwi-killswitch apply
```

**Put a safety net on a remote machine** before the first arm. This timer runs
`--panic` after 300 seconds unless you stop it:

```bash
sudo systemd-run --on-active=300 --unit=ks-panic \
    /usr/local/sbin/kiwi-killswitchd --panic
# cancel once you are satisfied:
sudo systemctl stop ks-panic.timer
```

`--panic` stops the daemon, drops both tables, removes the management rules,
puts DNS back, clears the armed flag and starts the daemon again disarmed
([Recovery](recovery.md) has the details). When you are about to **replace**
the daemon, copy the installed one aside first and point the timer at the
copy: a safety net that runs the code under test is not one. Before a
**reboot** while armed, make it a real unit with `OnBootSec=240` instead,
because a transient timer does not survive the reboot.

If you work on the code, run `tests/run.sh` before any of this
([Development](development.md#tests)). It needs no root and no hardware, and a
regression is much cheaper to find there.

Do **not** leave old `sleep N; disarm` loops running. A forgotten one that
fires in the middle of a test produces a convincing false "leak" reading,
because a disarm really does restore the real address.

## 1. The kill switch is loaded

```bash
kiwi-killswitch status          # armed=true, enforcing=true
sudo nft list table inet kiwi_ks
sudo nft list table netdev kiwi_ks_egress   # paranoid only
```

`armed` is the intent. `enforcing` is read from the kernel on every status
call. If the two ever disagree, the user interface must say `NOT PROTECTED`.
That state is the dangerous one, because it looks safe.

## 2. Fail-closed with the VPN down

Arm with no VPN running. All of these must fail, and the admin path must
still work:

```bash
curl -s --max-time 6 https://ifconfig.me     # must time out
ping -c1 -W2 1.1.1.1                          # must fail
getent hosts example.com                      # must fail
ping -c1 -W2 <your admin host>                # must SUCCEED
```

## 3. The tunnel comes up

Bring the VPN up yourself (`nmcli connection up <name>`; over SSH this needs
`sudo`, because polkit refuses a session that is not local). Within a few
seconds, and with no further action:

```bash
kiwi-killswitch status      # exit_iface = <tunnel>, detail = protected via ...
curl -s https://ifconfig.me # the VPN's address
```

## 4. The leak test

```bash
kiwi-killswitch arm
curl -s ifconfig.me                       # note the address: your VPN's
sudo nmcli connection down <your-vpn>     # simulate a drop
curl -s --max-time 5 ifconfig.me          # must TIME OUT, not show your real IP
sudo nft list table inet kiwi_ks          # counters named ks-drop-* show what was blocked
```

**Do not judge this by comparing exit IPs.** If your LAN already sends its
traffic out through the same gateway as your VPN, a request through the
tunnel and a request outside it return the same address, and the test proves
nothing. Use the interface counters and the routing table instead:

```bash
sudo wg show <iface> transfer     # before and after
ip route get 1.1.1.1
```

## 5. The tunnel stops at the link level

This is the regression test for the kind of bug where the kill switch only
reacts after you trigger it again. A tunnel that stops at the link level is
the *normal* way WireGuard and OpenVPN fail, and it sends **no NetworkManager
signal**: NetworkManager and the GNOME panel both still show the VPN as
connected.

```bash
sudo ip link set <tunnel> down
curl -s --max-time 5 ifconfig.me      # must time out, immediately
sleep 5
kiwi-killswitch status
```

Expected: `exit_iface` is empty, and `detail` names the discrepancy:
`NetworkManager still shows '<vpn>' as connected, but its tunnel interface is
down`. If the status still says `protected via <tunnel>`, the check of whether
the tunnel is alive has regressed.

## 6. Only one VPN

With the switch armed for VPN A, start VPN B. B must fail to connect (its
servers are not allowed), the exit must not move, and the status must name B:

```bash
kiwi-killswitch status | grep conflicts
ip -o link show          # B's interface should never appear
```

## 7. DNS

```bash
kiwi-killswitch status | grep dns_path
resolvectl status | grep -E 'Link|DNS Servers|Default Route|DNS Domain'
resolvectl query example.com        # must report  -- link: <tunnel>
sudo nft list table inet kiwi_ks | grep 'dns backstop'
```

Every link other than the chosen one must show `Default Route: no`. Send a
packet to a resolver that is *not* the chosen one and watch the backstop
counter rise:

```python
python3 -c "
import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.settimeout(3)
s.sendto(b'\x00\x01\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x07example\x03com\x00\x00\x01\x00\x01',
         ('<a LAN resolver>',53)); print(s.recv(512))"
```

`PermissionError` is the pass condition.

## 8. A second uplink appears

This is the case of a computer that changes from Wi-Fi to a 5G connection.
Create a second uplink and let it try to take the default route:

```bash
sudo ip link add link <nic> name mvl0 type macvlan mode bridge
sudo ip link set mvl0 up
sudo ip addr add <free LAN address>/16 dev mvl0
sudo ip route add default via <gw> dev mvl0 metric 10   # take priority
curl -s --max-time 8 --interface mvl0 https://ifconfig.me   # must be blocked
ping -c1 -W2 -I mvl0 1.1.1.1                                # must be blocked
sudo nft list table inet kiwi_ks | grep ks-drop-out         # counter rising
```

Clean up with `sudo ip route del default dev mvl0 metric 10; sudo ip link del mvl0`.

## 9. Forwarded traffic (why `strict` is the default)

This builds a small container by hand: a network namespace connected to the
host, with its traffic masqueraded by the host.

```bash
sudo ip netns add kstest
sudo ip link add ks-host type veth peer name ks-guest
sudo ip link set ks-guest netns kstest
sudo ip addr add 10.77.0.1/24 dev ks-host && sudo ip link set ks-host up
sudo ip netns exec kstest ip addr add 10.77.0.2/24 dev ks-guest
sudo ip netns exec kstest ip link set ks-guest up
sudo ip netns exec kstest ip route add default via 10.77.0.1
sudo nft add table ip ksnat
sudo nft add chain ip ksnat post '{ type nat hook postrouting priority 100; }'
sudo nft add rule ip ksnat post ip saddr 10.77.0.0/24 masquerade
sudo sysctl -w net.ipv4.ip_forward=1
```

With the tunnel **down** and the host fully blocked:

| hardening | `ip netns exec kstest curl http://1.1.1.1` |
|---|---|
| `standard` | It reaches the Internet: the container bypasses the kill switch. |
| `strict` | It is blocked, and `ks-drop-fwd` counts it. |

With the tunnel **up**, `strict` forwards the guest's traffic out through the
tunnel, and it shares the host's exit IP. That is intended.

Clean up: `sudo ip netns del kstest; sudo ip link del ks-host; sudo nft delete
table ip ksnat; sudo sysctl -w net.ipv4.ip_forward=0`.

## 10. Raw sockets (why `paranoid` exists)

Write a frame straight to the network card, past the IP stack: a minimal
Ethernet, IPv4 and UDP frame sent through an `AF_PACKET` socket bound to the
card. Use a destination that is not routed, such as `198.51.100.7`, so
nothing is disclosed.

| hardening | result | `ks-drop-out` | `ks-drop-egress` |
|---|---|---|---|
| `strict` | The frame leaves the machine. | 0 | (no chain) |
| `paranoid` | `OSError: [Errno 105] No buffer space available` | 0 | rises |

That the `inet` counter stays at 0 is the point: that layer never sees these
packets.

## 11. Paranoid is provisional

```bash
kiwi-killswitch set hardening_confirm_sec 20
kiwi-killswitch set hardening paranoid
kiwi-killswitch apply
# wait without confirming
sleep 26
kiwi-killswitch status | grep hardening      # back to strict
```

`kiwi-killswitch confirm` within the time keeps it. Changing to `paranoid`
again starts the deadline again, even for a setup that was confirmed before.

## 12. The ruleset is removed

```bash
sudo nft delete table inet kiwi_ks; sleep 0.5; sudo nft list table inet kiwi_ks | head -3
kiwi-killswitch status      # enforcing=true
journalctl -u kiwi-killswitchd -n 5      # "our ruleset was deleted — loading it again"
sudo nft flush ruleset; sleep 0.5; sudo nft list table inet kiwi_ks | head -3
```

The rules are back both times.

`nft flush ruleset` also removes the tables of other programs. Bring
firewalld's back with `sudo systemctl restart firewalld`.

## 13. firewalld runs beside it

```bash
sudo firewall-cmd --reload
sudo nft list table inet kiwi_ks >/dev/null && echo survived
```

The kill switch's chains are at priority −10, firewalld's at 10. Both apply.

## 14. A trusted node, and a wrong MAC address

With a node configured and named in `trusted_node`, the LAN uplink becomes the
exit and no VPN is needed. Then change the node's MAC address in its entry to
a wrong one:

```bash
kiwi-killswitch status       # node cleared, exit_iface empty, traffic blocked
journalctl -u kiwi-killswitchd | grep MAC
```

## 15. A restart and a reboot

The daemon restarts on failure and across reboots, so anything it changed on
the running system must be remembered on disk, not in memory:

```bash
kiwi-killswitch arm
sudo systemctl restart kiwi-killswitchd
kiwi-killswitch disarm
resolvectl status <nic> | grep -E 'DNS Servers|Default Route'   # fully restored
curl -s https://ifconfig.me                                      # DNS works
```

A regression here is serious: DNS breaks for the whole system *after*
disarming, and nothing is left that knows how to undo it.

Reboot while armed and check the order in which the units started:

```bash
journalctl -b -o short-precise -u kiwi-killswitch-boot -u kiwi-killswitchd \
           -u NetworkManager | grep -E 'Starting|Finished|Started'
```

`kiwi-killswitch-boot.service` must **finish** before NetworkManager starts.

After the reboot, three more things have to be true:

```bash
ip rule | grep '^90:'                 # one line per management subnet — policy
                                      # rules do not survive a reboot; the daemon
                                      # has to notice and put them back
kiwi-killswitch status | grep state   # a MAC-bound trusted node is recognised
                                      # even though the boot block was in place
systemctl is-active nftables          # inactive, unless YOU enabled it: its stop
                                      # action is `nft flush ruleset`
```

## 16. Disarm restores everything

```bash
kiwi-killswitch disarm
sudo nft list tables | grep kiwi          # nothing
resolvectl status <nic> | grep 'Default Route'   # yes
ip route show                                     # no leftover pins
sudo cat /etc/kiwi-killswitch/config.json | python3 -c \
  'import json,sys; print(json.load(sys.stdin)["runtime"])'   # both lists empty
curl -s https://ifconfig.me
```

## 17. Nothing changes while the network is quiet

Armed, on a machine with a DHCP lease, touching nothing:

```bash
timeout 50 gdbus monitor --system --dest eu.kiwinetwork.KillSwitch | grep -c Changed   # 0
journalctl -u kiwi-killswitchd --since -50s | grep -cE 'applied|drifted'                # 0
sudo nft list chain inet kiwi_ks output | grep ks-drop-out      # counters keep counting
```

If the rules are loaded again every 15 seconds here, the daemon's snapshot of
the network is unstable again: look for something in `Net.fingerprint()` that
changes by itself.

## 18. Bad input is refused, not stored

```bash
kiwi-killswitch set allow_in_ports '22 99999'     # an error naming the token, exit 1
kiwi-killswitch set mgmt_subnets 192.168.0.0/255.255.0.0 && kiwi-killswitch pending
                                                  # accepted, shown as 192.168.0.0/16
kiwi-killswitch revert
```

## 19. What can still be reached while blocking

Armed, no tunnel, no trusted node, as an ordinary user:

```bash
curl -m 6 -o /dev/null -w '%{http_code}\n' https://1.1.1.1/dns-query?name=example.com   # 000
curl -m 6 -o /dev/null -w '%{http_code}\n' https://<your vpn server>/                    # 000
sudo nft list chain inet kiwi_ks output | grep endpoint     # proto and port, not just an address
```

The first is the DNS-over-HTTPS server the daemon uses to look up a VPN
server's name. It is open only to processes that run as root, as the daemon
does, and only while a server's name has to be looked up. The second is the VPN server on any port but the tunnel's
own.

## 20. A Kiwi network's modes

`tests/hw-network.sh` runs this section by itself, on a **test** machine, as
root:

```bash
sudo tests/hw-network.sh <network's wireguard connection> <your own wireguard connection> [<the network's domain>]
```

It refuses to run while any WireGuard connection is up (its copy would clash
on the listen port), when the machine is already on a Kiwi network, and over
SSH unless `mgmt_subnets` covers the session and `allow_in_ports` opens its
port. Then, in this order:

1. A 30-minute safety net: a copy of the installed daemon runs `--panic` and
   `network.json` is removed. The old daemon's `--panic` does not know about
   the policy, and the new daemon would arm again from the file on restart.
2. This checkout's daemon is installed (system scope only).
3. The two connections are cloned to `ks-hw-net` (the network's) and
   `ks-hw-own` (the person's own), each with its own interface name; the
   originals are never changed.
   The policies are made from the clone: its DNS server, a `/16` of its
   address as the mesh, the default route's gateway with its real MAC second
   of two, plus a wrong-MAC, a locked and a broken variant.
4. Each check prints PASS or FAIL:
   - `off`: nothing loaded; the address the Internet sees is noted.
   - `full` on the gateway's LAN: state `trusted-node`; `ks-hw-net` comes up
     beside the gateway, never as the default route; the mesh goes into it
     and the Internet to the gateway, and a transfer gets through. With the
     tunnel's server blocked by the test (no WireGuard session), the status
     says so and every name goes through the gateway; once the server is
     reachable again, names go back into `ks-hw-net` and the LAN interface
     has NetworkManager's own DNS settings again. Last, the daemon is
     restarted with the LAN interface left as 0.3.3 left it (the network's
     resolver and `~.`), and hands it back.
   - `own`: the person's `vpn` can still be set and applied; the switch
     protects `ks-hw-own`, not the network's connection; the network's
     gateway does not count; with `ks-hw-own` up it is the exit and the
     Internet never sees this machine's address; `ks-hw-net` stays down.
   - `own`, only its networks: the script sets its clone `ks-hw-own` to carry
     only its own network (never-default), as a person would. Without the
     switch the status says "carries only its own networks" and the Internet
     is blocked. With it: not a kill switch; the Internet sees this machine's
     own address; its network goes into `ks-hw-own`; only its domain goes to
     its resolver (no `~.`); its network cannot be sent out the LAN interface;
     the connection is not changed by the kill switch.
   - `full` with a wrong MAC: `ks-hw-net` comes up; the Internet sees the
     tunnel's address or nothing, never this machine's; nothing leaves through
     the LAN interface itself.
   - `network`: state `dns-only`; the Internet sees this machine's own
     address; the mesh routes into `ks-hw-net`; resolved sends every name
     there (`~.`); your management network and your hardening's forward chain
     apply; a lookup at 1.1.1.1 is dropped; a ping into the mesh out of the
     LAN interface is dropped and counted, and with `ks-hw-net` down a ping
     into the mesh is dropped and counted too.
   - `off` again: nothing loaded, `ks-hw-net` down, autoconnect off.
   - locked to `full`: `mode network`, `mode own`, `vpn ks-hw-own` and
     `disarm` are refused.
   - a broken file: refused with the reason in the status, `full` stays.
   - `--panic`: the policy is set aside, the switch off, nothing loaded.
5. On every exit: the policy and both clones are removed, the person's `vpn`
   setting is put back, the safety net is stopped, and the switch is left
   armed or disarmed as it was found. This checkout's daemon stays installed;
   without `network.json` it behaves as before.

The extension and the app are not part of it: look at them in a GNOME session
while a policy is in place.

## 21. A network with several masters

`tests/hw-masters.sh` checks version 2 of the policy file
([A network with several masters](network-masters.md)) with the installed
daemon, on a **test** machine, as root:

```bash
sudo tests/hw-masters.sh <a wireguard connection> <another, with a different server>
```

It refuses to run in the same cases as section 20. It clones both
connections (each with a listen port of its own), pins both servers to the
current uplink, and plays the network's agent:

1. One master is the default route, the other carries only its range. The
   status names the first; the Internet sees its address; the other has a
   WireGuard session; every name goes to the first's resolver and the
   other's domain to its own; both are exits in one rule.
2. The agent switches masters. The Internet sees the other address, the exit
   rule is unchanged, names follow, and an outgoing capture on every network
   card finds nothing but the masters' own packets and what you allow
   (SSH, your management and always-allowed networks).
3. The file gives no master any domains, both connections have the same
   search domain, and the master that is not in use loses its server. A name
   in that domain still resolves, the other connection has no domains, and
   gets its own back when the kill switch is turned off.
4. No master is the default route. The LAN's gateway is not trusted on its
   address and MAC alone; only the agent's check is open. With the agent's
   record for this card and activation it stands in. The card is then
   re-activated (unless the SSH session runs over it), and the trust ends at
   once.

On every exit the policy, the clones, the pinned routes and the safety net
are removed, and the switch is left armed or disarmed as it was found.

## 22. A trusted gateway, and nothing beside it

`tests/hw-gateway.sh` checks that a trusted node is the way out by its
address, and not its whole LAN. It is for a test machine whose default route
goes through a gateway with Internet access. Start with the kill switch
disarmed and, over SSH, from another network card than the one with the
default route:

```bash
sudo tests/hw-gateway.sh
```

It trusts the current gateway for the length of the test. First it shows that
every path delivers without the kill switch: the Internet, a route through
another router on the same LAN, an Internet address claimed to be a device on
this LAN, and the same from a container. Armed, only the path through the
gateway may work, for the computer and for the container. IPv6 through a
router that is not the gateway is refused at once; one with the gateway's MAC
address is let out. Then it disconnects the card, which has to block everything, and
connects it again. Expect only PASS lines. The node, the routes and your
settings are put back at the end.

## Recovery

If a check locks you out, [Recovery](recovery.md) has every way back, from
`kiwi-killswitch disarm` at a text console to removing the rules by hand.
