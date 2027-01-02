#!/usr/bin/env bash
# Regression suite for kiwi-killswitchd.
#
#   tests/run.sh             everything
#   tests/run.sh mgmt arp    just those groups
#   tests/run.sh gui         the settings app, on a private headless display
#
# Needs no root and changes nothing on this machine: every group runs in its
# own throwaway user + network + mount namespace, with the real daemon code,
# real nft and real routing inside it. Run it after ANY change to the daemon.
#
# It is not a substitute for docs/verify.md — NetworkManager, resolved and
# real hardware are not in here.
set -u

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
all=(validate limits endpoints near pcathome refused moved replies nodeonly autoown nm rulesets failclosed inject mgmt net6 arp classify fwd hotspot churn monitor dbus
     netfile netabsent netfull netgateway nexthop gatecut wayin wayopen waymesh droptables lanrange netv2 netv2dns netnetwork netoff netbad gate6 netlocked netchoice netauto netown netsettings ownsplit netfallback netdbus
     rights ext install sysinstall forall gui)
groups=("$@")
(( ${#groups[@]} )) || groups=("${all[@]}")

for t in unshare nft ip python3; do
    command -v "$t" >/dev/null 2>&1 || { echo "missing: $t" >&2; exit 2; }
done

# Can this runner build the lab at all? Each group needs a user + network +
# mount namespace with its own sysfs, a loopback that comes up, and netlink
# for nft. Without them every group fails in ways that look like broken code
# (a restricted sandbox did exactly that), so say once what is missing and
# stop with an exit code of its own.
# shellcheck disable=SC2016  # expanded by the inner shell, on purpose
if ! why="$(unshare -Urnm bash -c '
        mount -t sysfs sysfs /sys 2>/dev/null || { echo "cannot mount sysfs in a namespace"; exit 1; }
        ip link set lo up 2>/dev/null || { echo "cannot bring loopback up (netlink)"; exit 1; }
        nft list ruleset >/dev/null 2>&1 || { echo "nft cannot talk to the kernel (netlink)"; exit 1; }
    ' 2>&1)"; then
    echo "lab setup failed: ${why:-cannot create a user + network + mount namespace}" >&2
    echo "nothing was tested; this is the runner, not the code" >&2
    exit 3
fi

ok=0 fail=0 broken=() skipped=()
for g in "${groups[@]}"; do
    state="$(mktemp -d)"
    wrap=""
    if [[ $g == gui ]]; then
        # It needs a display, and gets its own: a headless compositor. Nothing
        # here may touch the desktop's session, so it also gets its own runtime
        # folder and buses that cannot start anything — a bus started on the
        # desktop's runtime folder once started a second document portal, and
        # the desktop lost /run/user/$UID/doc. The app runs in a user + network
        # namespace beside the real daemon (lab.py _serve), as `dbus` does.
        if ! command -v mutter >/dev/null 2>&1 || ! command -v dbus-run-session >/dev/null 2>&1; then
            echo "== gui"; echo "  skip  (needs mutter and dbus-run-session)"; rm -rf "$state"
            skipped+=("gui"); continue
        fi
        base="/run/user/$(id -u)"; [[ -w $base ]] || base="$state"
        rt="$(mktemp -d "$base/ks-gui.XXXXXX")"; chmod 700 "$rt"
        cat > "$state/bus.conf" <<EOF
<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><type>session</type><keep_umask/><listen>unix:dir=$rt</listen><auth>EXTERNAL</auth>
<policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/><allow own="*"/></policy>
</busconfig>
EOF
        # shellcheck disable=SC2016  # expanded by the inner shell, on purpose
        out="$(XDG_RUNTIME_DIR="$rt" GDK_DEBUG=no-portals GIO_USE_VFS=local GUI_RESULT="$state/gui" \
            LAB_DIR="$state" HOME="$state" XDG_CONFIG_HOME="$state/config" XDG_DATA_HOME="$state/data" \
            XDG_CACHE_HOME="$state/cache" \
            timeout 180 dbus-run-session --config-file="$state/bus.conf" -- mutter --headless --wayland \
            --no-x11 --wayland-display "ks-test-$$" --virtual-monitor 900x1000 -- \
            unshare -Urnm bash -c '
                mount -t sysfs sysfs /sys 2>/dev/null
                ip link set lo up
                exec dbus-run-session --config-file="$1" -- python3 -B "$0/gui_smoke.py"' \
            "$here" "$state/bus.conf" 2>/dev/null)"
        # whatever is left of it: only what runs with this throwaway folder
        for p in /proc/[0-9]*; do
            { tr '\0' '\n' < "$p/environ"; } 2>/dev/null | grep -qx "XDG_RUNTIME_DIR=$rt" \
                && kill "${p#/proc/}" 2>/dev/null
        done
        rm -rf "$rt"
        grep -E '^(== |  )' <<<"$out"
        o=$(grep -c '^  ok ' <<<"$out"); f=$(grep -c '^  FAIL' <<<"$out")
        ok=$((ok + o)); fail=$((fail + f))
        if [[ ! -s $state/gui ]] || (( f )); then broken+=("gui"); fi
        rm -rf "$state"; continue
    fi
    if [[ $g == dbus || $g == netdbus || $g == ext ]]; then
        if command -v dbus-run-session >/dev/null 2>&1; then
            wrap="dbus-run-session --"
        else
            echo "== $g"; echo "  skip  (dbus-run-session not installed)"; rm -rf "$state"
            skipped+=("$g"); continue
        fi
    fi
    # shellcheck disable=SC2016  # expanded by the inner shell, on purpose
    LAB_DIR="$state" HOME="$state" unshare -Urnm bash -c '
        mount -t sysfs sysfs /sys 2>/dev/null
        ip link set lo up
        exec $2 python3 -B "$0/lab.py" "$1"' "$here" "$g" "$wrap" \
        2> >(grep -v "Cannot set up inotify" >&2)   # dbus-daemon, harmless in a userns
    rc=$?
    if [[ -f $state/result ]]; then
        read -r o f < <(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d["ok"], d["fail"])' "$state/result")
        ok=$((ok + o)); fail=$((fail + f))
    else
        rc=1
    fi
    (( rc )) && broken+=("$g")
    rm -rf "$state"
done

echo
(( ${#skipped[@]} )) && echo "skipped (missing tools, not tested): ${skipped[*]}"
if (( ${#broken[@]} )); then
    echo "FAILED: ${broken[*]}   ($ok passed, $fail failed)"
    exit 1
fi
echo "all good: $ok checks passed"
