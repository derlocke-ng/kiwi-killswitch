#!/usr/bin/env python3
"""Headless test of the settings app — run it through tests/run.sh gui.

Builds the real window against a stand-in daemon (tests/gui_fake.py), once per
state the daemon can report, and checks the one thing that must never be
wrong: what the status card says. Then the connection list in every state,
what a tick asks the daemon for, the notes that say when a setting does
nothing, every settings page and the kit's parts (header, menu, Preferences,
About, window size).

Then the round trip: the real daemon (lab.py _serve) on this process's private
bus, and every setting in the daemon's SETTABLE changed through its row in the
app — staged (GetPending), applied (Apply, GetConfig) and shown again.

run.sh gives it a private headless display (mutter), a throwaway runtime folder
and a user + network namespace with its own bus, so nothing appears on, or
talks to, the real desktop, the real network or the real daemon.
"""
import html
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.join(HERE, "..")
sys.path.insert(0, os.path.join(REPO, "src"))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
# the kit writes window.json and settings.json: never into the real ~/.config
if not os.environ.get("XDG_CONFIG_HOME"):
    import tempfile

    _tmp = tempfile.mkdtemp(prefix="ks-gui-")
    for _var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        os.environ[_var] = os.path.join(_tmp, _var.lower())

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from gui_fake import CASES, NET_CASES, FakeDaemon  # noqa: E402
from kiwi_killswitch import APP_ID, INFO  # noqa: E402
from kiwi_killswitch.core import view  # noqa: E402
from kiwi_killswitch.core.daemon import Daemon  # noqa: E402
from kiwi_killswitch.kit import worker  # noqa: E402
from kiwi_killswitch.kit.prefs import Preferences  # noqa: E402
from kiwi_killswitch.ui.app import App  # noqa: E402
from kiwi_killswitch.ui.window import Window  # noqa: E402


def _now(work, on_done=None, on_error=None):
    """The kit's worker, without the thread: each step is done when it returns."""
    try:
        result = work()
    except Exception as e:  # noqa: BLE001
        if on_error:
            on_error(e)
        return None
    if on_done:
        on_done(result)
    return None


worker.run = _now

# the daemon's own list of settings, read from the daemon file itself
_ld = importlib.machinery.SourceFileLoader("ksd_names", os.path.join(REPO, "daemon", "kiwi-killswitchd"))
_spec = importlib.util.spec_from_loader("ksd_names", _ld)
_ksd = importlib.util.module_from_spec(_spec)
_ld.exec_module(_ksd)
SETTABLE = _ksd.SETTABLE

fails = 0


def check(name, cond, detail=""):
    global fails
    fails += 0 if cond else 1
    print(f"  {'ok  ' if cond else 'FAIL'}  {name}" + (f"   [{detail}]" if detail and not cond else ""))


def widgets(widget, cls):
    out = []
    child = widget.get_first_child()
    while child:
        if isinstance(child, cls):
            out.append(child)
        out += widgets(child, cls)
        child = child.get_next_sibling()
    return out


def labels(widget, css):
    return [w.get_label() for w in widgets(widget, Gtk.Label) if css in w.get_css_classes()]


def tone(win):
    return [c for c in win.hero.get_css_classes() if c in ("ok", "bad", "warn", "off")]


def rows(win, kind=None):
    return [(i, r, c) for i, r, c in win._entry_rows if kind is None or i["kind"] == kind]


def tick(win, kind, name=""):
    """Tick an entry of the connection list, as a click would."""
    [c for i, _r, c in rows(win, kind) if i["name"] == name or not name][0].set_active(True)


def ticked(win):
    return [i["name"] if i["kind"] == "vpn" else i["kind"]
            for i, _r, c in win._entry_rows if c and c.get_active()]


def pills(win, kind):
    return [p for _i, r, _c in rows(win, kind) for p in labels(r, "ks-pill")]


def group_note(win, group):
    """The note line at the top of a group: '' while hidden."""
    for row, _keys, _root in win._notes:
        if row.get_ancestor(Adw.PreferencesGroup) is group:
            return html.unescape(row.get_title()) if row.get_visible() else ""
    return None


def group_of(win, key):
    return win._settings[key].row.get_ancestor(Adw.PreferencesGroup)


def window(daemon, app):
    return Window(daemon, application=app)


def states(app):
    for name, status, title, tone_, pill in CASES:
        win = window(FakeDaemon(status), app)
        check(f"{name}: says “{title}” in the {tone_} colour",
              win.hero_title.get_label() == title and tone(win) == [tone_],
              f"{win.hero_title.get_label()!r} {tone(win)}")
        own = pills(win, "vpn")
        check(f"{name}: the selected connection is marked {pill}", own[:1] == [pill], str(own))
        want = ["wg-home"] if status.get("armed", True) else ["off"]
        check(f"{name}: no network, so no network entry; ticked: {want[0]}",
              not rows(win, "net") and win.only_net is None and ticked(win) == want
              and win.list_group.get_visible(), str(ticked(win)))
        win.destroy()

    for name, status, title, tone_, want, locked in NET_CASES:
        win = window(FakeDaemon(status), app)
        check(f"{name}: says “{title}” in the {tone_} colour",
              win.hero_title.get_label() == title and tone(win) == [tone_],
              f"{win.hero_title.get_label()!r} {tone(win)}")
        entries = win._entry_rows
        check(f"{name}: the network is one entry, first, “home (Kiwi network)”; ticked: {want}",
              entries[0][0]["kind"] == "net" and entries[0][1].get_title() == "home (Kiwi network)"
              and ticked(win) == [want], str(ticked(win)))
        mode = status["network_mode"]
        if want == "net" and status["network_modes"] == "full network off":
            check(f"{name}: “Only the network” under it, {'on' if mode == 'network' else 'off'}",
                  win.only_net is not None and win.only_net.get_title() == "Only the network"
                  and win.only_net.get_active() == (mode == "network"))
        elif want != "net":
            check(f"{name}: no “Only the network” while the network is not ticked",
                  win.only_net is None)
        if locked:
            check(f"{name}: locked — only the network's entry, no own VPN, no Off",
                  [i["kind"] for i, _r, _c in entries] == ["net"],
                  str([i["kind"] for i, _r, _c in entries]))
            check(f"{name}: locked — shown, not changeable, set by your network",
                  all(not c.get_sensitive() for _i, _r, c in entries if c)
                  and not win.arm_switch.get_sensitive()
                  and win.list_group.get_description() == "Set by your network."
                  and (win.only_net is None or not win.only_net.get_sensitive()))
            check(f"{name}: locked — your own VPN's settings shown, greyed, set by your network",
                  all(not win._settings[k].row.get_sensitive() for k in view.OWN_KEYS
                      if k in win._settings)
                  and "Set by your network" in (group_note(win, win.own_group) or "")
                  and win._settings["hardening"].row.get_sensitive()
                  and win._settings["mgmt_subnets"].row.get_sensitive()
                  and "only to get in" in (group_note(win, group_of(win, "mgmt_subnets")) or "")
                  and win._settings["allow_in_ports"].row.get_sensitive(),
                  group_note(win, win.own_group))
        else:
            subs = [entries[0][1].get_subtitle()] + ([win.only_net.get_subtitle()] if win.only_net else [])
            check(f"{name}: the network's entry names the network's connection, never yours",
                  all("wg-home" not in s for s in subs) and "kiwi-home" in subs[0], str(subs))
            names = [i["name"] or i["kind"] for i, _r, _c in entries]
            check(f"{name}: your own VPN — your connections — and Off stay; all your pages stay",
                  names[1:3] == ["wg-home", "work-ovpn"] and names[-1] == "off"
                  and "your own VPN" in entries[1][1].get_subtitle()
                  and all(win._nav_rows[t].get_visible() and win._nav_rows[t].get_sensitive()
                          for t in ("dns", "mode", "nodes")), str(names))
            got = pills(win, "vpn")
            check(f"{name}: your connection is marked PROTECTING only while it does",
                  ("PROTECTING" in got) == (mode == "own" and status["state"] == "protected"), str(got))
            check(f"{name}: every entry can be ticked, and the switch on the card works",
                  all(c.get_sensitive() for _i, _r, c in entries if c)
                  and win.arm_switch.get_sensitive())
        if "offers only full" in name or status["network_modes"] == "full off":
            check(f"{name}: one mode on offer — no “Only the network”, as in Quick Settings; "
                  "the entry says which mode it is",
                  win.only_net is None
                  and entries[0][1].get_subtitle().startswith("Everything through the VPN."),
                  entries[0][1].get_subtitle())
        win.destroy()

    win = window(FakeDaemon(dict(NET_CASES[0][1], network_locked=True, network_mode="network")), app)
    check("locked, both modes on offer: “Only the network” shows the file's mode, greyed",
          win.only_net is not None and win.only_net.get_active()
          and not win.only_net.get_sensitive())
    win.destroy()

    home = dict(NET_CASES[0][1], network_locked=True, network_modes="full network", network_choice=True)
    win = window(FakeDaemon(home), app)
    check("locked with a choice: “Only the network” can be switched, on and off cannot",
          win.only_net is not None and win.only_net.get_sensitive() and not win.arm_switch.get_sensitive()
          and "You choose" in win.list_group.get_description()
          and not win._settings["dns_mode"].row.get_sensitive(), win.list_group.get_description())
    win.only_net.set_active(True)
    check("...and asks for that mode", ("set_mode", ("network",)) in win.d.calls, str(win.d.calls))
    win.destroy()
    aside = dict(NET_CASES[0][1], network_locked=True, network_aside=True, armed=False, state="off")
    win = window(FakeDaemon(aside), app)
    check("locked, after root's panic: the switch on the card turns the network's protection back on",
          win.arm_switch.get_sensitive() and not win.arm_switch.get_active()
          and win.arm_switch.get_tooltip_text() == "Turn the network's protection back on",
          win.arm_switch.get_tooltip_text())
    check("...and nothing else changes", all(not c.get_sensitive() for _i, _r, c in win._entry_rows if c)
          and not win._settings["dns_mode"].row.get_sensitive())
    win.destroy()
    win = window(FakeDaemon(dict(aside, armed=True, state="protected")), app)
    check("...once it is on, not off again", not win.arm_switch.get_sensitive())
    win.destroy()
    win = window(FakeDaemon(dict(aside, network_modes="off", network_default="off")), app)
    check("...not where the file allows off alone: there is nothing to turn back on",
          not win.arm_switch.get_sensitive()
          and win.arm_switch.get_tooltip_text() != "Turn the network's protection back on",
          win.arm_switch.get_tooltip_text())
    win.destroy()
    # a person without admin rights
    fake = FakeDaemon({k: v for k, v in home.items() if k in _ksd.EVERYONE_READS})
    fake.limited = True
    win = window(fake, app)
    check("no admin rights: the status and the choice, nothing else",
          win.hero_title.get_label() == "Protected" and win.only_net is not None and win.only_net.get_sensitive()
          and [i["kind"] for i, _r, _c in win._entry_rows] == ["net"] and pills(win, "net") == ["PROTECTING"]
          and not win.arm_switch.get_visible() and not win.own_group.get_visible()
          and not win.every_group.get_visible() and len(win._list_rows) == 2
          and not win.banner.get_revealed() and not win.bar.get_revealed(), str(len(win._list_rows)))
    win.only_net.set_active(True)
    check("...the choice is asked for", fake.calls == [("set_mode", ("network",))], str(fake.calls))
    fake._status = dict(fake._status, network_locked=False)
    win.nav.push_by_tag("dns")
    win.refresh()
    check("...no network that lets them see it: for administrators only, not “daemon unavailable”",
          win.hero_title.get_label() == "For administrators only" and not win.list_group.get_visible()
          and "systemctl" not in win.hero_sub.get_label() and win.nav.get_visible_page() is win._root
          and not win._retry, win.hero_title.get_label())
    fake.limited = False
    win.refresh()
    check("...an administrator again: everything is back", win.own_group.get_visible()
          and win.every_group.get_visible() and win.arm_switch.get_visible() and win.list_group.get_visible())
    win.destroy()

    win = window(FakeDaemon(dict(NET_CASES[0][1], network_vpn="work-ovpn")), app)
    check("the network's own connection is not in your list",
          [i["name"] for i, _r, _c in rows(win, "vpn")] == ["wg-home"])
    win.destroy()

    win = window(FakeDaemon({"state": "off", "armed": False, "network": "", "network_refused": "open",
                             "network_error": "version 2 is not one this kill switch reads (1)"}), app)
    check("a refused network.json is said in the banner",
          win.banner.get_revealed() and "could not be used: version 2" in win.banner.get_title(),
          win.banner.get_title())
    win.destroy()
    left = "gateway gw: fd00:9::2 is IPv6, so it is left out; a gateway needs its IPv4 address"
    win = window(FakeDaemon(dict(NET_CASES[0][1], network_error=left)), app)
    check("a part the daemon left out of a file in force: said, and not as a refusal",
          win.banner.get_revealed() and "in use, with one part left out: gateway gw" in win.banner.get_title(),
          win.banner.get_title())
    win.destroy()

    # a refused first file holds the computer (network_held): shown as a
    # locked one, with the way out on the card, not left to spring back
    why = "it is not valid JSON (JSONDecodeError)"
    held = {"state": "blocking", "armed": True, "enforcing": True, "mode": "full", "vpn": "",
            "network": "", "network_held": True, "network_refused": "closed", "network_error": why,
            "detail": f"only WireGuard gets out: the network's file was refused ({why}), "
                      "and there was no good one yet"}
    for st_, word, colour in ((held, "Blocking everything", ["warn"]),
                              (dict(held, state="protected", exit_iface="wg0"), "Protected", ["ok"])):
        win = window(FakeDaemon(st_), app)
        sub = win.hero_sub.get_label()
        check(f"held, {st_['state']}: the card keeps its word and colour, says why and names the way out",
              win.hero_title.get_label() == word and tone(win) == colour and "was refused" in sub
              and sub.endswith("as root: kiwi-killswitch panic"), f"{win.hero_title.get_label()!r} {sub!r}")
        win.destroy()
    win = window(FakeDaemon(held), app)
    check("held: the switch on the card is fixed, and says why",
          not win.arm_switch.get_sensitive() and win.arm_switch.get_tooltip_text() == view.HELD,
          win.arm_switch.get_tooltip_text())
    check("held: one line in the list, nothing to tick",
          [(i["kind"], i["title"]) for i, _r, _c in win._entry_rows] == [("empty", "Held by your network")]
          and win.list_group.get_description() == view.HELD + ".",
          str([i["title"] for i, _r, _c in win._entry_rows]))
    check("held: what a locked computer fixes is fixed here too, and says so; the way in stays",
          all(not win._settings[k].row.get_sensitive() for k in view.OWN_KEYS + view.LOCK_KEYS
              if k in win._settings)
          and view.HELD in (group_note(win, win.own_group) or "")
          and win._settings["mgmt_subnets"].row.get_sensitive()
          and win._settings["hardening"].row.get_sensitive(),
          group_note(win, win.own_group))
    check("held: the window's title says it is held, not which connection was ticked before",
          win.header.kit_title.get_subtitle() == "Blocking everything · held by your network",
          win.header.kit_title.get_subtitle())
    check("held: the hardening page says Strict applies, whatever is chosen",
          "Strict applies until" in (group_note(win, group_of(win, "hardening")) or ""),
          group_note(win, group_of(win, "hardening")))
    check("held: the banner still says why the file was refused",
          win.banner.get_revealed() and why in win.banner.get_title(), win.banner.get_title())
    win.destroy()
    win = window(FakeDaemon(dict(held, network_held=False)), app)
    check("held by a file that says it is not locked: the switch works, the list and settings are yours",
          win.arm_switch.get_sensitive() and not any(i["kind"] == "empty" for i, _r, _c in win._entry_rows)
          and any(i["kind"] == "off" and i["can"] for i, _r, _c in win._entry_rows)
          and all(win._settings[k].row.get_sensitive() for k in view.OWN_KEYS if k in win._settings)
          and "kiwi-killswitch panic" not in win.hero_sub.get_label(),
          str([(i["kind"], i["can"]) for i, _r, _c in win._entry_rows]))
    win.destroy()
    win = window(FakeDaemon({"state": "blocking", "conflicts": "riseup-ovpn"}), app)
    check("another tunnel is named in the banner",
          win.banner.get_revealed() and "riseup-ovpn" in win.banner.get_title())
    win.destroy()
    win = window(FakeDaemon({"state": "protected", "exit_iface": "wg0", "hardening": "paranoid"},
                            config={"hardening": "paranoid"}), app)
    check("provisional Paranoid: the banner asks to confirm",
          win.banner.get_revealed() and win.banner.get_button_label() == "Confirm")
    win.destroy()

    win = window(FakeDaemon({"state": "protected"}, pending={"allow_lan": "1", "vpn": "work-ovpn"}), app)
    s = win._settings["allow_lan"]
    work = [r for i, r, _c in rows(win, "vpn") if i["name"] == "work-ovpn"][0]
    check("staged: the bar says how many, the row and the staged connection are marked",
          win.bar.get_revealed() and win.apply_label.get_label().startswith("2 changes staged")
          and "accent" in s.row.get_css_classes() and view.STAGED in s.row.get_subtitle()
          and view.STAGED in work.get_subtitle(), win.apply_label.get_label())
    win.destroy()

    win = window(FakeDaemon({"armed": False, "state": "off"}, vpns=[], nodes=[]), app)
    check("no connections: says where to add one; Off is still there",
          [i["kind"] for i, _r, _c in win._entry_rows] == ["empty", "off"]
          and win._entry_rows[0][1].get_title() == "No VPN connections yet")
    win.destroy()


def picks(app):
    """A tick is an action, at once — never staged."""
    d = FakeDaemon(NET_CASES[0][1])
    win = window(d, app)
    win.only_net.set_active(True)
    check("“Only the network” on asks the daemon for mode network, at once",
          d.calls == [("set_mode", ("network",))], str(d.calls))
    d.calls.clear()
    tick(win, "vpn", "wg-home")
    check("ticking your own connection beside a network arms it (mode own)",
          d.calls == [("arm", ("wg-home",))], str(d.calls))
    win.destroy()

    d = FakeDaemon(dict(NET_CASES[0][1], network_mode="network"))
    win = window(d, app)
    win.only_net.set_active(False)
    check("“Only the network” off asks for everything through the VPN (mode full)",
          d.calls == [("set_mode", ("full",))], str(d.calls))
    win.destroy()

    d = FakeDaemon(dict(NET_CASES[0][1], network_mode="own", vpn="wg-home"))
    win = window(d, app)
    tick(win, "net")
    check("ticking the network asks for its default mode", d.calls == [("set_mode", ("full",))],
          str(d.calls))
    d.calls.clear()
    tick(win, "off")
    check("ticking Off turns it off", d.calls == [("disarm", ())], str(d.calls))
    win.destroy()

    d = FakeDaemon({"armed": False, "enforcing": False, "state": "off"})
    win = window(d, app)
    tick(win, "vpn", "work-ovpn")
    check("without a network, ticking a connection arms it", d.calls == [("arm", ("work-ovpn",))],
          str(d.calls))
    d.calls.clear()
    win.arm_switch.set_active(True)
    check("the switch on the card arms as set up", d.calls == [("arm", ("",))], str(d.calls))
    win.destroy()

    d = FakeDaemon({"state": "protected"})
    win = window(d, app)
    tick(win, "none")
    check("“No VPN (a trusted node only)” stages no connection, applies and arms",
          d.calls == [("set_pending", ("vpn", "")), ("apply", ()), ("arm", ("",))], str(d.calls))
    win.destroy()

    d = FakeDaemon({"state": "protected"}, pending={"allow_lan": "1"})
    win = window(d, app)
    tick(win, "none")
    check("“No VPN” with other edits staged asks first, and does nothing yet",
          win._dialog is not None and d.calls == [], str(d.calls))
    win._dialog.emit("response", "cancel")
    check("...cancelled: nothing sent, the tick back on the connection in force",
          d.calls == [] and ticked(win) == ["wg-home"], f"{d.calls} {ticked(win)}")
    tick(win, "none")
    win._dialog.emit("response", "apply")
    check("...Apply All: staged, applied with the rest, armed",
          d.calls == [("set_pending", ("vpn", "")), ("apply", ()), ("arm", ("",))], str(d.calls))
    win.destroy()


class Refusing(FakeDaemon):
    """A daemon that says no to the actions named, and changes nothing."""

    def __init__(self, status, refuse=(), **kw):
        super().__init__(status, **kw)
        self._refuse = set(refuse)

    def __getattr__(self, name):
        if name in self.__dict__.get("_refuse", ()):
            def no(*a, **k):
                self.calls.append((name, a))
                raise GLib.Error("GDBus.Error:eu.kiwinetwork.KillSwitch.Error: refused in the test")
            return no
        return super().__getattr__(name)


def refusals(app):
    """A refused choice is put back: the tick, the switch and the header all
    say what the daemon says (the list used to keep showing the refusal,
    because the daemon's answer had not changed and the list was not rebuilt)."""
    d = Refusing({"state": "protected", "exit_iface": "wg0"}, refuse={"arm"})
    win = window(d, app)
    said = []
    win.toast = said.append
    tick(win, "vpn", "work-ovpn")
    check("a refused switch to another connection: the old one is ticked again",
          ticked(win) == ["wg-home"], str(ticked(win)))
    check("...the header still names it", "wg-home" in win.header.kit_title.get_subtitle(),
          win.header.kit_title.get_subtitle())
    check("...one message, one request", len(said) == 1 and d.calls == [("arm", ("work-ovpn",))],
          f"{said} {d.calls}")
    d._refuse.clear()
    d.calls.clear()
    tick(win, "vpn", "work-ovpn")
    check("...and trying again asks again", d.calls == [("arm", ("work-ovpn",))], str(d.calls))
    win.destroy()

    d = Refusing(NET_CASES[0][1], refuse={"set_mode"})
    win = window(d, app)
    win.toast = lambda _t: None
    win.only_net.set_active(True)
    check("a refused “Only the network”: the switch is off again, full stays",
          win.only_net.get_active() is False and d.calls == [("set_mode", ("network",))],
          f"{win.only_net.get_active()} {d.calls}")
    win.destroy()

    d = Refusing({"armed": False, "enforcing": False, "state": "off"}, refuse={"arm"})
    win = window(d, app)
    win.toast = lambda _t: None
    win.arm_switch.set_active(True)
    check("a refused arm: the switch is off again", win.arm_switch.get_active() is False)
    tick(win, "vpn", "work-ovpn")
    check("a refused tick while off: nothing ticked but Off",
          ticked(win) in ([], ["off"]), str(ticked(win)))
    win.destroy()

    # the answer arriving late: until it does the person's tick stays (it is
    # what they asked for); once it is a refusal, it is put back
    late = []
    keep = worker.run
    worker.run = lambda work, ok=None, bad=None: late.append((work, ok, bad))
    try:
        d = Refusing({"state": "protected", "exit_iface": "wg0"}, refuse={"arm"})
        win = window(d, app)
        win.toast = lambda _t: None
        for job in late:          # the first look at the daemon
            _now(*job)
        late.clear()
        tick(win, "vpn", "work-ovpn")
        check("while the answer is on its way, the new tick shows",
              ticked(win) == ["work-ovpn"], str(ticked(win)))
        while late:
            _now(*late.pop(0))
        check("...and when it comes back refused, the old one is ticked again",
              ticked(win) == ["wg-home"], str(ticked(win)))
        win.destroy()
    finally:
        worker.run = keep


def staged_and_nodes(app):
    d = FakeDaemon({"state": "protected"}, config={"hardening": "strict"},
                   pending={"hardening": "paranoid"})
    win = window(d, app)
    tags = {r.get_title(): labels(r, "ks-pill") for r in win._level_rows}
    check("hardening: IN USE is the level in effect, the staged one says STAGED",
          tags.get("Strict") == ["IN USE"] and tags.get("Paranoid") == ["STAGED"], str(tags))
    d._pending = {}
    win.refresh()
    tags = {r.get_title(): labels(r, "ks-pill") for r in win._level_rows}
    check("...discarded: no STAGED left", tags.get("Paranoid") == [], str(tags))
    win.destroy()

    d = FakeDaemon({"state": "protected"})
    win = window(d, app)
    d._nodes = [{"name": "m1", "ip": "192.168.50.9", "mac": "", "dns": "192.168.50.9"}]
    win.refresh()
    model = win._settings["trusted_node"].row.get_model()
    shown_ = [model.get_string(i) for i in range(model.get_n_items())]
    check("node picker: an edited address shows (the name alone did not change)",
          "m1 (192.168.50.9)" in shown_, str(shown_))
    win.destroy()


def notes(app):
    """A setting says what it does not do with the entry ticked now, in the
    words of docs/network.md's table "Which setting applies where"."""
    win = window(FakeDaemon(NET_CASES[0][1]), app)
    check("full: your own VPN's settings say they are stored, the network decides",
          "Stored: home decides these" in (group_note(win, win.own_group) or "")
          and group_note(win, win.every_group) == "", group_note(win, win.own_group))
    check("full: ...and their pages say what is used instead",
          "every name goes to home's resolvers" in (group_note(win, group_of(win, "dns_mode")) or "")
          and "home's gateways stand in" in (group_note(win, group_of(win, "trusted_node")) or "")
          and "home's gateways" in html.unescape(win.nodes_note.get_title())
          and win.nodes_note.get_visible())
    check("full: every setting for every connection applies — no note on its pages",
          all(group_note(win, group_of(win, k)) in ("", None) for k in view.KILL_KEYS
              if k in win._settings))
    win.destroy()

    win = window(FakeDaemon(NET_CASES[2][1]), app)
    check("network: the front page says which settings do nothing, and that the rest applies",
          "the rest applies" in (group_note(win, win.every_group) or ""))
    inbound = group_note(win, group_of(win, "allow_in_ports")) or ""
    check("network: LAN access and always-allowed networks apply (no note)",
          group_note(win, group_of(win, "allow_lan")) == "")
    check("network: inbound ports and replies are not used, management networks apply",
          "Inbound Ports to Keep Open, Also Restrict Inbound Replies: not used: in “Only the "
          "network” nothing inbound is filtered" == inbound, inbound)
    check("network: hardening, its confirmation and endpoint lookup say what they do",
          "Paranoid acts as Strict" in (group_note(win, group_of(win, "hardening")) or "")
          and "no Paranoid layer" in (group_note(win, group_of(win, "hardening_confirm_sec")) or "")
          and "nothing is blocked" in (group_note(win, group_of(win, "doh_servers")) or "")
          and group_note(win, group_of(win, "instant_apply")) is None)
    win.destroy()

    win = window(FakeDaemon(NET_CASES[7][1]), app)
    check("locked: the network's refusals, and that one's own values are kept but not used",
          group_note(win, win.own_group) == "Set by your network."
          and "kept, but not used here" in (group_note(win, group_of(win, "allow_lan")) or "")
          and "never turns this computer off" in (group_note(win, group_of(win, "deadman_sec")) or "")
          and "does not allow Standard" in (group_note(win, group_of(win, "hardening")) or ""))
    # the daemon refused them, and the app offered them until Apply failed
    check("locked: the DoH servers and path are fixed too, and it says the default is used",
          not win._settings["doh_servers"].row.get_sensitive() and not win._settings["doh_path"].row.get_sensitive()
          and "the default is used" in (group_note(win, group_of(win, "doh_servers")) or ""),
          group_note(win, group_of(win, "doh_servers")))
    win.destroy()

    win = window(FakeDaemon({"state": "dns-only", "mode": "node"}, config={"mode": "node"}), app)
    check("node access: the kill switch's settings and the lookup policy say why they do nothing",
          "node access" in (group_note(win, win.every_group) or "")
          and "trusted node" in (group_note(win, group_of(win, "dns_mode")) or ""))
    note = group_note(win, group_of(win, "mgmt_subnets")) or ""
    check("...but management networks apply: their group names the others, not them",
          "Inbound Ports" in note and "Management Networks" not in note
          and "management networks apply" in (group_note(win, win.every_group) or ""), note)
    win.destroy()

    for name, st in (("your own VPN", {"state": "protected", "exit_iface": "wg0"}),
                     ("off", {"armed": False, "state": "off"}),
                     ("a network, your own VPN", dict(NET_CASES[5][1]))):
        win = window(FakeDaemon(st), app)
        check(f"{name}: no notes", group_note(win, win.own_group) == ""
              and group_note(win, win.every_group) == "")
        win.destroy()


def split_rows(win, name):
    """The rows inside your own connection: (expander, switch, networks, domains)."""
    exp = [r for i, r, _c in rows(win, "vpn") if i["name"] == name][0]
    switch, nets, doms = win._split_widgets[name]
    return exp, switch, nets, doms


def splits(app):
    """"Only its networks" under your own connection: WriteSplit at once."""
    d = FakeDaemon({"state": "protected", "exit_iface": "wg0"},
                   splits=[{"vpn": "wg-home", "split": "0", "subnets": "", "domains": ""}])
    win = window(d, app)
    exp, switch, nets, doms = split_rows(win, "wg-home")
    check("your own connection opens to “Only its networks” — open while it is ticked",
          isinstance(exp, Adw.ExpanderRow) and exp.get_expanded()
          and switch.get_title() == "Only its networks" and not switch.get_active()
          and not split_rows(win, "work-ovpn")[0].get_expanded())
    switch.set_active(True)
    check("“Only its networks” on: WriteSplit at once, not staged",
          d.calls == [("write_split", ({"vpn": "wg-home", "split": "1"},))], str(d.calls))
    d.calls.clear()
    nets.set_text("10.20.0.0/16")
    nets.emit("apply")
    doms.set_text("corp.example")
    doms.emit("apply")
    check("its networks and domains, named by hand: WriteSplit with only that key",
          d.calls == [("write_split", ({"vpn": "wg-home", "subnets": "10.20.0.0/16"},)),
                      ("write_split", ({"vpn": "wg-home", "domains": "corp.example"},))],
          str(d.calls))
    win.destroy()

    st = {"state": "dns-only", "mode": "split", "exit_iface": "wg0", "hardening": "paranoid",
          "split": True, "split_subnets": "10.20.0.0/16", "split_domains": "corp.example",
          "detail": "only wg-home's networks through it (10.20.0.0/16), the Internet direct"}
    win = window(FakeDaemon(st, config={"hardening": "paranoid"}, splits=[
        {"vpn": "wg-home", "split": "1", "subnets": "", "domains": ""}]), app)
    exp, switch, nets, doms = split_rows(win, "wg-home")
    now = [r for r in widgets(exp, Adw.ActionRow) if r.get_title() == "In Effect Now"]
    check("in effect: the card says “Only its networks” in grey, the connection says so",
          win.hero_title.get_label() == "Only its networks" and tone(win) == ["off"]
          and "only its networks" in exp.get_subtitle() and switch.get_active()
          and "PROTECTING" not in pills(win, "vpn"), f"{win.hero_title.get_label()} {tone(win)}")
    check("in effect: what is routed and asked through it now",
          len(now) == 1 and "10.20.0.0/16" in now[0].get_subtitle()
          and "corp.example" in now[0].get_subtitle())
    check("in effect: the settings it does not use say so",
          "“Only its networks”" in (group_note(win, win.every_group) or "")
          and "DNS and trusted nodes are not used" in (group_note(win, win.own_group) or "")
          and "only its domains go to its resolver" in (group_note(win, group_of(win, "dns_mode")) or "")
          and group_note(win, group_of(win, "allow_lan")) == ""
          and "nothing inbound is filtered" in (group_note(win, group_of(win, "allow_in_ports")) or ""))
    check("in effect: no Paranoid to confirm (only the full kill switch has that layer)",
          not win.banner.get_revealed(), win.banner.get_title())
    win.destroy()

    win = window(FakeDaemon(NET_CASES[0][1], splits=[
        {"vpn": "wg-home", "split": "1", "subnets": "", "domains": ""}]), app)
    _exp, switch, _n, _d = split_rows(win, "wg-home")
    check("the network ticked: “Only its networks” is kept, and says it is not used now",
          switch.get_active() and "kept, not used now" in html.unescape(switch.get_subtitle()),
          switch.get_subtitle())
    win.destroy()

    win = window(FakeDaemon({"state": "dns-only", "mode": "node"}, config={"mode": "node"},
                            splits=[{"vpn": "wg-home", "split": "1", "subnets": "", "domains": ""}]),
                 app)
    _exp, switch, _n, _d = split_rows(win, "wg-home")
    check("node access comes first, and the switch says so",
          "node access comes first" in switch.get_subtitle(), switch.get_subtitle())
    win.destroy()


def pages_and_kit(app):
    win = window(FakeDaemon({"state": "protected", "exit_iface": "wg0"}), app)
    covered = set(win._settings) | {"vpn", "hardening_confirmed"}
    check("every setting in the daemon's SETTABLE has its place in the app",
          covered == set(SETTABLE), str(set(SETTABLE) ^ covered))
    for tag, title in (("dns", "DNS"), ("mode", "Mode and Trusted Node"), ("nodes", "kiwi-nodes"),
                       ("reach", "Reachable While Armed"), ("hardening", "Hardening"),
                       ("advanced", "Advanced"), ("network", "Your Network")):
        win.nav.push_by_tag(tag)
        page = win.nav.get_visible_page()
        check(f"page opens: {title}", page.get_tag() == tag and page.get_title() == title
              and win.back.get_visible() and win.header.kit_title.get_title() == title,
              f"{page.get_tag()} {page.get_title()}")
        win.nav.pop()
    check("back on the front page: no back button, the app's name",
          not win.back.get_visible() and win.header.kit_title.get_title() == INFO.name)
    check("the nodes page lists the node", any(r.get_title() == "m1" for r in win._node_rows))
    check("the deadman shows with developer mode on", win.deadman_group.get_visible())
    check("hardening: the level in use is marked", labels(win.levels_group, "ks-pill") == ["IN USE"])

    tips = {b.get_tooltip_text() for b in widgets(win.header, Gtk.Button)}
    tips |= {m.get_tooltip_text() for m in widgets(win.header, Gtk.MenuButton)}
    check("the kit's header: Main Menu, Preferences, Refresh",
          {"Main Menu", "Preferences", "Refresh"} <= tips, str(tips))
    acts = set(win.list_actions())
    check("the kit's actions: About, Help, Preferences, Refresh",
          {"about", "help", "preferences", "refresh"} <= acts, str(acts))
    prefs = Preferences(INFO, win.store, win)
    groups = [g.get_title() for g in widgets(prefs.general, Adw.PreferencesGroup)]
    check("Preferences: Appearance and Window", groups[-2:] == ["Appearance", "Window"], str(groups))
    win.activate_action("win.about", None)
    check("About opens", isinstance(win.get_visible_dialog(), Adw.AboutDialog))
    if win.get_visible_dialog():
        win.get_visible_dialog().force_close()
    check("the window's default size is the form's 620 × 840",
          tuple(win.get_default_size()) == (620, 840), str(win.get_default_size()))
    win.emit("close-request")  # what closing the window does first
    path = INFO.config_dir() / "window.json"
    check("the window remembers its size", path.is_file()
          and json.loads(path.read_text()).get("width") == 620, str(path))

    r = subprocess.run(["bash", os.path.join(REPO, "tools", "kit-check.sh")], capture_output=True,
                       text=True)
    check("the kit is kiwi-template's, unmodified (tools/kit-check.sh)", r.returncode == 0,
          r.stdout + r.stderr)

    # The icon: one id, four places. A mismatch anywhere shows a generic icon
    # in the dock, or none in kiwi's app explorer, and nothing reports it.
    svg = "data/kiwi-killswitch.svg"
    with open(os.path.join(REPO, "kiwi.manifest")) as fh:
        manifest = dict(ln.strip().split("=", 1) for ln in fh if "=" in ln and not ln.startswith("#"))
    with open(os.path.join(REPO, "data", "kiwi-killswitch.desktop")) as fh:
        desktop = dict(ln.strip().split("=", 1) for ln in fh if "=" in ln)
    check("the manifest's ICON is the vendored icon", manifest.get("ICON") == svg, manifest.get("ICON"))
    check("the desktop entry uses the app id as its icon", desktop.get("Icon") == APP_ID,
          desktop.get("Icon"))
    check("the desktop entry starts kiwi-killswitch-settings",
          desktop.get("Exec") == "kiwi-killswitch-settings", desktop.get("Exec"))
    check("Preferences' stock icon is the vendored icon",
          INFO.stock_icon == Path(REPO).resolve() / svg, str(INFO.stock_icon))
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    try:
        pb = GdkPixbuf.Pixbuf.new_from_file_at_size(os.path.join(REPO, svg), 64, 64)
        check("the icon renders", pb.get_width() == 64)
    except GLib.Error as e:
        check("the icon renders", False, e.message)
    check("windows carry the app's icon", Gtk.Window.get_default_icon_name() == APP_ID,
          str(Gtk.Window.get_default_icon_name()))


# ── the round trip, against the real daemon ──────────────────────────────────
ROUND = [  # (setting, a new value), in an order that works: auto_node after
    # trusted_node, instant_apply last (from then on a change is in effect at once)
    ("mode", "node"), ("trusted_node", "n1"), ("auto_node", "1"), ("auto_connect", "1"), ("dns_mode", "custom"),
    ("dns_custom", "9.9.9.9"), ("dns_dot", "1"), ("dns_search", "~kiwi"),
    ("bypass_subnets", "192.168.1.0/24"), ("allow_lan", "1"), ("allow_in_ports", "22 2222"),
    ("mgmt_subnets", "192.168.0.0/16"), ("strict_input", "1"), ("hardening", "standard"),
    ("hardening_confirm_sec", "120"), ("developer_mode", "1"), ("deadman_sec", "300"),
    ("doh_servers", "9.9.9.9"), ("doh_path", "/resolve"), ("instant_apply", "1"),
]


def shown(s):
    if s.kind == "switch":
        return "1" if s.row.get_active() else "0"
    if s.kind == "combo":
        return s.values[s.row.get_selected()]
    return s.row.get_text()


def change(s, value):
    if s.kind == "switch":
        s.row.set_active(value == "1")
    elif s.kind == "combo":
        s.row.set_selected(s.values.index(value))
    else:
        s.row.set_text(value)
        s.row.emit("apply")


def round_trip(app):
    if not os.environ.get("LAB_DIR") or os.getuid() != 0:
        print("  skip  round trip against the real daemon (needs run.sh's namespace)")
        return
    env = dict(os.environ, LAB_VPNS="wg-home:wireguard,work-ovpn:vpn,kiwi-home:wireguard")
    child = subprocess.Popen([sys.executable, "-B", os.path.join(HERE, "lab.py"), "_serve", "fast"],
                             env=env)
    try:
        d = Daemon(Gio.bus_get_sync(Gio.BusType.SESSION, None))
        for _ in range(60):
            if d.available():
                break
            time.sleep(0.2)
        check("the real daemon answers on the private bus", d.available())
        missing = set(SETTABLE) - {k for k, _v in ROUND} - {"vpn", "hardening_confirmed"}
        check("the round trip covers every setting in SETTABLE", not missing, str(missing))
        win = window(d, app)
        win.save_node({"name": "n1", "ip": "10.0.0.1", "mac": "aa:bb:cc:00:11:22", "dns": "10.0.0.1"})
        check("a node saved in the app reaches the daemon and the page",
              [n["name"] for n in d.list_nodes()] == ["n1"]
              and any(r.get_title() == "n1" for r in win._node_rows))
        for key, value in ROUND:
            s = win._settings[key]
            before = d.config()[key]
            change(s, value)
            pend = d.pending()
            check(f"{key}: changed in the app, staged in the daemon",
                  pend.get(key) == value and d.config()[key] == before and win.bar.get_revealed()
                  and "accent" in s.row.get_css_classes(), f"{pend} {before}")
            win.apply_btn.emit("clicked")
            cfg = d.config()
            check(f"{key}: Apply puts it in effect, and the app shows it",
                  cfg[key] == value and not d.pending() and shown(s) == value
                  and "accent" not in s.row.get_css_classes() and not win.bar.get_revealed(),
                  f"{cfg[key]!r} shown {shown(s)!r}")
        change(win._settings["doh_path"], "/dns-query")
        check("with “Apply Changes Immediately” on, a change is in effect at once",
              d.config()["doh_path"] == "/dns-query" and not d.pending())
        change(win._settings["instant_apply"], "0")
        change(win._settings["mode"], "full")
        win.apply_btn.emit("clicked")

        tick(win, "vpn", "work-ovpn")
        check("vpn: ticking a connection protects it, in the daemon and in the list",
              d.config()["vpn"] == "work-ovpn" and d.status().get("armed")
              and ticked(win) == ["work-ovpn"], str(ticked(win)))
        tick(win, "none")
        check("vpn: “No VPN (a trusted node only)” — no connection, armed",
              d.config()["vpn"] == "" and d.status().get("armed") and ticked(win) == ["none"],
              str(ticked(win)))
        tick(win, "vpn", "wg-home")
        _exp, switch, nets, doms = split_rows(win, "wg-home")
        switch.set_active(True)
        listed = {e["vpn"]: e for e in d.list_split()}
        check("split: “Only its networks” on reaches the daemon at once, and is in effect",
              listed.get("wg-home", {}).get("split") == "1" and d.status().get("mode") == "split"
              and win.hero_title.get_label() == "Only its networks"
              and split_rows(win, "wg-home")[1].get_active(), str(listed))
        nets = split_rows(win, "wg-home")[2]
        nets.set_text("10.20.0.0/16")
        nets.emit("apply")
        doms = split_rows(win, "wg-home")[3]
        doms.set_text("corp.example")
        doms.emit("apply")
        listed = {e["vpn"]: e for e in d.list_split()}
        exp = split_rows(win, "wg-home")[0]
        now = [r for r in widgets(exp, Adw.ActionRow) if r.get_title() == "In Effect Now"]
        check("split: its networks and domains by hand — stored, in effect, shown",
              listed["wg-home"].get("subnets") == "10.20.0.0/16"
              and listed["wg-home"].get("domains") == "corp.example"
              and d.status().get("split_subnets") == "10.20.0.0/16"
              and split_rows(win, "wg-home")[2].get_text() == "10.20.0.0/16"
              and len(now) == 1 and "10.20.0.0/16" in now[0].get_subtitle(), str(listed))
        nets = split_rows(win, "wg-home")[2]
        nets.set_text("0.0.0.0/0")
        nets.emit("apply")
        check("split: a refused value changes nothing, the row shows what is stored again",
              {e["vpn"]: e for e in d.list_split()}["wg-home"].get("subnets") == "10.20.0.0/16"
              and split_rows(win, "wg-home")[2].get_text() == "10.20.0.0/16")
        split_rows(win, "wg-home")[1].set_active(False)
        listed = {e["vpn"]: e for e in d.list_split()}
        check("split: off — the full kill switch again, the networks kept",
              listed["wg-home"].get("split") == "0" and d.status().get("mode") != "split"
              and listed["wg-home"].get("subnets") == "10.20.0.0/16", str(listed))
        change(win._settings["hardening"], "paranoid")
        win.apply_btn.emit("clicked")
        check("Paranoid while armed: provisional, the banner asks to confirm",
              d.config()["hardening_confirmed"] == "0" and win.banner.get_revealed()
              and win.banner.get_button_label() == "Confirm", win.banner.get_title())
        win.banner.emit("button-clicked")
        check("hardening_confirmed: Confirm in the banner reaches the daemon, the banner goes",
              d.config()["hardening_confirmed"] == "1" and not win.banner.get_revealed())
        tick(win, "off")
        check("Off: disarmed, in the daemon and in the list",
              not d.status().get("armed") and ticked(win) == ["off"], str(ticked(win)))
        win._delete_node("n1")
        check("a node removed in the app is gone from the daemon and the page",
              d.list_nodes() == [] and not any(r.get_title() == "n1" for r in win._node_rows))
        change(win._settings["allow_in_ports"], "22 99999")
        check("a refused value: nothing staged, the row shows what is in effect again",
              not d.pending() and shown(win._settings["allow_in_ports"]) == "22 2222")

        # a Kiwi network's file arrives, as kiwi-server's agent writes it
        policy = {"version": 1, "network": "home", "vpn": "kiwi-home",
                  "modes": ["full", "network", "off"], "default": "full", "locked": False,
                  "gateways": [{"name": "home gateway", "ip": "10.9.0.2",
                                "macs": ["02:00:00:00:00:01"]}],
                  "dns": ["10.99.0.1"], "mesh": ["10.99.0.0/16"], "domains": ["home"]}
        path = os.path.join(os.environ["LAB_DIR"], "network.json")
        with open(path + ".tmp", "w") as fh:
            json.dump(policy, fh)
        os.replace(path + ".tmp", path)
        for _ in range(50):
            if d.status().get("network") == "home":
                break
            time.sleep(0.2)
        win.refresh()
        check("network: one entry, first; its own connection not among yours",
              rows(win)[0][0]["kind"] == "net" and "kiwi-home" not in
              [i["name"] for i, _r, _c in rows(win, "vpn")], str([i["name"] for i, _r, _c in rows(win)]))
        tick(win, "net")
        check("network: ticking it asks the real daemon for its default, everything through the VPN",
              d.status().get("network_mode") == "full" and ticked(win) == ["net"]
              and win.only_net is not None and not win.only_net.get_active(), str(ticked(win)))
        win.only_net.set_active(True)
        check("network: “Only the network” on — mode network in the daemon, shown",
              d.status().get("network_mode") == "network" and win.only_net.get_active()
              and win.hero_title.get_label() == "Only the network")
        check("network: your own VPN's settings say they are stored",
              "Stored: home decides these" in (group_note(win, win.own_group) or ""))
        tick(win, "vpn", "wg-home")
        check("network: ticking your own connection — mode own, that connection",
              d.status().get("network_mode") == "own" and d.config()["vpn"] == "wg-home"
              and ticked(win) == ["wg-home"], str(ticked(win)))
        tick(win, "off")
        check("network: Off — mode off, disarmed",
              d.status().get("network_mode") == "off" and not d.status().get("armed")
              and ticked(win) == ["off"], str(ticked(win)))
        win.nav.push_by_tag("network")
        facts = {r.get_title(): r.get_subtitle() for r in win._fact_rows}
        check("network: its settings, read-only, from the daemon",
              facts.get("Connection") == "kiwi-home" and facts.get("Resolvers") == "10.99.0.1"
              and facts.get("Mesh Subnets") == "10.99.0.0/16" and "10.9.0.2" in facts.get("Gateways", ""),
              str(facts))
        win.nav.pop()
        os.remove(path)
        for _ in range(50):
            if not d.status().get("network"):
                break
            time.sleep(0.2)
        win.refresh()
        check("network: the file goes — so does its entry", not rows(win, "net"))

        # the daemon goes away (an update restarts it) and comes back changed
        tick(win, "vpn", "wg-home")
        spin(lambda: d.status().get("armed"))
        child.kill()
        child.wait()
        spin(lambda: win.hero_title.get_label() == "Daemon unavailable")
        check("daemon gone: the window says so by itself, without a click",
              win.hero_title.get_label() == "Daemon unavailable", win.hero_title.get_label())
        check("...the header no longer claims what it said before",
              "unknown" in win.header.kit_title.get_subtitle()
              and "Protected" not in win.header.kit_title.get_subtitle(),
              win.header.kit_title.get_subtitle())
        check("...and nothing can be switched or applied meanwhile",
              not win.arm_switch.get_sensitive() and not win.list_group.get_sensitive()
              and not win.bar.get_sensitive())
        calls, raised, real_status = [], [], win.d.status
        win.d.status = lambda: (calls.append(1), real_status())[1]

        def raising(work, on_done=None, on_error=None):
            def watched():
                try:
                    return work()
                except Exception as e:  # noqa: BLE001
                    raised.append(e)
                    raise
            return _now(watched, on_done, on_error)

        worker.run = raising
        try:
            spin(lambda: False, 8)
        finally:
            worker.run = _now
            win.d.status = real_status
        check("...asked again less and less often while it is gone, not every second",
              1 <= len(calls) <= 4, f"{len(calls)} calls in 8 s")
        check("...and nothing raised for it: the kit's worker prints each one as a "
              "traceback, into the journal", not raised, repr(raised[:1]))
        said = []
        keep_toast, win.toast = win.toast, said.append
        change(win._settings["dns_search"], "~offline")
        check("...a setting changed anyway is refused in the window, nothing sent",
              said and "not running" in said[-1], str(said))
        win.toast = keep_toast
        child = subprocess.Popen([sys.executable, "-B", os.path.join(HERE, "lab.py"), "_serve", "fast"],
                                 env=env)
        spin(lambda: win.hero_title.get_label() not in ("Daemon unavailable", "Checking…"), 20)
        check("it comes back: the window picks it up by itself, enabled again",
              win.hero_title.get_label() != "Daemon unavailable" and win.list_group.get_sensitive()
              and win.arm_switch.get_sensitive(), win.hero_title.get_label())
        check("...showing the state the new daemon reports (armed, wg-home)",
              bool(d.status().get("armed")) == win.arm_switch.get_active()
              and ticked(win) == ["wg-home"], str(ticked(win)))
        tick(win, "off")
        child.kill()
        child.wait()
        spin(lambda: win._retry != 0)
        win.present()                     # a real window, as the app shows it
        spin(lambda: win.get_realized(), 5)
        win.close()                       # as the window's close button does
        spin(lambda: False, 2)            # the retry would have run here
        check("closed while it retries: nothing runs after, nothing fails",
              win._retry == 0 and win._name_watch == 0 and win._gone,
              f"retry={win._retry} watch={win._name_watch} gone={win._gone}")
    finally:
        child.kill()


def spin(cond, secs=10):
    """Turn the main loop until cond() holds: name watches and timers need it."""
    ctx = GLib.MainContext.default()
    end = time.time() + secs
    while time.time() < end:
        while ctx.pending():
            ctx.iteration(False)
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def run(app):
    print("== gui")
    for part in (states, picks, refusals, staged_and_nodes, notes, splits, pages_and_kit,
                 round_trip):
        try:
            part(app)
        except Exception as e:  # noqa: BLE001 - one broken part must not hide the others
            import traceback

            traceback.print_exc()
            check(f"{part.__name__} ran to the end", False, repr(e))
    with open(os.environ.get("GUI_RESULT", "/dev/null"), "w") as fh:
        fh.write(str(fails))
    app.quit()
    return False


class TestApp(App):
    """The real app — its real startup (window icon) — with only activation
    replaced, since that would talk to the real system bus."""

    def do_activate(self):
        self.hold()
        GLib.idle_add(run, self)


app = TestApp()
app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
app.run(None)
sys.exit(1 if fails else 0)
