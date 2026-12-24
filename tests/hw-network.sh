#!/usr/bin/env bash
# A Kiwi network's modes on real hardware: docs/verify.md §20, by itself.
#
#   sudo tests/hw-network.sh NETWORK_CONNECTION OWN_CONNECTION [DOMAIN]
#
# For a TEST machine only. It installs this checkout's daemon and clones two
# WireGuard connections (the originals are never changed): NETWORK_CONNECTION
# to ks-hw-net, the network's connection in the policies it writes to
# /etc/kiwi-killswitch/network.json, and OWN_CONNECTION to ks-hw-own, the
# person's own VPN for the `own` mode. Then it checks what each mode really
# does: firewall, routes, resolved, NetworkManager. Every check prints PASS or
# FAIL; the exit status is 1 if one failed.
#
# Before anything it sets a 30-minute safety net (the old daemon's --panic,
# and the policy removed), and on every exit it cleans up: the policy and both
# clones go, the person's `vpn` setting is put back, the safety net is
# stopped, and the switch is left armed or disarmed as it was found. The
# installed daemon stays the checkout's; without network.json it behaves as
# before.
#
# It refuses to run when a WireGuard connection is up (ks-hw-net would clash
# on the listen port), when the machine is already on a Kiwi network, and over
# SSH unless mgmt_subnets covers the session and allow_in_ports opens its port
# — arming would cut the session otherwise.
set -uo pipefail

CLI=/usr/local/bin/kiwi-killswitch
DAEMON=/usr/local/sbin/kiwi-killswitchd
NET_JSON=/etc/kiwi-killswitch/network.json
PREV=/usr/local/sbin/kiwi-killswitchd.hwprev
NET_UNIT=ks-hw-panic
CONN=ks-hw-net
OWN=ks-hw-own
BLOCK=ks_hw_block      # an nft table of the test's own: the tunnel's server made unreachable
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

die()  { printf 'hw-network: %s\n' "$*" >&2; exit 2; }
say()  { printf '\n== %s\n' "$*"; }
pass=0 fail=0
check() {   # check "what" <command...>
    local what=$1; shift
    if "$@" >/dev/null 2>&1; then
        printf '  PASS  %s\n' "$what"; pass=$((pass + 1))
    else
        printf '  FAIL  %s\n' "$what"; fail=$((fail + 1))
    fi
}
field()  { "$CLI" status 2>/dev/null | sed -n "s/^$1 = //p"; }
is()     { [[ "$(field "$1")" == "$2" ]]; }
wait_is() {  # wait_is FIELD VALUE SECONDS
    local end=$((SECONDS + $3))
    while (( SECONDS < end )); do is "$1" "$2" && return 0; sleep 1; done
    is "$1" "$2"
}
not()      { ! "$@"; }
active()   { nmcli -t -f NAME connection show --active | grep -qxF "$CONN"; }
inactive() { ! active; }
wait_for() {  # wait_for SECONDS <command...>
    local end=$((SECONDS + $1)); shift
    while (( SECONDS < end )); do "$@" && return 0; sleep 1; done
    "$@"
}
tables()   { nft list table inet kiwi_ks >/dev/null 2>&1; }
notables() { ! tables; }
put() {      # install a policy the way kiwi-server's agent does: whole, by rename
    install -m 0644 -o root -g root "$1" "$NET_JSON.tmp" && mv -f "$NET_JSON.tmp" "$NET_JSON"
}
ip_seen() {  # the address the Internet sees, by IP (no name lookup involved)
    curl -s --max-time 8 "$@" https://1.1.1.1/cdn-cgi/trace | sed -n 's/^ip=//p'
}
dns_answers() {  # dns_answers SERVER: does a plain UDP lookup get an answer?
    python3 - "$1" <<'EOF'
import socket, sys
q = b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x07example\x03com\x00\x00\x01\x00\x01"
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.settimeout(3)
try:
    s.sendto(q, (sys.argv[1], 53))
    s.recv(512)
except OSError:
    sys.exit(1)
EOF
}
routed_into() { ip route get "$1" | grep -q " dev $2 "; }
every_name_to() { resolvectl domain "$1" | grep -q '~\.'; }
status_has() { { "$CLI" status || true; } | grep -qx -- "$1"; }
status_mentions() { { "$CLI" status || true; } | grep -qF -- "$1"; }
resolves() { timeout 15 resolvectl query --cache=no example.com >/dev/null 2>&1; }
has_session() { wg show "$CONN" latest-handshakes 2>/dev/null | awk '$2 > 0 {f = 1} END {exit !f}'; }
mesh_drops() { drops_of "mesh off the network"; }
drops_of() { nft list chain inet kiwi_ks output 2>/dev/null \
               | sed -n "s/.*packets \([0-9]*\) .*$1.*/\1/p" | head -1; }

# ---- refuse what this must not run on -----------------------------------------
(( EUID == 0 )) || die "run it as root: sudo $0 WG_CONNECTION [DOMAIN]"
WG="${1:-}"
OWN_WG="${2:-}"
DOMAIN="${3:-}"
[[ -n $WG && -n $OWN_WG ]] || die "usage: sudo $0 NETWORK_CONNECTION OWN_CONNECTION [DOMAIN]"
[[ $WG != "$OWN_WG" ]] || die "the network's and your own connection must be two different ones"
for t in nmcli nft ip curl python3 resolvectl systemd-run wg getent; do
    command -v "$t" >/dev/null || die "missing: $t"
done
[[ -x $CLI && -x $DAEMON ]] || die "kiwi-killswitch is not installed — install it first"
"$CLI" status >/dev/null 2>&1 || die "the daemon does not answer — check: journalctl -u kiwi-killswitchd"
for c in "$WG" "$OWN_WG"; do
    [[ "$(nmcli -g connection.type connection show id "$c" 2>/dev/null)" == wireguard ]] \
        || die "$c is not a WireGuard connection in NetworkManager"
done
if nmcli -t -f TYPE connection show --active | grep -qx wireguard; then
    die "a WireGuard connection is up; bring it down first ($CONN would clash on the listen port)"
fi
[[ -e $NET_JSON ]] && die "$NET_JSON exists: this machine is on a Kiwi network — not a test machine"
for c in "$CONN" "$OWN"; do
    nmcli -t -f NAME connection show | grep -qxF "$c" \
        && die "$c exists from an earlier run — delete it first: nmcli connection delete $c"
done
"$CLI" status | grep -qx 'pending = 0' || die "there are staged changes; apply or revert them first"
# sudo resets the environment, so SSH_CONNECTION is looked for in the
# processes above this one too: sudo itself still has it
ssh_conn=${SSH_CONNECTION:-} pid=$$
while [[ -z $ssh_conn && $pid -gt 1 ]]; do
    pid=$(ps -o ppid= -p "$pid" | tr -d ' ')
    [[ -n $pid ]] || break
    ssh_conn=$(tr '\0' '\n' <"/proc/$pid/environ" 2>/dev/null | sed -n 's/^SSH_CONNECTION=//p')
done
if [[ -n $ssh_conn ]]; then
    client=${ssh_conn%% *} sport=$(awk '{print $4}' <<<"$ssh_conn")
    mgmt=$("$CLI" config | sed -n 's/^mgmt_subnets = //p')
    ports=$("$CLI" config | sed -n 's/^allow_in_ports = //p')
    python3 -c 'import ipaddress,sys; c=ipaddress.ip_address(sys.argv[1]); sys.exit(not any(c in ipaddress.ip_network(n) for n in sys.argv[2].split()))' \
        "$client" "$mgmt" || die "over SSH from $client, which mgmt_subnets ($mgmt) does not cover: arming would cut this session"
    [[ " $ports " == *" $sport "* ]] || die "allow_in_ports ($ports) does not include $sport, the port this session came in on"
fi
gw=$(ip -4 route show default | awk '/via/ {print $3; exit}')
landev=$(ip -4 route show default | awk '/via/ {for (i = 1; i < NF; i++) if ($i == "dev") print $(i+1); exit}')
[[ -n $gw && -n $landev ]] || die "no IPv4 default route through a gateway"
mac=$(ip neigh show "$gw" dev "$landev" | awk '{for (i = 1; i < NF; i++) if ($i == "lladdr") print $(i+1)}')
if [[ -z $mac ]]; then
    ping -c1 -W1 "$gw" >/dev/null 2>&1
    mac=$(ip neigh show "$gw" dev "$landev" | awk '{for (i = 1; i < NF; i++) if ($i == "lladdr") print $(i+1)}')
fi
[[ -n $mac ]] || die "cannot learn the MAC of the gateway $gw"
was_armed=$(field armed)
own_vpn_before=$("$CLI" config | sed -n 's/^vpn = //p')

# ---- clean up on every way out -------------------------------------------------
work=$(mktemp -d)
cleanup() {
    set +e
    say "cleaning up"
    rm -f "$NET_JSON" "$NET_JSON.tmp"
    nft delete table inet "$BLOCK" >/dev/null 2>&1
    sleep 3                                     # the daemon lets go of the network
    if [[ $was_armed == false ]]; then
        "$CLI" disarm >/dev/null 2>&1
    elif [[ "$(field armed)" != true ]]; then
        "$CLI" arm >/dev/null 2>&1
    fi
    # the person's own `vpn` setting, as it was found, and nothing remembered
    # about the clone's networks
    "$CLI" revert >/dev/null 2>&1
    "$CLI" split forget "$OWN" >/dev/null 2>&1
    if [[ "$("$CLI" config | sed -n 's/^vpn = //p')" != "$own_vpn_before" ]]; then
        "$CLI" vpn "$own_vpn_before" >/dev/null 2>&1 && "$CLI" apply >/dev/null 2>&1
    fi
    if [[ -n $own_vpn_before ]]; then
        check "the status names your own connection ($own_vpn_before) again, at once" \
              is vpn "$own_vpn_before"
    fi
    nmcli connection delete "$CONN" >/dev/null 2>&1
    nmcli connection delete "$OWN" >/dev/null 2>&1
    systemctl stop "$NET_UNIT.timer" >/dev/null 2>&1
    systemctl reset-failed "$NET_UNIT.service" >/dev/null 2>&1
    rm -f "$PREV"
    rm -rf "$work"
    echo "  the switch is $(field state), as found ($( [[ $was_armed == true ]] && echo armed || echo disarmed)); your vpn setting is $("$CLI" config | sed -n 's/^vpn = //p')"
    echo
    echo "passed $pass, failed $fail"
    (( fail == 0 )) || exit 1
}
trap cleanup EXIT
trap 'exit 130' INT TERM
trap 'exit 129' HUP                 # a dropped SSH session still cleans up

# ---- the safety net, then the checkout -----------------------------------------
say "safety net: in 30 minutes, the old daemon's --panic and no policy"
cp "$DAEMON" "$PREV"
systemctl stop "$NET_UNIT.timer" >/dev/null 2>&1
systemctl reset-failed "$NET_UNIT.service" >/dev/null 2>&1
systemd-run --quiet --on-active=1800 --unit="$NET_UNIT" /bin/sh -c \
    "rm -f $NET_JSON $NET_JSON.tmp; nft delete table inet $BLOCK; $PREV --panic" \
    || die "cannot set up the safety net"
say "installing this checkout ($(git -C "$REPO" log --oneline -1 2>/dev/null || echo "$REPO"))"
KIWI_SCOPE=system "$REPO/install.sh" install >/dev/null || die "install.sh failed"
wait_for 20 "$CLI" status >/dev/null 2>&1 || die "the new daemon does not answer"

# ---- the test connection and the policies --------------------------------------
say "cloning $WG to $CONN"
nmcli connection clone id "$WG" "$CONN" >/dev/null || die "cannot clone $WG"
# its own interface name too: a clone keeps the original's, and the checks below
# (and anyone reading `ip link`) should see ks-hw-net, not the original's device
nmcli connection modify id "$CONN" connection.autoconnect no \
      connection.interface-name "$CONN" >/dev/null || die "cannot set up $CONN"
say "cloning $OWN_WG to $OWN (the person's own VPN)"
nmcli connection clone id "$OWN_WG" "$OWN" >/dev/null || die "cannot clone $OWN_WG"
nmcli connection modify id "$OWN" connection.autoconnect no \
      connection.interface-name "$OWN" >/dev/null || die "cannot set up $OWN"
addr=$(nmcli -g ipv4.addresses connection show id "$CONN" | cut -d, -f1 | tr -d ' ')
dns=$(nmcli -g ipv4.dns connection show id "$CONN" | tr ',' ' ')
[[ -n $addr ]] || die "$CONN has no IPv4 address"
[[ -n $dns ]] || die "$CONN has no DNS server: a policy needs the network's resolver"
# the server's address, to take the tunnel's WireGuard session away on purpose
file=$(nmcli -t -f NAME,FILENAME connection show | sed -n "s/^$CONN://p")
endpoint=$(sed -n 's/^endpoint=//p' "$file" 2>/dev/null | head -1)
ep_host=${endpoint%:*} ep_port=${endpoint##*:}
ep_host=${ep_host#[} ep_host=${ep_host%]}
ep_ip=$(getent ahosts "$ep_host" | awk '{print $1; exit}')
[[ -n $ep_ip && $ep_port =~ ^[0-9]+$ ]] || die "cannot read the server's address from $CONN ($file)"
[[ $ep_ip == *:* ]] && ep_family=ip6 || ep_family=ip
GW="$gw" MAC="$mac" ADDR="$addr" DNS="$dns" DOMAIN="$DOMAIN" CONN="$CONN" WORK="$work" python3 - <<'EOF'
import ipaddress, json, os
e = os.environ
mesh = str(ipaddress.ip_network(e["ADDR"].split("/")[0] + "/16", strict=False))
base = {"version": 1, "network": "hwtest", "vpn": e["CONN"],
        "modes": ["full", "network", "off"], "default": "off", "locked": False,
        "gateways": [{"name": "lan gateway", "ip": e["GW"],
                      "macs": ["02:00:00:00:00:01", e["MAC"].lower()]}],
        "dns": e["DNS"].split(), "mesh": [mesh],
        "domains": [e["DOMAIN"]] if e["DOMAIN"] else []}
wrong = dict(base, gateways=[dict(base["gateways"][0], macs=["02:00:00:00:00:01", "02:00:00:00:00:02"])])
variants = {"start": base, "wrongmac": wrong,
            "locked": dict(base, default="full", locked=True),
            "broken": dict(base, default="full", locked=True,
                           gateways=[dict(base["gateways"][0], macs=[])])}
for name, d in variants.items():
    with open(os.path.join(e["WORK"], name + ".json"), "w") as fh:
        json.dump(d, fh, indent=1)
with open(os.path.join(e["WORK"], "meshhost"), "w") as fh:
    first = e["DNS"].split()[0]
    inside = ipaddress.ip_address(first) in ipaddress.ip_network(mesh)
    fh.write(first if inside else str(ipaddress.ip_network(mesh).network_address + 1))
print(f"   mesh {mesh}, resolver {e['DNS']}, gateway {e['GW']} {e['MAC']}, "
      f"domain {e['DOMAIN'] or '(none)'}")
EOF
meshhost=$(cat "$work/meshhost")

# ---- off: the starting point, and the real address ------------------------------
say "the policy, starting in off"
put "$work/start.json"
check "the daemon took the policy (network = hwtest)" wait_is network hwtest 10
check "off: nothing loaded" notables
real=$(ip_seen)
echo "   the Internet sees this machine as ${real:-(nothing)}"

# ---- full, on the gateway's LAN ------------------------------------------------
# Since 0.3.2 the network's connection comes up beside the gateway, for the
# mesh only: the network tells devices apart by their own VPN address, and a
# gateway masquerades its LAN to its own. Its server is unreachable at first,
# so the tunnel has no WireGuard session: names then go through the gateway
# (0.3.3), and back into the tunnel once it has one, leaving nothing of ours
# on the LAN interface (0.3.4).
say "full, on the LAN of the gateway it lists (its real MAC second of two)"
nft -f - <<EOF || die "cannot block $ep_ip port $ep_port"
table inet $BLOCK {
    chain out {
        type filter hook output priority -10; policy accept;
        $ep_family daddr $ep_ip udp dport $ep_port drop
    }
}
EOF
"$CLI" mode full >/dev/null
check "full: the gateway stands in (state trusted-node)" wait_is state trusted-node 20
check "...by its name" is node "lan gateway"
check "$CONN comes up beside it, for the mesh" wait_for 45 active
check "...never the default route there (never-default yes)" \
      test "$(nmcli -g ipv4.never-default connection show id "$CONN")" == yes
check "the mesh goes into $CONN" routed_into "$meshhost" "$CONN"
check "the Internet goes to the gateway ($landev)" routed_into 1.1.1.1 "$landev"
seen=$(ip_seen)
echo "   the Internet now sees ${seen:-(nothing: blocked)}"
check "...and a transfer through the gateway gets through" test -n "$seen"

say "full on the LAN, $CONN without a WireGuard session (its server blocked)"
check "names go through the gateway, and the status says why" \
      wait_for 30 status_mentions "no WireGuard session on $CONN"
check "...every name to $landev (~.)" wait_for 20 every_name_to "$landev"
check "...none to $CONN" not every_name_to "$CONN"
check "...and names resolve" resolves

say "full on the LAN, the server reachable again"
nft delete table inet "$BLOCK"
check "$CONN gets a WireGuard session" wait_for 60 has_session
check "names go back into $CONN (~.) within a minute" wait_for 60 every_name_to "$CONN"
check "...the note is gone" not status_mentions "no WireGuard session"
check "...$landev is NetworkManager's own again (no ~.)" wait_for 20 not every_name_to "$landev"
check "...and names resolve" resolves

say "a link left as 0.3.3 left it: $landev with the resolver and ~., found at a start"
systemctl stop kiwi-killswitchd
python3 - "$landev" <<'EOF'
import json, os, shutil, sys
p = "/etc/kiwi-killswitch/config.json"
with open(p) as fh:
    d = json.load(fh)
rt = d.setdefault("runtime", {})
rt["dns_served"] = []               # 0.3.3 kept no such list
if sys.argv[1] not in rt.setdefault("dns_links", []):
    rt["dns_links"].append(sys.argv[1])
with open(p + ".hwtmp", "w") as fh:
    json.dump(d, fh, indent=1)
shutil.copymode(p, p + ".hwtmp")
os.replace(p + ".hwtmp", p)
EOF
resolvectl dns "$landev" $dns
resolvectl domain "$landev" '~.'
systemctl start kiwi-killswitchd
check "...the daemon answers again" wait_for 20 "$CLI" status
check "...$landev is handed back to NetworkManager (no ~.)" wait_for 45 not every_name_to "$landev"
check "...every name into $CONN" wait_for 20 every_name_to "$CONN"
check "...and names resolve" resolves

# ---- own: the person's own VPN beside the network ------------------------------
say "own: your own VPN ($OWN) beside the network, as without one"
check "your own settings can still be changed (vpn $OWN staged)" "$CLI" vpn "$OWN"
check "...and applied" "$CLI" apply
"$CLI" mode own >/dev/null
check "own: picked" wait_is network_mode own 10
check "...protecting your connection, not the network's" is vpn "$OWN"
sleep 3
check "...the network's gateway does not count in own (blocking until $OWN is up)" is state blocking
check "...and the network's $CONN stays down" inactive
nmcli connection up id "$OWN" >/dev/null 2>&1      # you connect your own VPN yourself
check "with $OWN up: protected through it" wait_is state protected 30
check "...exit $OWN" is exit_iface "$OWN"
seen=$(ip_seen)
echo "   the Internet now sees ${seen:-(nothing: blocked)}"
check "the Internet through $OWN or not at all, never this machine's address" \
      test -z "$seen" -o "$seen" != "$real"
check "...$CONN still down (own does not touch it but to keep it down)" inactive

# ---- own, only its networks: a VPN that carries only its own networks ----------
say "own, only its networks: $OWN set to carry only its own networks (never-default)"
# the test makes its OWN clone a split VPN, as a person would in GNOME Settings;
# the kill switch itself never changes a connection of yours
nmcli connection modify id "$OWN" ipv4.never-default yes >/dev/null
nmcli connection up id "$OWN" >/dev/null 2>&1
own_net=$(ip -4 -o route show dev "$OWN" | awk '$1 != "default" {print $1; exit}')
# a host inside the networks it carries: its resolver when that is in them (it
# need not be), otherwise the first address of them that is not this machine's
own_host=$(python3 - "$own_net" "$(nmcli -g IP4.DNS connection show id "$OWN" | cut -d'|' -f1 | tr -d ' ')" \
           "$(nmcli -g IP4.ADDRESS connection show id "$OWN" | cut -d'|' -f1 | cut -d/ -f1 | tr -d ' ')" <<'EOF'
import ipaddress, sys
net, dns, mine = sys.argv[1:4]
n = ipaddress.ip_network(net, strict=False)
try:
    if ipaddress.ip_address(dns) in n:
        print(dns)
        sys.exit()
except ValueError:
    pass
print(next(str(h) for h in n.hosts() if str(h) != mine))
EOF
)
echo "   $OWN carries $own_net; a host in it: $own_host"
check "without “Only its networks”: blocking, and the status says why, not 'protected'" \
      wait_for 20 sh -c "$CLI status | grep -q 'carries only its own networks'"
check "...the Internet is blocked, as it says" test -z "$(ip_seen)"
check "Only its networks: switched on for $OWN" "$CLI" split on "$OWN"
check "...its domain named by hand (corp.test)" "$CLI" split domains corp.test "$OWN"
check "...not a kill switch (dns-only), and says so" wait_is state dns-only 20
check "...the status names its network ($own_net)" \
      sh -c "$CLI status | grep -q '^split_subnets = .*$own_net'"
seen=$(ip_seen)
check "the Internet goes direct: this machine's own address ($real)" test -n "$real" -a "$seen" == "$real"
check "its network goes into $OWN" routed_into "$own_host" "$OWN"
check "only its domain goes to its resolver (~corp.test on $OWN, no ~.)" \
      sh -c "resolvectl domain $OWN | grep -q '~corp.test' && ! resolvectl domain $OWN | grep -q '~\.'"
before=$(drops_of "its networks off its tunnel")
out=$(ping -c1 -W2 -I "$landev" "$own_host" 2>&1)
rc=$? after=$(drops_of "its networks off its tunnel")
check "its network cannot be sent out $landev ($before -> $after dropped)" \
      test "$rc" -ne 0 -a "${after:-0}" -gt "${before:-0}"
check "...and $OWN itself was not changed by the kill switch (still never-default yes, as set here)" \
      test "$(nmcli -g ipv4.never-default connection show id "$OWN")" == yes
"$CLI" split forget "$OWN" >/dev/null
check "Only its networks off again: blocking, with the reason" \
      wait_for 20 sh -c "$CLI status | grep -q 'carries only its own networks'"
nmcli connection down id "$OWN" >/dev/null 2>&1
"$CLI" mode full >/dev/null
check "back to full: the network's gateway again" wait_is state trusted-node 20

# ---- full, the gateway not trusted ---------------------------------------------
say "full, the gateway answering from a MAC the policy does not list"
put "$work/wrongmac.json"
check "$CONN comes up" wait_for 45 active
wait_is state protected 30 >/dev/null
echo "   state: $(field state) — $(field detail)"
seen=$(ip_seen)
echo "   the Internet now sees ${seen:-(nothing: blocked)}"
check "the Internet through the tunnel or not at all, never this machine's address" \
      test -z "$seen" -o "$seen" != "$real"
check "nothing leaves through $landev itself" test -z "$(ip_seen --interface "$landev")"

# ---- network --------------------------------------------------------------------
say "network: only the mesh through $CONN, every name to the network's resolver"
"$CLI" mode network >/dev/null
check "network: not a kill switch (state dns-only)" wait_is state dns-only 20
wait_for 45 active >/dev/null
check "...names go to the network (dns_path network)" wait_is dns_path network 30
seen=$(ip_seen)
echo "   the Internet sees ${seen:-(nothing)}, by the route: $(ip route get 1.1.1.1 | head -1)"
check "the Internet goes direct: this machine's own address ($real)" test -n "$real" -a "$seen" == "$real"
check "the mesh goes into $CONN" routed_into "$meshhost" "$CONN"
# NetworkManager pushes its own view to resolved after a (re)activation; the
# daemon's reconcile tick notices and puts ~. back within 15 seconds
check "resolved sends every name to $CONN (~.), within 20 seconds" wait_for 20 every_name_to "$CONN"
# the person's own settings apply in network mode too (they did not before 0.3.0's
# settings audit): the management network, and hardening's forward chain
mgmt=$("$CLI" config | sed -n 's/^mgmt_subnets = //p')
if [[ -n $mgmt ]]; then
    first=${mgmt%% *}
    check "your management network $first applies here too (accepted, kept off the tunnel)" \
          sh -c "nft list chain inet kiwi_ks output | grep -q 'daddr $first accept comment \"mgmt\"' && ip rule | grep -q 'to $first lookup main'"
fi
if [[ "$("$CLI" config | sed -n 's/^hardening = //p')" != standard ]]; then
    check "hardening: forwarded traffic (containers, VMs) gets the same DNS and mesh rules" \
          sh -c "nft list chain inet kiwi_ks forward | grep -q 'mesh off the network'"
fi
echo "   resolvectl: $(resolvectl domain "$CONN" 2>&1)"
check "a lookup at another resolver (1.1.1.1) is dropped" not dns_answers 1.1.1.1
# The mesh must never leave through the LAN. Each probe runs while the ruleset
# stands still: a reload resets the counters, and the daemon reloads about a
# second after $CONN goes down.
before=$(mesh_drops)
out=$(ping -c1 -W2 -I "$landev" "$meshhost" 2>&1)
rc=$? after=$(mesh_drops)
echo "   ping -I $landev $meshhost: $(tail -1 <<<"$out")"
check "the mesh cannot be sent out $landev, even with $CONN up" test "$rc" -ne 0
check "...the firewall dropped it (mesh off the network: $before -> $after)" test "${after:-0}" -gt "${before:-0}"
nmcli connection down id "$CONN" >/dev/null 2>&1
sleep 4                                       # the daemon settles; its retry comes later
echo "   with $CONN down: $(ip route get "$meshhost" | head -1)"
before=$(mesh_drops)
out=$(ping -c1 -W2 "$meshhost" 2>&1)
rc=$? after=$(mesh_drops)
echo "   ping $meshhost: $(tail -1 <<<"$out")"
check "with $CONN down, a ping into the mesh fails" test "$rc" -ne 0
check "...dropped by the firewall, not sent onto the LAN ($before -> $after)" test "${after:-0}" -gt "${before:-0}"

# ---- off --------------------------------------------------------------------------
say "off"
wait_for 45 active >/dev/null           # the daemon brings it back up in network mode
"$CLI" mode off >/dev/null
check "off: nothing loaded" wait_for 10 notables
check "...$CONN is brought down" wait_for 15 inactive
check "...and does not come back by itself" \
      test "$(nmcli -g connection.autoconnect connection show id "$CONN")" == no

# ---- locked ------------------------------------------------------------------------
say "locked to full"
put "$work/locked.json"
check "locked: full, set by the network" wait_is network_locked true 10
check "...armed in full" wait_is network_mode full 10
check "kiwi-killswitch mode network is refused" not "$CLI" mode network
check "kiwi-killswitch mode own is refused: no own VPN on a managed computer" not "$CLI" mode own
check "kiwi-killswitch vpn $OWN is refused" not "$CLI" vpn "$OWN"
check "kiwi-killswitch disarm is refused" not "$CLI" disarm
check "...and it is still armed in full" status_has "network_mode = full"
if [[ -n $mgmt ]]; then
    # over SSH, this session itself is the test: it goes on through the lock
    check "your management network $first is a way in only: the inbound ports' answers" \
          sh -c "nft list chain inet kiwi_ks output | grep 'daddr $first ' | grep -q 'ct direction reply accept comment \"way in\"' &&
                 ! nft list chain inet kiwi_ks output | grep -q 'comment \"mgmt\"'"
    if [[ -n ${client:-} ]]; then
        check "...this computer cannot connect to the one you came from" \
              not timeout 3 bash -c "exec 3<>/dev/tcp/$client/22"
        sleep 6             # time to log in a second time, from outside
    fi
fi
check "a management network that is not private is refused" not "$CLI" set mgmt_subnets 0.0.0.0/1

# ---- a broken file -------------------------------------------------------------------
say "a broken file (a gateway without MACs)"
put "$work/broken.json"
sleep 3
check "it is refused, with the reason in the status" sh -c "$CLI status | grep -q '^network_error = .*MAC'"
check "...and the previous mode stays: full" status_has "network_mode = full"
check "...armed" status_has "armed = true"

# ---- panic ----------------------------------------------------------------------------
say "--panic on a locked computer"
put "$work/locked.json"
wait_is network_error "" 10 >/dev/null
"$DAEMON" --panic >/dev/null 2>&1
wait_for 20 "$CLI" status >/dev/null 2>&1
check "panic: the policy is set aside" wait_is network_aside true 15
check "...the switch is off" is armed false
check "...nothing loaded" notables

(( fail == 0 ))
