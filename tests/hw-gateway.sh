#!/usr/bin/env bash
# A trusted gateway as the way out, on real hardware: docs/verify.md §22.
#
#   sudo tests/hw-gateway.sh
#
# For a TEST machine only, with the installed daemon. It trusts the gateway of
# the default route (address and MAC) for the length of the test, arms, and
# checks that traffic leaves through that gateway and through nothing else on
# its LAN. The "other router" is the same machine under a made-up address (a
# fixed neighbour entry), so without the kill switch every one of these paths
# really delivers; the script checks that first. Every check prints PASS or
# FAIL; exit status 1 if one failed. On every exit the node, the routes and
# the settings it changed are put back and the switch is left disarmed, as it
# has to be at the start. A 15-minute safety net runs the installed daemon's
# --panic if the script dies.
set -uo pipefail

CLI=/usr/local/bin/kiwi-killswitch
DAEMON=/usr/local/sbin/kiwi-killswitchd
PREV=/usr/local/sbin/kiwi-killswitchd.gwprev
UNIT=ks-gw-panic
NODE=ks-hw-gateway
NS=ks-hw-box
OTHER4=1.0.0.1                    # answers HTTPS, and nothing else here uses it
OTHER6=2606:4700:4700::1001

die()  { printf 'hw-gateway: %s\n' "$*" >&2; exit 2; }
say()  { printf '\n== %s\n' "$*"; }
pass=0 fail=0
check() {
    local what=$1; shift
    if "$@" >/dev/null 2>&1; then printf '  PASS  %s\n' "$what"; pass=$((pass + 1))
    else printf '  FAIL  %s\n' "$what"; fail=$((fail + 1)); fi
}
not()     { ! "$@"; }
field()   { "$CLI" status 2>/dev/null | sed -n "s/^$1 = //p"; }
conf()    { "$CLI" config 2>/dev/null | sed -n "s/^$1 = //p"; }
is()      { [[ "$(field "$1")" == "$2" ]]; }
wait_is() { local end=$((SECONDS + $3)); while (( SECONDS < end )); do is "$1" "$2" && return 0; sleep 1; done; is "$1" "$2"; }
call()    { gdbus call --system -d eu.kiwinetwork.KillSwitch -o /eu/kiwinetwork/KillSwitch -m "eu.kiwinetwork.KillSwitch.$1" "${@:2}"; }
web()     { curl -s -o /dev/null --max-time 5 "$@"; }
boxed()   { ip netns exec "$NS" curl -s -o /dev/null --max-time 5 "$@"; }
resolves() { timeout 10 resolvectl query --cache=no example.com; }

[[ $EUID -eq 0 ]] || die "run it with sudo"
is armed false || die "the kill switch is armed; disarm it first"
is pending 0 || die "there are staged changes; apply or revert them first"
[[ -e /etc/kiwi-killswitch/network.json ]] && die "this machine is on a Kiwi network"
read -r gw dev < <(ip -4 route show default | awk '/via/ {for (i = 1; i < NF; i++) if ($i == "dev") {print $3, $(i+1); exit}}')
[[ -n ${gw:-} && -n ${dev:-} ]] || die "no IPv4 default route through a gateway"
ping -c1 -W1 "$gw" >/dev/null 2>&1
mac=$(ip neigh show "$gw" dev "$dev" | awk '{for (i = 1; i < NF; i++) if ($i == "lladdr") print $(i+1)}')
[[ -n $mac ]] || die "cannot learn the MAC of the gateway $gw"
# an address on this LAN nobody has, for the "other router"
other=$(python3 -c 'import ipaddress,sys; n=ipaddress.ip_interface(sys.argv[1]).network; print(n.broadcast_address - 3)' \
        "$(ip -4 -o addr show dev "$dev" scope global | awk '{print $4; exit}')")
ssh_conn=${SSH_CONNECTION:-} pid=$$
while [[ -z $ssh_conn && $pid -gt 1 ]]; do
    pid=$(ps -o ppid= -p "$pid" | tr -d ' '); [[ -n $pid ]] || break
    ssh_conn=$(tr '\0' '\n' <"/proc/$pid/environ" 2>/dev/null | sed -n 's/^SSH_CONNECTION=//p')
done
if [[ -n $ssh_conn ]]; then
    client=${ssh_conn%% *}
    python3 -c 'import ipaddress,sys; c=ipaddress.ip_address(sys.argv[1]); sys.exit(not any(c in ipaddress.ip_network(n) for n in sys.argv[2].split()))' \
        "$client" "$(conf mgmt_subnets)" || die "over SSH from $client, which mgmt_subnets does not cover"
    [[ "$(ip route get "$client" | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -1)" != "$dev" ]] ||
        die "the SSH session uses $dev, which this test disconnects"
fi

old_node=$(conf trusted_node) old_auto=$(conf auto_node) old_vpn=$(conf vpn) old_dns=$(conf dns_mode)
old_fwd=$(sysctl -n net.ipv4.ip_forward)
con=$(nmcli -g GENERAL.CONNECTION device show "$dev")
other_router() {   # on|off: OTHER4 through a router that is not the gateway
    if [[ $1 == on ]]; then ip neigh replace "$other" lladdr "$mac" dev "$dev" nud permanent; ip route replace "$OTHER4/32" via "$other" dev "$dev"
    else ip route del "$OTHER4/32" 2>/dev/null; ip neigh del "$other" dev "$dev" 2>/dev/null; fi
}
on_link() {        # on|off: OTHER4 claimed to be a device on this LAN
    if [[ $1 == on ]]; then ip neigh replace "$OTHER4" lladdr "$mac" dev "$dev" nud permanent; ip route replace "$OTHER4/32" dev "$dev"
    else ip route del "$OTHER4/32" 2>/dev/null; ip neigh del "$OTHER4" dev "$dev" 2>/dev/null; fi
}
cleanup() {
    set +e
    say "cleaning up"
    other_router off; on_link off
    ip -6 route del "$OTHER6/128" 2>/dev/null; ip -6 addr del fd00:5e::2/64 dev "$dev" 2>/dev/null
    ip netns del "$NS" 2>/dev/null; nft delete table ip ks_hw_nat 2>/dev/null
    sysctl -qw "net.ipv4.ip_forward=$old_fwd"
    "$CLI" disarm >/dev/null 2>&1
    call SetPending trusted_node "$old_node" >/dev/null; call SetPending auto_node "$old_auto" >/dev/null
    call SetPending vpn "$old_vpn" >/dev/null; call SetPending dns_mode "$old_dns" >/dev/null
    call Apply >/dev/null
    call DeleteNode "$NODE" >/dev/null
    [[ "$(nmcli -g GENERAL.STATE device show "$dev")" == 100* ]] || nmcli -w 20 connection up "$con" >/dev/null
    systemctl stop "$UNIT.timer" >/dev/null 2>&1; systemctl reset-failed "$UNIT.service" >/dev/null 2>&1
    rm -f "$PREV"
    echo "  $(field state); trusted_node '$(conf trusted_node)', vpn '$(conf vpn)'"
    echo; echo "passed $pass, failed $fail"
    (( fail == 0 )) || exit 1
}
cp -p "$DAEMON" "$PREV" || die "cannot copy the daemon"
systemd-run --quiet --on-active=900 --unit="$UNIT" "$PREV" --panic || die "cannot set the safety net"
trap cleanup EXIT

say "without the kill switch, every path delivers ($gw on $dev)"
check "the Internet" web https://1.1.1.1
other_router on; check "through another router" web "https://$OTHER4"; other_router off
on_link on;      check "as a device on this LAN" web "https://$OTHER4"; on_link off
ip netns add "$NS"
ip link add ks-hw0 type veth peer name eth0 netns "$NS"
ip addr add 10.213.7.1/24 dev ks-hw0; ip link set ks-hw0 up
ip -n "$NS" addr add 10.213.7.2/24 dev eth0; ip -n "$NS" link set eth0 up; ip -n "$NS" route add default via 10.213.7.1
sysctl -qw net.ipv4.ip_forward=1
nft -f - <<NFT
table ip ks_hw_nat { chain post { type nat hook postrouting priority 100; ip saddr 10.213.7.0/24 oifname != "ks-hw0" masquerade; }; }
NFT
check "a container" boxed https://1.1.1.1
other_router on; check "a container, through another router" boxed "https://$OTHER4"; other_router off

say "armed, with the gateway as the trusted node"
call WriteNode "{'name': '$NODE', 'ip': '$gw', 'mac': '$mac', 'dns': ''}" >/dev/null || die "cannot save the node"
for kv in "trusted_node $NODE" "auto_node 0" "vpn " "dns_mode system"; do call SetPending "${kv%% *}" "${kv#* }" >/dev/null; done
call Apply >/dev/null
"$CLI" arm >/dev/null
check "recognised" wait_is state trusted-node 15
check "the Internet" web https://1.1.1.1
check "names" resolves
check "the gateway itself" ping -c1 -W2 "$gw"
check "a container" boxed https://1.1.1.1
other_router on
check "not through another router" not web "https://$OTHER4"
check "...nor for a container" not boxed "https://$OTHER4"
other_router off
on_link on; check "not to a range claimed to be on this LAN" not web "https://$OTHER4"; on_link off
ip -6 addr add fd00:5e::2/64 dev "$dev" nodad; ip -6 route add "$OTHER6/128" dev "$dev"
start=$(date +%s%N)
check "no IPv6" not web "https://[$OTHER6]"
check "...refused at once" test $(( ($(date +%s%N) - start) / 1000000 )) -lt 500
ip -6 route del "$OTHER6/128"; ip -6 addr del fd00:5e::2/64 dev "$dev"

say "the card goes and comes back"
nmcli -w 20 device disconnect "$dev" >/dev/null
check "blocked without the gateway" wait_is state blocking 20
check "...nothing gets out" not web https://1.1.1.1
nmcli -w 30 connection up "$con" >/dev/null
check "recognised again" wait_is state trusted-node 30
check "...and the Internet is back" web https://1.1.1.1
