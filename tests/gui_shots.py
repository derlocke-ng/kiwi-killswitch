#!/usr/bin/env python3
"""Pictures of the settings app, to look at: every front-page state, every page,
Preferences and About, in light and dark. Against tests/gui_fake.py's stand-in
daemon, so nothing here talks to the real one.

    tests/gui_shots.py OUTDIR [NAME-FILTER]

Needs a display of its own. Never the desktop's: with a session bus started on
the desktop's runtime folder, a preview once started a second document portal
and the desktop lost /run/user/$UID/doc. Run it in a private session with its
own runtime folder and a headless display, e.g. kiwi-server's
tools/private-session.sh with gtk4-broadwayd, or under `mutter --headless`
as tests/run.sh gui does. It refuses to run on the desktop's runtime folder.
"""
import os
import sys
import tempfile

real = "/run/user/%d" % os.getuid()
if os.path.realpath(os.environ.get("XDG_RUNTIME_DIR") or real) == real:
    sys.exit("gui_shots: refused: XDG_RUNTIME_DIR is the desktop's own; use a private session")
if len(sys.argv) < 2:
    sys.exit("usage: tests/gui_shots.py OUTDIR [NAME-FILTER]")
OUT, ONLY = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "")
os.makedirs(OUT, exist_ok=True)
# the kit writes window.json and settings.json: never into the real ~/.config
_home = tempfile.mkdtemp(prefix="ks-shots-")
for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
    os.environ[var] = os.path.join(_home, var.lower())

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gsk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gsk, Gtk  # noqa: E402

from gui_fake import NET, FakeDaemon  # noqa: E402
from kiwi_killswitch import INFO  # noqa: E402
from kiwi_killswitch.kit import about  # noqa: E402
from kiwi_killswitch.ui.app import App  # noqa: E402
from kiwi_killswitch.ui.window import Window  # noqa: E402

PROTECTED = {"state": "protected", "exit_iface": "wg0", "detail": "protected via wg0"}
NET_FULL = dict(NET, state="protected", mode="full", network_mode="full",
                exit_iface="kiwi-home", dns_path="network", detail="protected via kiwi-home")
# name, status, extra FakeDaemon arguments, what to open, size
SCENES = [
    ("off", {"armed": False, "enforcing": False, "state": "off"}, {}, None, None),
    ("protected", PROTECTED, {}, None, None),
    ("unprotected", {"enforcing": False, "state": "unprotected",
                     "detail": "NOT PROTECTED — firewall failed"}, {}, None, None),
    ("blocking", {"state": "blocking", "detail": "blocking (no permitted path)",
                  "conflicts": "riseup-ovpn"}, {}, None, None),
    ("node-mode", {"state": "dns-only", "mode": "node", "detail":
                   "DNS only: lookups forced to 192.168.50.1, internet open"},
     {"config": {"mode": "node"}}, None, None),
    ("staged", PROTECTED, {"pending": {"vpn": "work-ovpn", "allow_lan": "1",
                                       "mgmt_subnets": "192.168.0.0/16"}}, None, None),
    ("no-connections", {"armed": False, "enforcing": False, "state": "off"},
     {"vpns": [], "nodes": []}, None, None),
    ("paranoid", dict(PROTECTED, hardening="paranoid"),
     {"config": {"hardening": "paranoid"}}, None, None),
    ("net-full", NET_FULL, {}, None, None),
    ("net-network", dict(NET, state="dns-only", mode="network", network_mode="network",
                         exit_iface="kiwi-home",
                         detail="only home through kiwi-home, its DNS for every name, internet open"),
     {}, None, None),
    ("net-own", dict(NET, state="protected", mode="full", network_mode="own", vpn="wg-home",
                     exit_iface="wg0", detail="protected via wg0"), {}, None, None),
    ("net-off", dict(NET, armed=False, enforcing=False, state="off", mode="off",
                     network_mode="off", detail="disarmed"), {}, None, None),
    ("net-locked", dict(NET, state="blocking", mode="full", network_mode="full",
                        network_modes="full off", network_locked=True,
                        detail="blocking — waiting for kiwi-home"), {}, None, None),
    ("net-refused", {"state": "off", "armed": False, "network": "",
                     "network_error": "version 2 is not one this kill switch reads (1)"},
     {}, None, None),
    ("split", {"state": "dns-only", "mode": "split", "exit_iface": "wg0", "split": True,
               "split_subnets": "10.20.0.0/16", "split_domains": "corp.example",
               "detail": "only wg-home's networks through it (10.20.0.0/16), the Internet direct"},
     {"splits": [{"vpn": "wg-home", "split": "1", "subnets": "", "domains": ""}]}, None, None),
    ("page-dns", PROTECTED, {}, "dns", None),
    ("page-mode", PROTECTED, {}, "mode", None),
    ("page-nodes", PROTECTED, {}, "nodes", None),
    ("page-reach", PROTECTED, {}, "reach", None),
    ("page-hardening", PROTECTED, {}, "hardening", None),
    ("page-advanced", PROTECTED, {}, "advanced", None),
    ("net-full-page-dns", NET_FULL, {}, "dns", None),
    ("net-network-page-reach", dict(NET, state="dns-only", mode="network",
                                    network_mode="network", exit_iface="kiwi-home"),
     {}, "reach", None),
    ("net-full-page-network", NET_FULL, {}, "network", None),
    ("net-locked-page-reach", dict(NET, state="blocking", network_mode="full",
                                   network_modes="full off", network_locked=True), {}, "reach", None),
    ("net-locked-page-dns", dict(NET, state="blocking", network_mode="full",
                                 network_modes="full off", network_locked=True), {}, "dns", None),
    ("preferences", PROTECTED, {}, "preferences", None),
    ("about", PROTECTED, {}, "about", None),
    ("node-dialog", PROTECTED, {}, "node", None),
    ("narrow", NET_FULL, {}, None, (360, 640)),
]


def shoot(win, path) -> bool:
    """False while the window has not been drawn yet."""
    w, h = win.get_width(), win.get_height()
    snap = Gtk.Snapshot.new()
    Gtk.WidgetPaintable.new(win).snapshot(snap, w, h)
    node = snap.to_node()
    if node is None or not w:
        return False
    renderer = Gsk.CairoRenderer.new()
    renderer.realize_for_display(Gdk.Display.get_default())
    renderer.render_texture(node, Graphene.Rect().init(0, 0, w, h)).save_to_png(path)
    renderer.unrealize()
    print("wrote", path, flush=True)
    return True


def run(app):
    # the app's icon, as install.sh puts it into the icon theme
    icons = os.path.join(_home, "icons", "hicolor", "scalable", "apps")
    os.makedirs(icons, exist_ok=True)
    with open(os.path.join(HERE, "..", "data", "kiwi-killswitch.svg"), "rb") as src, \
            open(os.path.join(icons, f"{INFO.app_id}.svg"), "wb") as dst:
        dst.write(src.read())
    Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(
        os.path.join(_home, "icons"))
    # a picture of the end state: a switch mid-way through its animation
    # (the frame clock of a headless display may not tick it on) is no use
    Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
    styles = Adw.StyleManager.get_default()
    todo = [(s, scheme) for s in SCENES for scheme in ("light", "dark") if ONLY in s[0]]

    def step():
        if not todo:
            app.quit()
            return False
        (name, status, extra, open_, size), scheme = todo.pop(0)
        styles.set_color_scheme(Adw.ColorScheme.FORCE_DARK if scheme == "dark"
                                else Adw.ColorScheme.FORCE_LIGHT)
        win = Window(FakeDaemon(status, **extra), application=app)
        if size:
            win.set_default_size(*size)
        win.present()

        def opened():
            if open_ == "preferences":
                win.open_preferences()
            elif open_ == "about":
                about.show(INFO, win)
            elif open_ == "node":
                win._edit_node(None)
            elif open_:
                win.nav.push_by_tag(open_)
            GLib.timeout_add(700, later)
            return False

        tries = [0]

        def later():
            try:
                # a dialog sits in its own surface over the window: picture it alone
                dialog = win.get_visible_dialog()
                target = dialog if dialog is not None else win
                if not shoot(target, os.path.join(OUT, f"{name}-{scheme}.png")) and tries[0] < 20:
                    tries[0] += 1
                    win.queue_draw()
                    return True                 # not drawn yet: again in a moment
            except Exception as e:  # noqa: BLE001 - one bad picture must not stop the rest
                print(f"{name}-{scheme}: {e!r}", flush=True)
            if win.get_visible_dialog() is not None:
                win.get_visible_dialog().force_close()
            win.destroy()
            GLib.timeout_add(100, step)
            return False

        GLib.timeout_add(500, opened)
        return False

    step()


class ShotApp(App):
    def do_activate(self):
        self.hold()
        GLib.idle_add(run, self)


shots = ShotApp()
shots.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
shots.run(None)
