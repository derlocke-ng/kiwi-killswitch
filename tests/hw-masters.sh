#!/usr/bin/env bash
# A network with several masters (network.json version 2) on real hardware.
#
#   sudo tests/hw-masters.sh CONNECTION_A CONNECTION_B
#
# For a TEST machine only, with the installed daemon. Two WireGuard
# connections with different servers are cloned to ks-ms-a and ks-ms-b (the
# originals are never changed), each with a listen port of its own, and
# shaped the way kiwi-server's agent shapes a network's masters: one is the
# default route, the other carries only its range. The script plays the
# agent: it switches masters, records a check of the LAN, and re-activates
# the LAN to end it. Every check prints PASS or FAIL; exit status 1 if one
# failed. On every exit it cleans up: the policy, the clones, the routes it
# pinned, the safety net; the switch is left armed or disarmed as found.
#
# It pins both servers to the uplink they are reached on now (host routes):
# armed, NetworkManager ranks uplinks by their own metrics after its
# connectivity test fails (docs/limits.md, "Two network cards"), and the test
# is about masters, not that.
set -uo pipefail

CLI=/usr/local/bin/kiwi-killswitch
DAEMON=/usr/local/sbin/kiwi-killswitchd
NET_JSON=/etc/kiwi-killswitch/network.json
PREV=/usr/local/sbin/kiwi-killswitchd.msprev
UNIT=ks-ms-panic
A=ks-ms-a B=ks-ms-b

die()  { printf 'hw-masters: %s\n' "$*" >&2; exit 2; }
say()  { printf '\n== %s\n' "$*"; }
pass=0 fail=0
check() {
    local what=$1; shift
    if "$@" >/dev/null 2>&1; then printf '  PASS  %s\n' "$what"; pass=$((pass + 1))
    else printf '  FAIL  %s\n' "$what"; fail=$((fail + 1)); fi
}
field()   { "$CLI" status 2>/dev/null | sed -n "s/^$1 = //p"; }
is()      { [[ "$(field "$1")" == "$2" ]]; }
wait_is() { local end=$((SECONDS + $3)); while (( SECONDS < end )); do is "$1" "$2" && return 0; sleep 1; done; is "$1" "$2"; }
wait_for() { local end=$((SECONDS + $1)); shift; while (( SECONDS < end )); do "$@" && return 0; sleep 1; done; "$@"; }
not()     { ! "$@"; }
ip_seen() { curl -s --max-time 10 "$@" https://1.1.1.1/cdn-cgi/trace | sed -n 's/^ip=//p'; }
every_name_to() { resolvectl domain "$1" | grep -q '~\.'; }
has_domain()    { resolvectl domain "$1" | grep -qw -- "~$2"; }
resolves()      { timeout 15 resolvectl query --cache=no example.com >/dev/null 2>&1; }
session()       { wg show "$1" latest-handshakes 2>/dev/null | awk '$2 > 0 {f = 1} END {exit !f}'; }
exit_rule()     { nft list chain inet kiwi_ks output 2>/dev/null | grep 'comment "exit"' | sed 's/^[[:space:]]*//'; }
endpoint_of() {  # the first peer's endpoint, from the connection's file
    local file; file=$(nmcli -t -f NAME,FILENAME connection show | sed -n "s/^$1://p")
    sed -n 's/^endpoint=//p' "$file" 2>/dev/null | head -1
}
mesh_of() {      # a /16 around the connection's address
    python3 -c 'import ipaddress,sys; print(ipaddress.ip_network(sys.argv[1].split("/")[0] + "/16", strict=False))' \
        "$(nmcli -g ipv4.addresses connection show id "$1" | cut -d, -f1 | tr -d ' ')"
}
policy() {       # policy [verified-json]: the version 2 file, written as the agent does;
                 # with doms="" no master has `domains`
    MESH_A=$mesh_a MESH_B=$mesh_b DNS_A=$dns_a DNS_B=$dns_b GW=$gw MAC=$mac VER="${1:-}" \
    A=$A B=$B DOMS=${doms-yes} python3 - > "$work/p.json" <<'EOF'
import json, os
e = os.environ
d = {"version": 2, "network": "hwv2", "modes": ["full", "network", "off"], "default": "full",
     "locked": False,
     "gateways": [{"name": "lan gateway", "ip": e["GW"], "macs": [e["MAC"].lower()],
                   "check": [e["GW"] + ":443"]}],
     "masters": [{"name": "a", "vpn": e["A"], "mesh": [e["MESH_A"]], "dns": [e["DNS_A"]],
                  "domains": e["DOMS"].split() and ["a.hwtest"]},
                 {"name": "b", "vpn": e["B"], "mesh": [e["MESH_B"]], "dns": [e["DNS_B"]],
                  "domains": e["DOMS"].split() and ["b.hwtest"]}]}
if e["VER"]:
    d["verified"] = json.loads(e["VER"])
print(json.dumps(d, indent=1))
EOF
    install -m 0644 -o root -g root "$work/p.json" "$NET_JSON.tmp" && mv -f "$NET_JSON.tmp" "$NET_JSON"
}
shape() {        # shape EXIT OTHER: the agent's switch — EXIT the default route, OTHER its range only
    nmcli connection modify id "$1" ipv4.never-default no ipv4.routes "" >/dev/null
    nmcli connection modify id "$2" ipv4.never-default yes ipv4.routes "$3" >/dev/null
    nmcli -w 20 connection up id "$2" >/dev/null 2>&1
    nmcli -w 20 connection up id "$1" >/dev/null 2>&1
}

# ---- refuse what this must not run on ----------------------------------------
(( EUID == 0 )) || die "run it as root"
CA="${1:-}" CB="${2:-}"
[[ -n $CA && -n $CB && $CA != "$CB" ]] || die "usage: sudo $0 CONNECTION_A CONNECTION_B"
for t in nmcli nft ip curl python3 resolvectl systemd-run wg tcpdump; do command -v "$t" >/dev/null || die "missing: $t"; done
"$CLI" status >/dev/null 2>&1 || die "the daemon does not answer"
for c in "$CA" "$CB"; do
    [[ "$(nmcli -g connection.type connection show id "$c" 2>/dev/null)" == wireguard ]] || die "$c is not a WireGuard connection"
done
nmcli -t -f TYPE connection show --active | grep -qx wireguard && die "a WireGuard connection is up; bring it down first"
[[ -e $NET_JSON ]] && die "$NET_JSON exists: this machine is on a Kiwi network — not a test machine"
for c in "$A" "$B"; do nmcli -t -f NAME connection show | grep -qxF "$c" && die "$c exists from an earlier run — delete it first"; done
"$CLI" status | grep -qx 'pending = 0' || die "there are staged changes; apply or revert them first"
gw=$(ip -4 route show default | awk '/via/ {print $3; exit}')
landev=$(ip -4 route show default | awk '/via/ {for (i = 1; i < NF; i++) if ($i == "dev") print $(i+1); exit}')
[[ -n $gw && -n $landev ]] || die "no IPv4 default route through a gateway"
ping -c1 -W1 "$gw" >/dev/null 2>&1
mac=$(ip neigh show "$gw" dev "$landev" | awk '{for (i = 1; i < NF; i++) if ($i == "lladdr") print $(i+1)}')
[[ -n $mac ]] || die "cannot learn the MAC of the gateway $gw"
# the SSH session's card must not be the one re-activated at the end
ssh_dev=""
ssh_conn=${SSH_CONNECTION:-} pid=$$
while [[ -z $ssh_conn && $pid -gt 1 ]]; do
    pid=$(ps -o ppid= -p "$pid" | tr -d ' '); [[ -n $pid ]] || break
    ssh_conn=$(tr '\0' '\n' <"/proc/$pid/environ" 2>/dev/null | sed -n 's/^SSH_CONNECTION=//p')
done
if [[ -n $ssh_conn ]]; then
    client=${ssh_conn%% *} sport=$(awk '{print $4}' <<<"$ssh_conn")
    mgmt=$("$CLI" config | sed -n 's/^mgmt_subnets = //p')
    ports=$("$CLI" config | sed -n 's/^allow_in_ports = //p')
    python3 -c 'import ipaddress,sys; c=ipaddress.ip_address(sys.argv[1]); sys.exit(not any(c in ipaddress.ip_network(n) for n in sys.argv[2].split()))' \
        "$client" "$mgmt" || die "over SSH from $client, which mgmt_subnets ($mgmt) does not cover"
    [[ " $ports " == *" $sport "* ]] || die "allow_in_ports ($ports) does not include $sport"
    ssh_dev=$(ip route get "$client" | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -1)
fi
was_armed=$(field armed)

work=$(mktemp -d)
pinned=()
cleanup() {
    set +e
    say "cleaning up"
    pkill -f "tcpdump -Q out -ni .* -w $work" 2>/dev/null
    rm -f "$NET_JSON" "$NET_JSON.tmp"; sleep 3
    if [[ $was_armed == false ]]; then "$CLI" disarm >/dev/null 2>&1
    elif [[ "$(field armed)" != true ]]; then "$CLI" arm >/dev/null 2>&1; fi
    for c in "$A" "$B"; do nmcli -w 10 connection down id "$c" >/dev/null 2>&1; nmcli connection delete "$c" >/dev/null 2>&1; done
    for r in "${pinned[@]}"; do ip route del $r >/dev/null 2>&1; done
    systemctl stop "$UNIT.timer" >/dev/null 2>&1; systemctl reset-failed "$UNIT.service" >/dev/null 2>&1
    rm -f "$PREV"; rm -rf "$work"
    echo "  the switch is $(field state) ($(field armed)), as found ($was_armed)"
    echo; echo "passed $pass, failed $fail"
    (( fail == 0 )) || exit 1
}
trap cleanup EXIT
trap 'exit 130' INT TERM
trap 'exit 129' HUP

say "safety net: in 30 minutes, the installed daemon's --panic and no policy"
cp "$DAEMON" "$PREV"
systemd-run --quiet --on-active=1800 --unit="$UNIT" /bin/sh -c "rm -f $NET_JSON $NET_JSON.tmp; $PREV --panic" \
    || die "cannot set up the safety net"

say "two masters: $CA as $A, $CB as $B"
for pair in "$CA:$A" "$CB:$B"; do
    nmcli connection clone id "${pair%%:*}" "${pair##*:}" >/dev/null || die "cannot clone ${pair%%:*}"
    nmcli connection modify id "${pair##*:}" connection.autoconnect no connection.interface-name "${pair##*:}" \
          wireguard.listen-port 0 >/dev/null || die "cannot set up ${pair##*:}"
done
real=$(ip_seen)
mesh_a=$(mesh_of "$A") mesh_b=$(mesh_of "$B")
dns_a=$(nmcli -g ipv4.dns connection show id "$A" | cut -d, -f1) dns_b=$(nmcli -g ipv4.dns connection show id "$B" | cut -d, -f1)
ep_a=$(endpoint_of "$A") ep_b=$(endpoint_of "$B")
echo "   a: $mesh_a, resolver $dns_a, server $ep_a"
echo "   b: $mesh_b, resolver $dns_b, server $ep_b"
echo "   LAN: $landev, gateway $gw $mac; the Internet sees this machine as ${real:-(nothing)}"
for ep in "$ep_a" "$ep_b"; do
    ip route add "${ep%:*}/32" via "$gw" dev "$landev" 2>/dev/null && pinned+=("${ep%:*}/32 via $gw dev $landev")
done

say "full, a is the default route, b carries its range"
shape "$A" "$B" "$mesh_b"
policy
check "the daemon took the version 2 policy" wait_is network hwv2 10
"$CLI" mode full >/dev/null 2>&1
check "protected via $A" wait_is exit_iface "$A" 30
check "...each master's state: both with a WireGuard session" \
      wait_for 30 bash -c "$CLI status | grep -q '^network_master_states = .*\"a\".*\"session\".*\"b\".*\"session\"'"
check "...the status says master a, version 2, both masters" \
      bash -c "[ \"\$($CLI status | sed -n 's/^network_exit = //p')\" = a ] && $CLI status | grep -qx 'network_version = 2' && $CLI status | grep -q '^network_masters = a $A .*, b $B '"
seen_a=$(ip_seen --interface "$A")
check "the Internet sees a's address (${seen_a:-nothing}), not this machine's" \
      bash -c "[ -n '$seen_a' ] && [ '$(ip_seen)' = '$seen_a' ] && [ '$seen_a' != '$real' ]"
check "b has a WireGuard session too (its server is allowed)" wait_for 30 session "$B"
check "every name to a's resolver on $A (~.)" wait_for 20 every_name_to "$A"
check "...b's domain to b's resolver on $B, and no ~. there" bash -c "resolvectl domain $B | grep -q '~b.hwtest' && ! resolvectl domain $B | grep -q '~\\.'"
check "...names resolve" resolves
rule=$(exit_rule)
echo "   exit rule: $rule"
check "both masters are exits in one rule" bash -c "grep -q '\"$A\"' <<<'$rule' && grep -q '\"$B\"' <<<'$rule'"

say "the agent switches to b"
infra="not arp and not (udp port 67 or udp port 68) and not (icmp6 and ip6[40] >= 133 and ip6[40] <= 136) and not tcp port 22"
eps="not (host ${ep_a%:*} and udp port ${ep_a##*:}) and not (host ${ep_b%:*} and udp port ${ep_b##*:})"
# what the person allows on purpose (the management network, always-allowed
# destinations) is not a leak: on the test VM Tailscale talks NAT-PMP to its
# router, which lies in the management range
for net in $("$CLI" config | sed -n 's/^\(mgmt_subnets\|bypass_subnets\) = //p'); do
    eps="$eps and not dst net $net"
done
for d in $(ls /sys/class/net); do
    [[ -e /sys/class/net/$d/device ]] || continue
    tcpdump -Q out -ni "$d" -w "$work/$d.pcap" "$infra and $eps" >/dev/null 2>&1 &
done
sleep 2
shape "$B" "$A" "$mesh_a"
check "protected via $B" wait_is exit_iface "$B" 30
check "...network_exit b" wait_is network_exit b 10
seen_b=$(ip_seen --interface "$B")
check "the Internet sees b's address (${seen_b:-nothing})" bash -c "[ -n '$seen_b' ] && [ '$(ip_seen)' = '$seen_b' ] && [ '$seen_b' != '$real' ]"
check "the exit rule is the same as before" bash -c "[ \"\$(nft list chain inet kiwi_ks output | grep 'comment \"exit\"' | sed 's/^[[:space:]]*//')\" = '$rule' ]"
check "every name to b's resolver on $B now" wait_for 20 every_name_to "$B"
check "...and $A keeps only its own domain (no ~.)" wait_for 20 bash -c "resolvectl domain $A | grep -q '~a.hwtest' && ! resolvectl domain $A | grep -q '~\\.'"
check "...names resolve" resolves
sleep 2; pkill -f "tcpdump -Q out -ni .* -w $work"; sleep 1
leaked=0
for f in "$work"/*.pcap; do
    n=$(tcpdump -nr "$f" 2>/dev/null | wc -l); leaked=$((leaked + n))
    (( n )) && tcpdump -nr "$f" 2>/dev/null | head -3 | sed "s|^|   $(basename "$f" .pcap): |"
done
check "nothing left any network card during the switch but the masters' own packets (and what you allow: SSH, management)" test "$leaked" -eq 0

say "no domains in the file, both connections name the same ones, and a is away"
# as kiwi-server's agent writes it. example.com stands for the network's
# internal domain: b's resolver knows it, and a, with no server, answers nothing
shared="~.,~example.com"
nmcli connection modify id "$A" ipv4.dns-search "$shared" >/dev/null
nmcli connection modify id "$B" ipv4.dns-search "$shared" >/dev/null
doms="" policy
check "the daemon took the file without domains" wait_for 15 not has_domain "$B" b.hwtest
sleep 3                                         # NetworkManager's view comes last
shape "$B" "$A" "$mesh_a"
check "protected via $B" wait_is network_exit b 30
# away: a key its server does not know (a wrong endpoint does not last, the
# server's next packet sets it right again)
wg genkey | wg set "$A" private-key /dev/stdin
echo "   $(resolvectl domain "$A" | tr -s ' '); $(resolvectl domain "$B" | tr -s ' ')"
check "$A has no domains at all, $B has ~. and the shared one" \
      wait_for 20 bash -c "[ -z \"\$(resolvectl domain $A | cut -d: -f2- | tr -d ' ')\" ] && resolvectl domain $B | grep -q '~\.' && resolvectl domain $B | grep -q '~example.com'"
check "...a name in the shared domain resolves with a away" resolves
resolvectl domain "$A" "~." "~example.com"      # as when NetworkManager pushes its own view
check "...domains that come back on $A are taken off again within a tick" \
      wait_for 25 bash -c "[ -z \"\$(resolvectl domain $A | cut -d: -f2- | tr -d ' ')\" ]"
"$CLI" mode off >/dev/null 2>&1; sleep 3
check "switched off: $A has its own domains back" \
      wait_for 10 bash -c "resolvectl domain $A | grep -q '~example.com'"
"$CLI" mode full >/dev/null 2>&1
check "full again: protected via $B" wait_is network_exit b 30
nmcli -w 20 connection up id "$A" >/dev/null 2>&1      # with its own key again
policy

say "home: no master is the default route, the LAN gateway is not checked yet"
nmcli connection modify id "$B" ipv4.never-default yes ipv4.routes "$mesh_b" >/dev/null
nmcli -w 20 connection up id "$B" >/dev/null 2>&1
check "not trusted on its address and MAC alone" wait_for 20 not is state trusted-node
check "...only the agent's check is open: root, $landev, $gw tcp 443" \
      bash -c "nft list chain inet kiwi_ks output | grep -q 'meta skuid 0 oifname \"$landev\" ip daddr $gw tcp dport 443 accept'"
check "...and the Internet is not reached around the masters" test -z "$(ip_seen --interface "$landev")"

path=$(nmcli -t -f GENERAL.CON-PATH device show "$landev" | cut -d: -f2-)
run=$(systemctl show -p InvocationID --value NetworkManager.service)
policy "{\"gateway\": \"lan gateway\", \"device\": \"$landev\", \"activation\": \"$path\", \"nm_invocation\": \"feedfacefeedfacefeedfacefeedface\"}"
check "a record from another NetworkManager run (a reboot ago) is not trusted" \
      wait_for 10 bash -c "$CLI status | grep -qx 'network_gateway = checked before NetworkManager last started'"
check "...and the gateway does not stand in" not is state trusted-node
policy "{\"gateway\": \"lan gateway\", \"device\": \"$landev\", \"activation\": \"$path\", \"nm_invocation\": \"$run\"}"
check "the agent's record for $landev ($path): the gateway stands in" wait_is state trusted-node 20
check "...network_exit lan gateway, network_gateway trusted" \
      bash -c "$CLI status | grep -qx 'network_exit = lan gateway' && $CLI status | grep -qx 'network_gateway = trusted'"
check "...the check hole is closed again" not bash -c "nft list chain inet kiwi_ks output | grep -q 'gateway check'"
check "...the Internet goes through the gateway (this machine's own address)" bash -c "[ '$(ip_seen)' = '$real' ]"

if [[ -n $ssh_dev && $ssh_dev == "$landev" ]]; then
    echo "   (not re-activating $landev: this SSH session runs over it)"
else
    lanconn=$(nmcli -t -f GENERAL.CONNECTION device show "$landev" | cut -d: -f2-)
    nmcli -w 20 connection up id "$lanconn" >/dev/null 2>&1
    newpath=$(nmcli -t -f GENERAL.CON-PATH device show "$landev" | cut -d: -f2-)
    echo "   $landev re-activated: $path -> $newpath"
    check "a new activation ends the trust at once, before the agent writes" wait_for 20 not is state trusted-node
    check "...and the check hole is back" wait_for 10 bash -c "nft list chain inet kiwi_ks output | grep -q 'gateway check'"
    check "...and nothing goes out around the masters meanwhile" test -z "$(ip_seen --interface "$landev")"
fi
