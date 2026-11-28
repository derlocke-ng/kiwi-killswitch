#!/usr/bin/env python3
"""Headless smoke test for the settings app — run it through tests/run.sh gui.

Builds the real window against a fake daemon, once per state the daemon can
report, and checks the one thing that must never be wrong: what the hero card
says. Then builds every settings page, so a typo in one cannot hide until
someone clicks on it.

Needs a Wayland display; run.sh provides a private headless one (mutter) on a
private session bus, so nothing appears on, or talks to, the real desktop.
"""
import importlib.machinery
import importlib.util
import os
import sys

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ld = importlib.machinery.SourceFileLoader(
    "ksgui", os.path.join(HERE, "..", "gui", "kiwi-killswitch-settings"))
spec = importlib.util.spec_from_loader("ksgui", ld)
gui = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
ld.exec_module(gui)

CONFIG = {"vpn": "wg-home", "mode": "full", "trusted_node": "", "auto_node": "0",
          "dns_mode": "tunnel", "dns_custom": "", "dns_dot": "0", "dns_search": "",
          "bypass_subnets": "", "allow_lan": "0", "allow_in_ports": "22",
          "mgmt_subnets": "", "strict_input": "0", "hardening": "strict",
          "hardening_confirmed": "0", "instant_apply": "0", "developer_mode": "1",
          "deadman_sec": "0", "hardening_confirm_sec": "90",
          "doh_servers": "1.1.1.1 9.9.9.9", "doh_path": "/dns-query"}


class FakeDaemon:
    def __init__(self, status):
        self._status = dict({"armed": True, "enforcing": True, "mode": "full",
                             "exit_iface": "", "vpn": "wg-home", "dns_path": "tunnel",
                             "hardening": "strict", "node": "", "conflicts": "",
                             "pending": 0, "detail": ""}, **status)
        self.modes_set = []

    def set_mode(self, mode):
        self.modes_set.append(mode)

    def status(self):
        return dict(self._status)

    def config(self):
        return dict(CONFIG)

    def pending(self):
        return {}

    def list_vpns(self):
        return [("wg-home", "wireguard", "yes"), ("work-ovpn", "vpn", "no")]

    def list_nodes(self):
        return [{"name": "m1", "ip": "192.168.50.1", "mac": "", "dns": "192.168.50.1"}]

    def watch(self, cb):
        pass

    def __getattr__(self, name):            # set_pending, apply, arm, ...
        return lambda *a, **k: None


def labels(widget, css):
    out = []
    child = widget.get_first_child()
    while child:
        if isinstance(child, Gtk.Label) and css in child.get_css_classes():
            out.append(child.get_label())
        out += labels(child, css)
        child = child.get_next_sibling()
    return out


CASES = [
    # name, status the daemon reports, hero title, hero tone, pill on the selected VPN
    ("off", {"armed": False, "enforcing": False, "state": "off"},
     "Not protecting", "off", "CONNECTED"),
    ("armed but no ruleset", {"enforcing": False, "state": "unprotected",
                              "detail": "NOT PROTECTED — firewall failed"},
     "NOT PROTECTED", "bad", "CONNECTED"),
    ("blocking", {"state": "blocking", "detail": "blocking (no permitted path)"},
     "Blocking everything", "warn", "CONNECTED"),
    ("tunnel is the exit", {"state": "protected", "exit_iface": "wg0",
                            "detail": "protected via wg0"},
     "Protected", "ok", "PROTECTING"),
    ("a trusted node is the exit", {"state": "trusted-node", "exit_iface": "enp3s0",
                                    "node": "m1", "detail": "trusted node m1"},
     "Protected", "ok", "CONNECTED"),
    ("node mode", {"state": "dns-only", "mode": "node",
                   "detail": "DNS only: lookups forced to 192.168.50.1, internet open"},
     "DNS only — not a kill switch", "warn", "CONNECTED"),
    ("node routed elsewhere", {"state": "blocking", "exit_iface": "enp3s0", "node": "m1",
                               "detail": "trusted node m1 — but the system is routing "
                                         "through another uplink, so traffic is blocked."},
     "Blocking everything", "warn", "CONNECTED"),
    # a daemon from before the `state` field: the app has to work it out itself
    ("old daemon, node mode", {"mode": "node", "detail": "node mode: WAN open"},
     "DNS only — not a kill switch", "warn", "CONNECTED"),
    ("old daemon, protected", {"exit_iface": "wg0", "detail": "protected via wg0"},
     "Protected", "ok", "PROTECTING"),
    ("old daemon, blocking", {"detail": "blocking"}, "Blocking everything", "warn", "CONNECTED"),
]

# A Kiwi network: (name, status, hero title, hero tone, rows offered, locked)
NET = {"network": "home", "vpn": "kiwi-home", "network_vpn": "kiwi-home",
       "network_modes": "full network off",
       "network_locked": False, "network_gateways": "home gateway 10.9.0.2",
       "network_error": ""}
NET_CASES = [
    ("network, full, through the tunnel",
     dict(NET, state="protected", mode="full", network_mode="full", exit_iface="kiwi-home",
          dns_path="network", detail="protected via kiwi-home"), "Protected", "ok", 4, False),
    ("network, full, through its gateway",
     dict(NET, state="trusted-node", mode="full", network_mode="full", exit_iface="lan0",
          node="home gateway", detail="protected by home gateway"), "Protected", "ok", 4, False),
    ("network, only the network",
     dict(NET, state="dns-only", mode="network", network_mode="network", exit_iface="kiwi-home",
          detail="only home through kiwi-home, its DNS for every name, internet open"),
     "Only the network", "off", 4, False),
    ("network, only the network, tunnel not up yet",
     dict(NET, state="dns-only", mode="network", network_mode="network", exit_iface="",
          detail="waiting for kiwi-home — home unreachable, lookups blocked, internet open"),
     "Only the network", "off", 4, False),
    ("network, off", dict(NET, armed=False, enforcing=False, state="off", mode="off",
                          network_mode="off", detail="disarmed"), "Not protecting", "off", 4, False),
    ("network, your own VPN beside it",
     dict(NET, state="protected", mode="full", network_mode="own", vpn="wg-home",
          exit_iface="wg0", detail="protected via wg0"), "Protected", "ok", 4, False),
    ("network that offers only full, your own VPN and off still there",
     dict(NET, state="blocking", mode="full", network_mode="full", network_modes="full",
          detail="blocking — waiting for kiwi-home"), "Blocking everything", "warn", 3, False),
    ("network, locked to full, blocking",
     dict(NET, state="blocking", mode="full", network_mode="full", network_modes="full off",
          network_locked=True, detail="blocking — waiting for kiwi-home"),
     "Blocking everything", "warn", 2, True),
]

fails = 0


def widgets(widget, cls):
    out = []
    child = widget.get_first_child()
    while child:
        if isinstance(child, cls):
            out.append(child)
        out += widgets(child, cls)
        child = child.get_next_sibling()
    return out


def check(name, cond, detail=""):
    global fails
    fails += 0 if cond else 1
    print(f"  {'ok  ' if cond else 'FAIL'}  {name}" + (f"   [{detail}]" if detail and not cond else ""))


def run(app):
    print("== gui")
    for name, status, title, tone, pill in CASES:
        win = gui.Window(app, FakeDaemon(status))
        got_title = win.hero_title.get_label()
        tones = [c for c in win.hero.get_css_classes() if c in ("ok", "bad", "warn", "off")]
        pills = labels(win.vpn_group, "ks-pill")
        check(f"{name}: says “{title}” in the {tone} colour",
              got_title == title and tones == [tone], f"{got_title!r} {tones}")
        check(f"{name}: the selected connection is marked {pill}",
              pills[:1] == [pill], str(pills))
        check(f"{name}: no network, so no network group", not win.net_group.get_visible()
              and win.vpn_group.get_visible())
        win.destroy()

    for name, status, title, tone, nrows, locked in NET_CASES:
        d = FakeDaemon(status)
        win = gui.Window(app, d)
        tones = [c for c in win.hero.get_css_classes() if c in ("ok", "bad", "warn", "off")]
        check(f"{name}: says “{title}” in the {tone} colour",
              win.hero_title.get_label() == title and tones == [tone],
              f"{win.hero_title.get_label()!r} {tones}")
        rows = [r.get_title() for r in win._net_rows]
        checks = widgets(win.net_group, Gtk.CheckButton)
        ticked = [r.get_title() for r, c in zip(win._net_rows, checks) if c.get_active()]
        want = GLib.markup_escape_text(gui.NET_MODES[status["network_mode"]][0])   # rows parse markup
        check(f"{name}: the network's name heads {nrows} modes, the one in force ticked",
              win.net_group.get_visible() and win.net_group.get_title() == "home"
              and len(rows) == nrows and ticked == [want], f"{rows} {ticked}")
        own = GLib.markup_escape_text(gui.NET_MODES["own"][0])
        if locked:
            check(f"{name}: locked — no own VPN, no pages for what the network decides",
                  not win.vpn_group.get_visible() and own not in rows
                  and not win._nav_rows["DNS"].get_visible()
                  and not win._nav_rows["Mode and trusted node"].get_visible()
                  and win._nav_rows["Hardening"].get_visible())
        else:
            check(f"{name}: the network's modes name the network's connection, never yours",
                  all("wg-home" not in r.get_subtitle() for r in win._net_rows
                      if r.get_title() != own), str([r.get_subtitle() for r in win._net_rows]))
            check(f"{name}: your own VPN, your connections and all your pages stay",
                  rows[-2:] == [own, "Off"] and win.vpn_group.get_visible()
                  and win._nav_rows["DNS"].get_visible()
                  and win._nav_rows["Mode and trusted node"].get_visible()
                  and win._nav_rows["kiwi-nodes"].get_visible(), str(rows))
            pills = labels(win.vpn_group, "ks-pill")
            check(f"{name}: your connection is marked PROTECTING only while it does",
                  ("PROTECTING" in pills) == (status["network_mode"] == "own"
                                              and status["state"] == "protected"), str(pills))
        if locked:
            check(f"{name}: locked — shown, not changeable, set by your network",
                  all(not c.get_sensitive() for c in checks) and not win.arm_switch.get_sensitive()
                  and win.net_group.get_description() == "Set by your network.")
        else:
            check(f"{name}: the modes can be picked", all(c.get_sensitive() for c in checks)
                  and win.arm_switch.get_sensitive())
        win.destroy()

    win = gui.Window(app, FakeDaemon(dict(NET_CASES[0][1], network_vpn="work-ovpn")))
    titles = [r.get_title() for r in win._vpn_rows]
    check("the network's own connection is not in your list", titles == ["wg-home"], str(titles))
    win.destroy()

    d = FakeDaemon(NET_CASES[0][1])
    win = gui.Window(app, d)
    widgets(win.net_group, Gtk.CheckButton)[1].set_active(True)
    check("picking a mode asks the daemon for it, at once (not staged)", d.modes_set == ["network"],
          str(d.modes_set))
    win.destroy()
    win = gui.Window(app, FakeDaemon({"state": "off", "armed": False, "network": "",
                                      "network_error": "version 2 is not one this kill switch reads (1)"}))
    check("a refused network.json is said in the banner", win.warn_banner.get_revealed()
          and "version 2" in win.warn_banner.get_title(), win.warn_banner.get_title())
    win.destroy()

    win = gui.Window(app, FakeDaemon({"state": "protected", "exit_iface": "wg0"}))
    for builder in (win._page_dns, win._page_mode, win._page_nodes, win._page_reach,
                    win._page_hardening, win._page_advanced):
        try:
            win._reload()
            page = builder()
            check(f"page builds: {page.get_title()}", page is not None)
        except Exception as e:  # noqa: BLE001
            check(f"page builds: {builder.__name__}", False, repr(e))
    win.destroy()

    # The icon: one id, four places. A mismatch anywhere shows a generic icon
    # in the dock, or none in kiwi's app explorer, and nothing reports it.
    repo = os.path.join(HERE, "..")
    svg = "data/kiwi-killswitch.svg"
    with open(os.path.join(repo, "kiwi.manifest")) as fh:
        manifest = dict(ln.strip().split("=", 1) for ln in fh if "=" in ln and not ln.startswith("#"))
    with open(os.path.join(repo, "data", "kiwi-killswitch.desktop")) as fh:
        desktop = dict(ln.strip().split("=", 1) for ln in fh if "=" in ln)
    check("the manifest's ICON is the vendored icon", manifest.get("ICON") == svg, manifest.get("ICON"))
    check("the desktop entry uses the app id as its icon", desktop.get("Icon") == gui.APP_ID, desktop.get("Icon"))
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    try:
        pb = GdkPixbuf.Pixbuf.new_from_file_at_size(os.path.join(repo, svg), 64, 64)
        check("the icon renders", pb.get_width() == 64)
    except GLib.Error as e:
        check("the icon renders", False, e.message)
    check("windows carry the app's icon", Gtk.Window.get_default_icon_name() == gui.APP_ID,
          str(Gtk.Window.get_default_icon_name()))

    with open(os.environ.get("GUI_RESULT", "/dev/null"), "w") as fh:
        fh.write(str(fails))
    app.quit()
    return False


class TestApp(gui.App):
    """The real app — its real startup (stylesheet, window icon) — with only
    activation replaced, since that would talk to the real system bus."""

    def do_activate(self):
        self.hold()
        GLib.idle_add(run, self)


app = TestApp()
app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
app.run(None)
sys.exit(1 if fails else 0)
