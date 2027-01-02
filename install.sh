#!/usr/bin/env bash
# installer for kiwi-killswitch — DUAL SCOPE.
#
# Works standalone (just run it) and under kiwi-updater, which invokes it as
#   ./install.sh install|update|uninstall
# with KIWI_SCOPE / KIWI_PREFIX / KIWI_APP_DIR / KIWI_ACTION in the environment.
#
#   KIWI_SCOPE=system  -> root backend: daemon, CLI, bus policy, systemd units
#   KIWI_SCOPE=user    -> GNOME extension + GTK settings app (skipped headless)
#
# On a managed computer one copy of the app and the extension can serve
# everybody: while /etc/kiwi-killswitch/gui-for-all exists (root creates it),
# the system scope installs them under /usr/local as well, and the user scope
# only takes a person's older copy away, which would hide that one.
#
# `uninstall --purge` (or KIWI_PURGE=1) also removes the saved settings. A plain
# uninstall keeps them, so a reinstall picks up where you left off.
#
# The system scope needs root. Run it with sudo; it does not escalate by itself.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ACTION="${1:-${KIWI_ACTION:-install}}"
SCOPE="${KIWI_SCOPE:-}"
PURGE="${KIWI_PURGE:-0}"
[[ " $* " == *" --purge "* ]] && PURGE=1

EXT_UUID="kiwi-killswitch@kiwi-network.eu"
BUS_NAME="eu.kiwinetwork.KillSwitch"
# The settings app's id. The desktop entry, its icon and the window all carry
# it, which is how GNOME matches a running window to its launcher. The icon is
# kiwi-icons' classic kiwi-killswitch.svg (data/), installed under the app id.
APP_ID="eu.kiwinetwork.KiwiKillSwitch"
# Our own tools are called by full path. A root installer does not always get
# /usr/local on its PATH — kiwi-updater's passwordless update runs it through
# pkexec, which resets PATH to /usr/sbin:/usr/bin — and "command not found"
# here looked exactly like "the daemon is not answering".
CLI=/usr/local/bin/kiwi-killswitch
DAEMON=/usr/local/sbin/kiwi-killswitchd
BUS_CONF="/etc/dbus-1/system.d/$BUS_NAME.conf"
UNIT_DIR=/etc/systemd/system
FOR_ALL=/etc/kiwi-killswitch/gui-for-all
ALL_LIB=/usr/local/lib/kiwi-killswitch
ALL_BIN=/usr/local/bin/kiwi-killswitch-settings
ALL_DATA=/usr/local/share

say()  { printf ':: %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die()  { printf 'error: %s\n' "$*" >&2; exit 1; }

# put <mode> <source> <target>: the new file beside the old one, then one
# rename. An update cut short (a full disk, a kill) leaves the one or the
# other in place, never half of a file.
# A failed write stops here: the rollback runs with `set +e`, and there a
# half-written file took the place of the good one.
put() {
    local tmp
    tmp="$(dirname "$3")/.$(basename "$3").new"
    mkdir -p "$(dirname "$3")" || return 1
    if ! install -m"$1" "$2" "$tmp" || ! mv -f "$tmp" "$3"; then
        rm -f "$tmp"
        return 1
    fi
}

# The admin group this distribution uses: wheel on Fedora, Arch, openSUSE and
# Alpine; sudo on Debian and Ubuntu, which have no wheel group. The bus policy
# grants passwordless control to that group, so it must be the one admins are
# actually in.
admin_group() {
    local g
    for g in wheel sudo admin; do
        grep -q "^$g:" /etc/group 2>/dev/null && { echo "$g"; return 0; }
    done
    return 1
}

# With no explicit scope, do the sensible thing for whoever is running us.
if [[ -z $SCOPE ]]; then
    if [[ $EUID -eq 0 ]]; then SCOPE=system; else SCOPE=user; fi
fi

want_gui() {
    [[ ${KIWI_GUI:-} == 0 ]] && return 1
    [[ -n ${KIWI_GUI:-} ]] && return 0
    [[ -e /usr/lib64/girepository-1.0/Gtk-4.0.typelib ||
       -e /usr/lib/girepository-1.0/Gtk-4.0.typelib ]]
}

# ---------------- the app and the extension, for one person or for all -------
# gui_files <lib dir> <launcher> <data dir>
gui_files() {
    local lib="$1" bin="$2" data="$3" f
    mkdir -p "$lib/data" "$(dirname "$bin")" "$data/gnome-shell/extensions/$EXT_UUID"
    for f in extension.js metadata.json; do
        put 644 "$SRC/extension/$f" "$data/gnome-shell/extensions/$EXT_UUID/$f"
    done
    # the new copy complete beside the old one first, then swapped: the old
    # one was deleted before the copy, and a copy that failed left no app.
    # Stopped between the two renames last time: the old one is put back first.
    if [[ ! -d $lib/kiwi_killswitch && -d $lib/.kiwi_killswitch.old ]]; then
        mv -T "$lib/.kiwi_killswitch.old" "$lib/kiwi_killswitch"
    fi
    rm -rf "${lib:?}/.kiwi_killswitch.new" "${lib:?}/.kiwi_killswitch.old"
    # a copy cut short by a full disk is not left there to keep it full
    cp -r "$SRC/src/kiwi_killswitch" "$lib/.kiwi_killswitch.new" \
        || { rm -rf "${lib:?}/.kiwi_killswitch.new"; return 1; }
    find "$lib/.kiwi_killswitch.new" -name __pycache__ -type d -prune -exec rm -rf {} +
    # readable for everybody, whatever the umask and the source's modes were
    chmod -R u=rwX,go=rX "$lib/.kiwi_killswitch.new"
    if [[ -d $lib/kiwi_killswitch ]]; then mv -T "$lib/kiwi_killswitch" "$lib/.kiwi_killswitch.old"; fi
    mv -T "$lib/.kiwi_killswitch.new" "$lib/kiwi_killswitch"
    rm -rf "${lib:?}/.kiwi_killswitch.old"
    # the stock icon, kept for "back to the stock icon" in Preferences
    put 644 "$SRC/data/kiwi-killswitch.svg" "$lib/data/kiwi-killswitch.svg"
    # -P: a folder named like the package in the current directory must not
    # stand in for it
    # %q: a home folder with a space or a quote in its name
    cat > "$bin.new" <<EOW
#!/usr/bin/env bash
export PYTHONPATH=$(printf %q "$lib")"\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -P -m kiwi_killswitch.ui "\$@"
EOW
    chmod 755 "$bin.new" && mv -f "$bin.new" "$bin" || { rm -f "$bin.new"; return 1; }
    mkdir -p "$data/applications"
    put 644 "$SRC/data/kiwi-killswitch.desktop" "$data/applications/$APP_ID.desktop"
}

gui_files_remove() {
    local lib="$1" bin="$2" data="$3"
    rm -rf "$data/gnome-shell/extensions/$EXT_UUID" "${lib:?}"
    rm -f "$bin" "$data/applications/$APP_ID.desktop" \
          "$data/icons/hicolor/scalable/apps/$APP_ID.svg"
}

gui_caches() {
    command -v gtk-update-icon-cache >/dev/null 2>&1 && \
        gtk-update-icon-cache -qtf "$1/icons/hicolor" 2>/dev/null || true
    command -v update-desktop-database >/dev/null 2>&1 && \
        update-desktop-database -q "$1/applications" 2>/dev/null || true
}

# ---------------- system scope (root): the daemon ---------------------------
# "the command that installs <need>… here", from kiwi when it is installed
pkg_hint() {
    local k
    for k in /usr/local/bin/kiwi "$(command -v kiwi 2>/dev/null)"; do
        [[ -n $k && -x $k ]] && "$k" pkg-hint "$@" 2>/dev/null && return
    done
    echo "install them with your package manager"
}

sys_preflight() {
    [[ $EUID -eq 0 ]] || die "system scope needs root — try: sudo $0 $ACTION"
    local missing=()
    for t in nft ip nmcli python3; do
        command -v "$t" >/dev/null 2>&1 || missing+=("$t")
    done
    (( ${#missing[@]} )) && die "missing required tools: ${missing[*]} — $(pkg_hint "${missing[@]}")"
    python3 -c 'import gi; gi.require_version("Gio","2.0")' 2>/dev/null \
        || die "python3 PyGObject (gi) is required — $(pkg_hint pygobject)"
    command -v wg        >/dev/null 2>&1 || warn "wg not found — WireGuard endpoint detection will be limited"
    command -v resolvectl >/dev/null 2>&1 || warn "resolvectl not found — DNS steering will be skipped"
    return 0
}

# The settings and the rulesets name the network's gateways and servers:
# root's only. Versions before 0.8.2 left them readable by everyone. A file the
# daemon renames between the test and chmod is gone, which is no failure.
private_files() {
    local f
    for f in /etc/kiwi-killswitch/config.json{,.bak,.tmp,.bak.tmp} \
             /run/kiwi-killswitch.nft /run/kiwi-killswitch-boot.nft; do
        if [[ -f "$f" && ! -L "$f" ]]; then chmod 600 "$f" 2>/dev/null || true; fi
    done
}

# The root files an update replaces. Kept aside until the new daemon answers:
# one that does not was left running, nobody could reach it, and the update
# said "installed".
SYS_FILES=("$DAEMON" "$CLI" "$BUS_CONF" "$UNIT_DIR/kiwi-killswitchd.service"
           "$UNIT_DIR/kiwi-killswitch-boot.service")
PREV=""

answers() {
    # (3: it answers, and refuses the network's file). At most 5 s: a daemon
    # that owns the name and hangs held each ask for the bus's 30 s.
    [[ -x $CLI ]] || return 1
    timeout 5 "$CLI" status >/dev/null 2>&1 || [[ $? == 3 ]]
}

now() { date +%s; }

# The daemon's process, 0 while none runs
main_pid() {
    local p
    p="$(systemctl show -p MainPID --value kiwi-killswitchd.service 2>/dev/null)" || p=0
    echo "${p:-0}"
}

bus_reload() {
    # ReloadConfig is the canonical trigger and works for dbus-daemon AND
    # dbus-broker; the systemctl calls are only a fallback for odd setups.
    busctl call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus \
        ReloadConfig 2>/dev/null \
        || systemctl reload dbus-broker 2>/dev/null \
        || systemctl reload dbus 2>/dev/null || true
}

# Put back what the update replaced, and start it. Also on the way out of an
# update that stopped half-way (the EXIT trap).
# 0 when the previous version answers again. A file that could not be put
# back keeps the copies: they were deleted, and a full disk left no daemon at
# all.
roll_back() {
    set +e
    local f b ok=1 back=0 t0
    [[ -n $PREV && -d $PREV ]] || return 0
    for f in "${SYS_FILES[@]}"; do
        b="$PREV/$(basename "$f")"
        [[ -f $b ]] || continue
        # not replaced yet: nothing to write, and no "could not put back"
        # when its folder is what refused the update
        if cmp -s "$b" "$f" && [[ $(stat -c %a "$b") == $(stat -c %a "$f") ]]; then
            back=1
        elif put "$(stat -c %a "$b")" "$b" "$f"; then
            back=1
        else
            ok=0
            warn "could not put $f back; the previous version is kept in $PREV"
        fi
    done
    (( ok )) && rm -rf "$PREV"
    PREV=""
    (( back )) || return 2          # a first install: there is nothing to go back to
    bus_reload
    systemctl daemon-reload
    systemctl restart kiwi-killswitchd.service
    t0=$(now)
    until answers; do
        (( $(now) - t0 < 30 )) || return 1
        sleep 0.25
    done
    (( ok ))
}

# An update that stopped part-way (a file that could not be written): the
# files it had replaced go back, and it says how that went.
stopped() {
    local rc=$? r
    if (( rc )) && [[ -n $PREV ]]; then
        roll_back; r=$?
        case $r in
            0) warn "update not installed; the previous version runs again" ;;
            1) warn "update not installed, and the previous version is not back in full — check: journalctl -u kiwi-killswitchd" ;;
        esac
    fi
    exit "$rc"
}

sys_install() {
    sys_preflight
    say "installing kiwi-killswitchd (root daemon) + D-Bus service"
    local was=0 f
    answers && was=1
    PREV="$(mktemp -d /run/kiwi-killswitch-update.XXXXXX)"
    for f in "${SYS_FILES[@]}"; do
        if [[ -f $f ]]; then cp -p "$f" "$PREV/"; fi
    done
    trap stopped EXIT
    put 755 "$SRC/daemon/kiwi-killswitchd" "$DAEMON"
    put 755 "$SRC/bin/kiwi-killswitch"     "$CLI"
    local grp
    grp="$(admin_group)" || { grp=""; warn "no wheel, sudo or admin group — only root can control the daemon"; }
    # the shipped policy names wheel; write this machine's admin group instead
    # (no group at all: drop that <policy> block, root keeps its own)
    if [[ -n $grp ]]; then
        sed "s/<policy group=\"wheel\">/<policy group=\"$grp\">/" "$SRC/data/dbus/$BUS_NAME.conf" \
            > "$PREV/policy"
    else
        sed '/<policy group="wheel">/,/<\/policy>/d' "$SRC/data/dbus/$BUS_NAME.conf" \
            > "$PREV/policy"
    fi
    put 644 "$PREV/policy" "$BUS_CONF"
    say "passwordless control for members of '${grp:-<none>}' (D-Bus policy)"
    put 644 "$SRC/data/systemd/kiwi-killswitchd.service" "$UNIT_DIR/kiwi-killswitchd.service"
    put 644 "$SRC/data/systemd/kiwi-killswitch-boot.service" "$UNIT_DIR/kiwi-killswitch-boot.service"
    install -dm755 /etc/kiwi-killswitch
    [[ -f /etc/kiwi-killswitch/config.json ]] || \
        (umask 077 && printf '{}\n' > /etc/kiwi-killswitch/config.json)
    private_files

    # The system bus must reload to honour the new policy (passwordless wheel).
    bus_reload

    systemctl daemon-reload
    systemctl enable kiwi-killswitch-boot.service 2>/dev/null || true
    systemctl enable kiwi-killswitchd.service 2>/dev/null || true
    systemctl restart kiwi-killswitchd.service

    # Name ownership is asynchronous — returning before it lands makes the very
    # first CLI or GUI call fail for no visible reason. Wait for a real method
    # call to succeed, not merely for the name to appear: those are different
    # moments, and only the second one means the daemon is usable.
    # Before an update is taken back, a daemon that is still starting is
    # waited for, one that died is not. Waiting 30 s for either sent a slow
    # machine back to the old version at every update: lookups of a VPN
    # server's name that a firewall drops hold a starting daemon up for 16 s
    # each. Past 30 s, only the same process counts as still starting, up
    # to five minutes; one that ended or was started again is a failed one.
    # (The rules stay loaded through all of it: nothing here touches them,
    # and a daemon that stops leaves them in the kernel.)
    # By the clock, not by counting asks: each one can take up to 5 s.
    local ready=0 pid=0 t0 t
    t0=$(now)
    while :; do
        if answers; then ready=1; break; fi
        t=$(( $(now) - t0 ))
        if (( ! was )); then
            (( t < 10 )) || break
        elif (( t >= 30 )); then
            if (( pid == 0 )); then
                pid="$(main_pid)"
                (( pid > 0 )) || break
                say "the new daemon is still starting — waiting for it (up to 5 minutes)"
            elif [[ "$(main_pid)" != "$pid" ]] || (( t >= 300 )); then
                break
            fi
        fi
        sleep 0.25
    done
    if (( ! ready && was )); then
        warn "the new daemon is not answering on $BUS_NAME — putting the previous version back"
        if roll_back; then
            die "update not installed; the previous version runs again — check: journalctl -u kiwi-killswitchd"
        fi
        die "update not installed, and the previous version is not back in full — check: journalctl -u kiwi-killswitchd"
    fi
    rm -rf "$PREV"
    PREV=""
    if (( ! ready )); then
        warn "the daemon is not answering on $BUS_NAME — check: journalctl -u kiwi-killswitchd"
    fi
    # again: the old daemon saved until it stopped, and it saved 0644
    private_files

    if [[ -e $FOR_ALL ]]; then
        say "installing the settings app and the GNOME extension for everybody -> /usr/local"
        # a strict umask of root's must not make folders nobody else can enter
        (umask 022; gui_files "$ALL_LIB" "$ALL_BIN" "$ALL_DATA")
        install -Dm644 "$SRC/data/kiwi-killswitch.svg" \
            "$ALL_DATA/icons/hicolor/scalable/apps/$APP_ID.svg"
        gui_caches "$ALL_DATA"
    elif [[ -d $ALL_LIB ]]; then
        say "$FOR_ALL is gone — removing the app and the extension for everybody"
        gui_files_remove "$ALL_LIB" "$ALL_BIN" "$ALL_DATA"
        gui_caches "$ALL_DATA"
    fi

    if systemctl is-active --quiet firewalld; then
        say "firewalld is active — that is fine. Our chains run at priority -10,"
        say "ahead of firewalld's at 10, so both apply."
    fi
    say "installed. Control it from the GNOME toggle, the settings app, or:"
    say "  kiwi-killswitch status | list | vpn <name> | apply | arm | disarm"
}

sys_update() { sys_install; }

sys_uninstall() {
    [[ $EUID -eq 0 ]] || die "system scope needs root — try: sudo $0 uninstall"
    # Disarm FIRST. Removing the daemon while armed leaves the machine blocked
    # with the tool that unblocks it already deleted.
    say "disarming before removal"
    if ! "$CLI" disarm >/dev/null 2>&1; then
        # The daemon is not answering, so nothing has undone what it changed on
        # this machine: resolver overrides, management rules, the armed flag.
        # Deleting the tables alone would leave DNS steered at a tunnel that is
        # about to be unreachable. Its panic path does the whole teardown
        # without needing the bus.
        if [[ -x $DAEMON ]]; then
            "$DAEMON" --panic >/dev/null 2>&1 || true
        fi
    fi
    # Stopped before its tables go: a daemon still running put them back
    # (TableMonitor), and stopped a moment later it left them loaded.
    systemctl disable --now kiwi-killswitchd.service 2>/dev/null || true
    systemctl disable --now kiwi-killswitch-boot.service 2>/dev/null || true
    nft delete table inet kiwi_ks 2>/dev/null || true
    nft delete table netdev kiwi_ks_egress 2>/dev/null || true
    # Rules that are still there keep the tools that remove them: deleted, the
    # computer stayed blocked with nothing left to unblock it.
    if nft list tables 2>/dev/null | grep -qxE 'table (inet kiwi_ks|netdev kiwi_ks_egress)'; then
        die "the kill switch's rules could not be removed, so nothing was uninstalled — run: $DAEMON --panic"
    fi
    rm -f "$DAEMON" "$CLI" \
          "$BUS_CONF" \
          "$UNIT_DIR/kiwi-killswitchd.service" \
          "$UNIT_DIR/kiwi-killswitch-boot.service" \
          /run/kiwi-killswitch.nft /run/kiwi-killswitch-boot.nft
    if [[ -d $ALL_LIB ]]; then
        gui_files_remove "$ALL_LIB" "$ALL_BIN" "$ALL_DATA"
        gui_caches "$ALL_DATA"
    fi
    busctl call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus \
        ReloadConfig 2>/dev/null || true
    systemctl daemon-reload
    if [[ $PURGE == 1 ]]; then
        # our own files only: network.json is a Kiwi network's, written by
        # kiwi-server's agent, and not ours to delete; nor is gui-for-all
        rm -f /etc/kiwi-killswitch/config.json /etc/kiwi-killswitch/config.json.bak \
              /etc/kiwi-killswitch/config.json.tmp /etc/kiwi-killswitch/config.json.bak.tmp
        rmdir /etc/kiwi-killswitch 2>/dev/null || true
        if [[ -e /etc/kiwi-killswitch/network.json ]]; then
            say "removed, settings included (--purge). Kept network.json — it belongs to your Kiwi network."
        elif [[ -e $FOR_ALL ]]; then
            say "removed, settings included (--purge). Kept $FOR_ALL — whoever manages this computer made it."
        else
            say "removed, settings included (--purge)."
        fi
    else
        say "removed. Kept /etc/kiwi-killswitch (your settings) — uninstall with --purge to drop them too."
    fi
}

# ---------------- user scope ------------------------------------------------
# The settings app is a Python package (src/kiwi_killswitch, with the kit
# copied from kiwi-template) in ~/.local/lib/kiwi-killswitch, started by a
# launcher, ~/.local/bin/kiwi-killswitch-settings: the command the desktop
# entry and the Quick Settings toggle run. The app keeps its own settings
# (window size, the icon chosen in Preferences) in ~/.config/kiwi-killswitch;
# the kill switch's settings stay with the daemon, in /etc/kiwi-killswitch.
APP_LIB="$HOME/.local/lib/kiwi-killswitch"
APP_BIN="$HOME/.local/bin/kiwi-killswitch-settings"
APP_CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}/kiwi-killswitch"

# Has the person chosen an icon in Preferences → Appearance? Then an update
# must not put the stock one back: the app wrote theirs where it goes.
custom_icon() {
    [[ -f "$APP_CONFIG/settings.json" ]] || return 1
    python3 - "$APP_CONFIG/settings.json" <<'PY'
import json, sys
try:
    s = json.load(open(sys.argv[1]))
except (OSError, ValueError):
    sys.exit(1)
custom = s.get("kit.icon_file") or s.get("kit.icon_color") or s.get("kit.icon_style", "classic") != "classic"
sys.exit(0 if custom else 1)
PY
}

user_install() {
    if ! want_gui; then
        say "no GTK4/GNOME stack (or KIWI_GUI=0) — skipping extension + settings app"
        return
    fi
    local data="${XDG_DATA_HOME:-$HOME/.local/share}"
    if [[ -d $ALL_LIB/kiwi_killswitch ]]; then
        # A copy in the home folder comes first for GNOME Shell and for the
        # app grid, and nobody would update it any more. The extension stays
        # enabled: it is the same one, from /usr/local now.
        if [[ -e $APP_LIB || -e $APP_BIN || -e $data/gnome-shell/extensions/$EXT_UUID ]]; then
            gui_files_remove "$APP_LIB" "$APP_BIN" "$data"
            gui_caches "$data"
            say "removed your own copy: this computer has the app and the extension for everybody, in /usr/local"
            say "log out and back in to load that extension"
        else
            say "nothing to install: this computer has the app and the extension for everybody, in /usr/local"
        fi
        return
    fi
    say "installing the GNOME extension and the settings app -> $data/gnome-shell/extensions/$EXT_UUID, $APP_LIB"
    gui_files "$APP_LIB" "$APP_BIN" "$data"
    # one scalable icon rather than a pile of bitmaps, as kiwi-updater does
    local icon="$data/icons/hicolor/scalable/apps/$APP_ID.svg"
    if custom_icon && [[ -f $icon ]]; then
        say "kept the app icon chosen in Preferences"
    elif custom_icon && PYTHONPATH="$APP_LIB" python3 -P -c '
import sys
from kiwi_killswitch import INFO
from kiwi_killswitch.kit import icon
from kiwi_killswitch.kit.settings import Store
sys.exit(1 if icon.apply(INFO, Store(INFO, {})) else 0)' 2>/dev/null; then
        # a plain uninstall removes the icon and keeps the choice, so after a
        # reinstall the launcher had none at all while this said "kept"
        say "made the app icon chosen in Preferences again"
    else
        custom_icon && warn "the app icon chosen in Preferences cannot be made (its file is gone?) — the stock icon instead"
        install -Dm644 "$SRC/data/kiwi-killswitch.svg" "$icon"
    fi
    gui_caches "$data"

    command -v gnome-extensions >/dev/null 2>&1 && \
        gnome-extensions enable "$EXT_UUID" 2>/dev/null || true

    local grp; grp="$(admin_group)" || grp=wheel
    local me; me="$(id -un)"
    id -nG | tr ' ' '\n' | grep -qx "$grp" || \
        warn "$me is not in the '$grp' group — only administrators can use the kill switch, except for what a Kiwi network that manages this computer allows. To make $me one: sudo usermod -aG $grp $me, then log in again"

    say "installed — log out and back in (or Alt+F2 'r' on X11) to load the extension"
}

user_update() { user_install; }

user_uninstall() {
    local data="${XDG_DATA_HOME:-$HOME/.local/share}"
    # not while everybody's copy is there: it is the same extension
    [[ -d $ALL_LIB/kiwi_killswitch ]] || ! command -v gnome-extensions >/dev/null 2>&1 || \
        gnome-extensions disable "$EXT_UUID" 2>/dev/null || true
    gui_files_remove "$APP_LIB" "$APP_BIN" "$data"
    gui_caches "$data"
    if [[ $PURGE == 1 ]]; then
        # only the app's own files: icons/ holds pictures the person put there
        rm -f "$APP_CONFIG/settings.json" "$APP_CONFIG/settings.tmp" "$APP_CONFIG/window.json"
        rmdir "$APP_CONFIG" 2>/dev/null || true
        if [[ -d $APP_CONFIG/icons ]]; then
            say "extension + settings app removed, its window size and icon choice too (--purge). Kept your own icons in $APP_CONFIG/icons"
        else
            say "extension + settings app removed, its window size and icon choice too (--purge)"
        fi
    else
        say "extension + settings app removed. Kept $APP_CONFIG (window size, icon choice) — uninstall with --purge to drop it too."
    fi
}

case "$ACTION" in
    install|update|uninstall) ;;
    *) die "usage: $0 {install|update|uninstall [--purge]}   (KIWI_SCOPE=system|user)" ;;
esac

case "$SCOPE" in
    system) "sys_$ACTION" ;;
    user)   "user_$ACTION" ;;
    *) die "unknown KIWI_SCOPE: $SCOPE" ;;
esac
