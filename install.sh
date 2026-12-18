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

say()  { printf ':: %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die()  { printf 'error: %s\n' "$*" >&2; exit 1; }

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

sys_install() {
    sys_preflight
    say "installing kiwi-killswitchd (root daemon) + D-Bus service"
    install -Dm755 "$SRC/daemon/kiwi-killswitchd" "$DAEMON"
    install -Dm755 "$SRC/bin/kiwi-killswitch"     "$CLI"
    local grp
    grp="$(admin_group)" || { grp=""; warn "no wheel, sudo or admin group — only root can control the daemon"; }
    # the shipped policy names wheel; write this machine's admin group instead
    # (no group at all: drop that <policy> block, root keeps its own)
    mkdir -p /etc/dbus-1/system.d
    if [[ -n $grp ]]; then
        sed "s/<policy group=\"wheel\">/<policy group=\"$grp\">/" "$SRC/data/dbus/$BUS_NAME.conf" \
            > "/etc/dbus-1/system.d/$BUS_NAME.conf"
    else
        sed '/<policy group="wheel">/,/<\/policy>/d' "$SRC/data/dbus/$BUS_NAME.conf" \
            > "/etc/dbus-1/system.d/$BUS_NAME.conf"
    fi
    chmod 644 "/etc/dbus-1/system.d/$BUS_NAME.conf"
    say "passwordless control for members of '${grp:-<none>}' (D-Bus policy)"
    install -Dm644 "$SRC/data/systemd/kiwi-killswitchd.service" \
        /etc/systemd/system/kiwi-killswitchd.service
    install -Dm644 "$SRC/data/systemd/kiwi-killswitch-boot.service" \
        /etc/systemd/system/kiwi-killswitch-boot.service
    install -dm755 /etc/kiwi-killswitch
    [[ -f /etc/kiwi-killswitch/config.json ]] || \
        printf '{}\n' > /etc/kiwi-killswitch/config.json

    # The system bus must reload to honour the new policy (passwordless wheel).
    # ReloadConfig is the canonical trigger and works for dbus-daemon AND
    # dbus-broker; the systemctl calls are only a fallback for odd setups.
    busctl call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus \
        ReloadConfig 2>/dev/null \
        || systemctl reload dbus-broker 2>/dev/null \
        || systemctl reload dbus 2>/dev/null || true

    systemctl daemon-reload
    systemctl enable kiwi-killswitch-boot.service 2>/dev/null || true
    systemctl enable kiwi-killswitchd.service 2>/dev/null || true
    systemctl restart kiwi-killswitchd.service

    # Name ownership is asynchronous — returning before it lands makes the very
    # first CLI or GUI call fail for no visible reason. Wait for a real method
    # call to succeed, not merely for the name to appear: those are different
    # moments, and only the second one means the daemon is usable.
    local ready=0
    for _ in $(seq 40); do
        if "$CLI" status >/dev/null 2>&1; then ready=1; break; fi
        sleep 0.25
    done
    if (( ! ready )); then
        warn "the daemon is not answering on $BUS_NAME — check: journalctl -u kiwi-killswitchd"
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
    nft delete table inet kiwi_ks 2>/dev/null || true
    nft delete table netdev kiwi_ks_egress 2>/dev/null || true

    systemctl disable --now kiwi-killswitchd.service 2>/dev/null || true
    systemctl disable --now kiwi-killswitch-boot.service 2>/dev/null || true
    rm -f "$DAEMON" "$CLI" \
          "/etc/dbus-1/system.d/$BUS_NAME.conf" \
          /etc/systemd/system/kiwi-killswitchd.service \
          /etc/systemd/system/kiwi-killswitch-boot.service \
          /run/kiwi-killswitch.nft /run/kiwi-killswitch-boot.nft
    busctl call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus \
        ReloadConfig 2>/dev/null || true
    systemctl daemon-reload
    if [[ $PURGE == 1 ]]; then
        # our own files only: network.json is a Kiwi network's, written by
        # kiwi-server's agent, and not ours to delete
        rm -f /etc/kiwi-killswitch/config.json /etc/kiwi-killswitch/config.json.bak \
              /etc/kiwi-killswitch/config.json.tmp /etc/kiwi-killswitch/config.json.bak.tmp
        rmdir /etc/kiwi-killswitch 2>/dev/null || true
        if [[ -e /etc/kiwi-killswitch/network.json ]]; then
            say "removed, settings included (--purge). Kept network.json — it belongs to your Kiwi network."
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
    local ext_dir="${XDG_DATA_HOME:-$HOME/.local/share}/gnome-shell/extensions/$EXT_UUID"
    say "installing GNOME extension -> $ext_dir"
    mkdir -p "$ext_dir"
    cp "$SRC/extension/extension.js" "$SRC/extension/metadata.json" "$ext_dir/"

    say "installing the settings app -> $APP_LIB"
    mkdir -p "$APP_LIB" "$(dirname "$APP_BIN")"
    rm -rf "${APP_LIB:?}/kiwi_killswitch" "$APP_LIB/data"
    cp -r "$SRC/src/kiwi_killswitch" "$APP_LIB/kiwi_killswitch"
    find "$APP_LIB" -name __pycache__ -type d -prune -exec rm -rf {} +
    # the stock icon, kept for "back to the stock icon" in Preferences
    install -Dm644 "$SRC/data/kiwi-killswitch.svg" "$APP_LIB/data/kiwi-killswitch.svg"
    # -P: a folder named like the package in the current directory must not
    # stand in for it
    cat > "$APP_BIN" <<EOW
#!/usr/bin/env bash
export PYTHONPATH="$APP_LIB\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -P -m kiwi_killswitch.ui "\$@"
EOW
    chmod 755 "$APP_BIN"
    local data="${XDG_DATA_HOME:-$HOME/.local/share}"
    install -Dm644 "$SRC/data/kiwi-killswitch.desktop" \
        "$data/applications/$APP_ID.desktop"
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
    command -v gtk-update-icon-cache >/dev/null 2>&1 && \
        gtk-update-icon-cache -qtf "$data/icons/hicolor" 2>/dev/null || true
    command -v update-desktop-database >/dev/null 2>&1 && \
        update-desktop-database -q "$data/applications" 2>/dev/null || true

    command -v gnome-extensions >/dev/null 2>&1 && \
        gnome-extensions enable "$EXT_UUID" 2>/dev/null || true

    local grp; grp="$(admin_group)" || grp=wheel
    id -nG "$USER" | tr ' ' '\n' | grep -qx "$grp" || \
        warn "$USER is not in the '$grp' group — the daemon's bus policy will deny it. Fix: sudo usermod -aG $grp $USER, then log in again"

    say "installed — log out and back in (or Alt+F2 'r' on X11) to load the extension"
}

user_update() { user_install; }

user_uninstall() {
    local ext_dir="${XDG_DATA_HOME:-$HOME/.local/share}/gnome-shell/extensions/$EXT_UUID"
    command -v gnome-extensions >/dev/null 2>&1 && \
        gnome-extensions disable "$EXT_UUID" 2>/dev/null || true
    rm -rf "$ext_dir"
    local data="${XDG_DATA_HOME:-$HOME/.local/share}"
    rm -f "$APP_BIN" \
          "$data/applications/$APP_ID.desktop" \
          "$data/icons/hicolor/scalable/apps/$APP_ID.svg"
    rm -rf "${APP_LIB:?}"
    command -v gtk-update-icon-cache >/dev/null 2>&1 && \
        gtk-update-icon-cache -qtf "$data/icons/hicolor" 2>/dev/null || true
    command -v update-desktop-database >/dev/null 2>&1 && \
        update-desktop-database -q "$data/applications" 2>/dev/null || true
    if [[ $PURGE == 1 ]]; then
        rm -rf "${APP_CONFIG:?}"
        say "extension + settings app removed, its window size and icon choice too (--purge)"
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
