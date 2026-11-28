# kiwi-killswitch — verification runbook

The sequence below is what was actually run against a Bluefin 44 test machine.
Every check states what the *correct* answer is, because several of them look
like failures when they are working.

## Before you start

**Set the admin path first, or arming will cut your session.** The established
rule is pinned to the exit interface, so an SSH connection from a subnet that is
not in `mgmt_subnets` is dropped the moment you arm. That is correct
kill-switch behaviour; it is also how you lock yourself out of a remote box.

```bash
kiwi-killswitch set mgmt_subnets 192.168.0.0/16
kiwi-killswitch set allow_in_ports 22
kiwi-killswitch apply
```

**Put a dead-man switch on a remote machine** before the first arm:

```bash
sudo systemd-run --on-active=300 --unit=ks-panic \
    /usr/local/sbin/kiwi-killswitchd --panic
# cancel once you are satisfied:
sudo systemctl stop ks-panic.timer
```

`--panic` stops the daemon, drops both tables, removes the management rules,
puts DNS back, clears the armed flag and starts the daemon again disarmed. When
you are about to **replace** the daemon, copy the installed one aside first and
point the timer at the copy — a safety net that runs the code under test is not
one. Before a **reboot** while armed, make it a real unit with `OnBootSec=240`
instead: a transient timer does not survive the reboot.

Run `tests/run.sh` before any of this. It needs no root and no hardware, and it
is much cheaper to find a regression there.

Do **not** leave stale `sleep N; disarm` loops running. A forgotten one firing
mid-test produces a convincing false "leak" reading, because a disarm really does
restore the real address.

## 1. It is loaded and honest

```bash
kiwi-killswitch status          # armed=true, enforcing=true
sudo nft list table inet kiwi_ks
sudo nft list table netdev kiwi_ks_egress   # paranoid only
```

`armed` is intent; `enforcing` is read from the kernel on every status call. If
they ever disagree the UI must say `NOT PROTECTED` — that state is the dangerous
one, because it looks safe.

## 2. Fail-closed with the VPN down

Arm with no VPN running. All of these must fail, and the admin path must survive:

```bash
curl -s --max-time 6 https://ifconfig.me     # must time out
ping -c1 -W2 1.1.1.1                          # must fail
getent hosts example.com                      # must fail
ping -c1 -W2 <your admin host>                # must SUCCEED
```

## 3. The tunnel comes up

Bring the VPN up yourself (`nmcli connection up <name>`; over SSH this needs
`sudo`, polkit refuses a non-local session). Within a debounce interval and with
no further action:

```bash
kiwi-killswitch status      # exit_iface = <tunnel>, detail = protected via ...
curl -s https://ifconfig.me # the VPN's address
```

## 4. The leak test

```bash
curl -s ifconfig.me                       # note the address
sudo nmcli connection down <your-vpn>
curl -s --max-time 5 ifconfig.me          # must TIME OUT
```

**Do not judge this by comparing exit IPs.** If your LAN already egresses through
the same gateway as your VPN, a tunnelled and an untunnelled request return the
same address and the test proves nothing. Use interface counters instead:

```bash
sudo wg show <iface> transfer     # before and after
ip route get 1.1.1.1
```

## 5. The tunnel dies at the link level

This is the regression test for the "I have to re-trigger it" class of bug. It is
the *normal* way WireGuard and OpenVPN fail, and it emits **no NetworkManager
signal** — NM and the GNOME panel will both still show the VPN as connected.

```bash
sudo ip link set <tunnel> down
curl -s --max-time 5 ifconfig.me      # must time out, immediately
sleep 5
kiwi-killswitch status
```

Expected: `exit_iface` empty, and detail naming the discrepancy —
`NetworkManager still shows '<vpn>' as connected, but its tunnel interface is
down`. If status still claims `protected via <tunnel>`, the liveness check has
regressed.

## 6. Only one VPN

With the switch armed for VPN A, start VPN B. B must fail to establish (its
endpoints are not permitted), the exit must not move, and status must name it:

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

Every link other than the chosen one must show `Default Route: no`. Send a packet
at a resolver that is *not* the chosen one and watch the backstop counter rise:

```python
python3 -c "
import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.settimeout(3)
s.sendto(b'\x00\x01\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x07example\x03com\x00\x00\x01\x00\x01',
         ('<a LAN resolver>',53)); print(s.recv(512))"
```

`PermissionError` is the pass condition.

## 8. A second uplink appears

The wifi-to-5G case. Create one and let it try to take the default route:

```bash
sudo ip link add link <nic> name mvl0 type macvlan mode bridge
sudo ip link set mvl0 up
sudo ip addr add <free LAN address>/16 dev mvl0
sudo ip route add default via <gw> dev mvl0 metric 10   # steal priority
curl -s --max-time 8 --interface mvl0 https://ifconfig.me   # must be blocked
ping -c1 -W2 -I mvl0 1.1.1.1                                # must be blocked
sudo nft list table inet kiwi_ks | grep ks-drop-out         # counter rising
```

Clean up with `sudo ip route del default dev mvl0 metric 10; sudo ip link del mvl0`.

## 9. Forwarded traffic (why `strict` is the default)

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
| `standard` | reaches the internet — the container bypasses the kill switch |
| `strict` | blocked; `ks-drop-fwd` counts it |

With the tunnel **up**, `strict` forwards the guest out through the tunnel and it
shares the host's exit IP. That is intended.

Clean up: `sudo ip netns del kstest; sudo ip link del ks-host; sudo nft delete
table ip ksnat; sudo sysctl -w net.ipv4.ip_forward=0`.

## 10. Raw sockets (why `paranoid` exists)

Write a frame straight to the device, bypassing the IP stack. Use an unrouted
destination such as `198.51.100.7` so nothing is disclosed.

```python
# see docs — a minimal AF_PACKET Ethernet+IP+UDP frame bound to the NIC
```

| hardening | result | `ks-drop-out` | `ks-drop-egress` |
|---|---|---|---|
| `strict` | frame leaves the machine | 0 | (no chain) |
| `paranoid` | `OSError: [Errno 105] No buffer space available` | 0 | rises |

The inet counter staying at 0 is the point: that layer never sees these packets.

## 11. Paranoid is provisional

```bash
kiwi-killswitch set hardening_confirm_sec 20
kiwi-killswitch set hardening paranoid
kiwi-killswitch apply
# wait without confirming
sleep 26
kiwi-killswitch status | grep hardening      # back to strict
```

`kiwi-killswitch confirm` within the window keeps it. Escalating into paranoid
again re-arms the deadline even for a setup confirmed before.

## 12. Someone removes the ruleset

```bash
sudo nft delete table inet kiwi_ks
kiwi-killswitch status      # enforcing=false, "NOT PROTECTED" — immediately
sleep 17
kiwi-killswitch status      # re-asserted
```

## 13. firewalld coexists

```bash
sudo firewall-cmd --reload
sudo nft list table inet kiwi_ks >/dev/null && echo survived
```

Our chains are at priority −10, firewalld's at 10. Both apply.

## 14. Trusted node, and spoofing it

With a node configured and named in `trusted_node`, the LAN uplink becomes the
exit and no VPN is needed. Then point the node's MAC at something wrong:

```bash
kiwi-killswitch status       # node cleared, exit_iface empty, traffic blocked
journalctl -u kiwi-killswitchd | grep MAC
```

## 15. It survives a restart, and a reboot

The daemon restarts on failure and across reboots, so anything it changed on the
running system must be remembered on disk, not in memory:

```bash
kiwi-killswitch arm
sudo systemctl restart kiwi-killswitchd
kiwi-killswitch disarm
resolvectl status <nic> | grep -E 'DNS Servers|Default Route'   # fully restored
curl -s https://ifconfig.me                                      # DNS works
```

A regression here is nasty: DNS breaks system-wide *after* disarming, with
nothing left that knows to undo it.

Reboot while armed and check the ordering:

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

## 17. Idle is idle

Armed, on a machine with a DHCP lease, touching nothing:

```bash
timeout 50 gdbus monitor --system --dest eu.kiwinetwork.KillSwitch | grep -c Changed   # 0
journalctl -u kiwi-killswitchd --since -50s | grep -cE 'applied|drifted'                # 0
sudo nft list chain inet kiwi_ks output | grep ks-drop-out      # counters keep counting
```

A re-apply every 15 seconds here means the network snapshot is unstable again —
look for something in `Net.fingerprint()` that changes by itself.

## 18. Bad input is refused, not stored

```bash
kiwi-killswitch set allow_in_ports '22 99999'     # an error naming the token, exit 1
kiwi-killswitch set mgmt_subnets 192.168.0.0/255.255.0.0 && kiwi-killswitch pending
                                                  # accepted, shown as 192.168.0.0/16
kiwi-killswitch revert
```

## 19. What can still be reached while blocking

Armed, no tunnel, no trusted node — as an ordinary user:

```bash
curl -m 6 -o /dev/null -w '%{http_code}\n' https://1.1.1.1/dns-query?name=example.com   # 000
curl -m 6 -o /dev/null -w '%{http_code}\n' https://<your vpn server>/                    # 000
sudo nft list chain inet kiwi_ks output | grep endpoint     # proto and port, not just an address
```

The first is the DoH bootstrap: it is for the daemon, and only while a hostname
endpoint needs resolving. The second is the VPN server on anything but the
tunnel's own port.

## 20. A Kiwi network's modes

`tests/hw-network.sh` runs this section by itself, on a **test** machine, as
root:

```bash
sudo tests/hw-network.sh <network's wireguard connection> <your own wireguard connection> [<the network's domain>]
```

It refuses to run while any WireGuard connection is up (its copy would clash on
the listen port), when the machine is already on a Kiwi network, and over SSH
unless `mgmt_subnets` covers the session and `allow_in_ports` opens its port.
Then, in this order:

1. A 30-minute safety net: a copy of the installed daemon runs `--panic` and
   `network.json` is removed. The old daemon's `--panic` does not know about the
   policy, and the new daemon would arm again from the file on restart.
2. This checkout's daemon is installed (system scope only).
3. The two connections are cloned to `ks-hw-net` (the network's) and
   `ks-hw-own` (the person's own), each with its own interface name; the
   originals are never changed.
   The policies are made from the clone: its DNS server, a `/16` of its address
   as the mesh, the default route's gateway with its real MAC second of two,
   plus a wrong-MAC, a locked and a broken variant.
4. Each check prints PASS or FAIL:
   - `off`: nothing loaded; the address the Internet sees is noted.
   - `full` on the gateway's LAN: state `trusted-node`, `ks-hw-net` not up
     and not set to connect by itself.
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
   - `network`: state `dns-only`; the Internet sees this machine's own address;
     the mesh routes into `ks-hw-net`; resolved sends every name there (`~.`);
     your management network and your hardening's forward chain apply;
     a lookup at 1.1.1.1 is dropped; a ping into the mesh out of the LAN
     interface is dropped and counted, and with `ks-hw-net` down a ping into
     the mesh is dropped and counted too.
   - `off` again: nothing loaded, `ks-hw-net` down, autoconnect off.
   - locked to `full`: `mode network`, `mode own`, `vpn ks-hw-own` and
     `disarm` are refused.
   - a broken file: refused with the reason in the status, `full` stays.
   - `--panic`: the policy is set aside, the switch off, nothing loaded.
5. On every exit: the policy and both clones are removed, the person's `vpn`
   setting is put back, the safety net is stopped, and the switch is left armed
   or disarmed as it was found. This checkout's daemon stays installed;
   without `network.json` it behaves as before.

The extension and the app are not part of it: look at them in a GNOME session
while a policy is in place.

## Recovery

The CLI needs no network, so a TTY is enough:

```bash
kiwi-killswitch disarm
```

If the daemon itself is gone or wedged, one command undoes everything:

```bash
sudo /usr/local/sbin/kiwi-killswitchd --panic      # or: kiwi-killswitch panic
```

On a Kiwi network (0.3.0 and later) `--panic` also sets the network's policy
aside until the network sends a different one; a locked computer comes out too.

By hand, if even that is not available:

```bash
sudo systemctl stop kiwi-killswitchd
sudo nft delete table inet kiwi_ks
sudo nft delete table netdev kiwi_ks_egress
sudo resolvectl revert <nic> && sudo resolvectl dns <nic> <your resolvers>
```

Clear the persisted intent so a restart does not immediately re-block:

```bash
sudo python3 -c "
import json; p='/etc/kiwi-killswitch/config.json'
d=json.load(open(p)); d['armed']=False; json.dump(d, open(p,'w'), indent=2)"
```
