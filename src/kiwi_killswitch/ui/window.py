"""The main window: what the kill switch does now, which connection it protects,
and every setting, grouped by where it applies.

What is the kit's and what is the app's:
  kit   header bar, menu (Help, About), Preferences (Appearance, Window),
        window size, settings file, worker
  app   the status card, the connection list, the settings pages (pages.py),
        the apply bar, the banner

Settings are STAGED. Editing a setting does not change the firewall: it queues
a change, and the bar at the bottom applies the whole batch in one atomic
transaction. That is what makes "reconfigure from LAN+node to tethering+VPN
while already on tethering, then apply" leak-free: there is never a
half-applied state, and never a disarm in between. Picking a connection in the
list is not a setting but an action, like the switch on the card: it happens
at once (the daemon's Arm, SetMode, Disarm), as in Quick Settings.

The daemon never starts or stops a VPN of yours. You bring your connections up
in GNOME Settings; the kill switch builds the firewall around whatever is
actually alive. The list says so.
"""

from __future__ import annotations

from gi.repository import Adw, GLib, Gtk

from .. import INFO
from ..core import view
from ..core.daemon import AdminsOnly, reason
from ..kit import geometry, header, worker
from ..kit.prefs import Preferences
from ..kit.settings import Store
from .pages import Pages

# libadwaita's named colours, so the palette follows the user's theme and
# accent. Custom colours only for status (ui-rules 1 and 9).
CSS = b"""
.ks-hero { border-radius: 16px; padding: 18px 20px; border: 1px solid alpha(currentColor, 0.08); }
.ks-hero.ok   { background: alpha(@success_color, 0.13); }
.ks-hero.bad  { background: alpha(@error_color, 0.16); }
.ks-hero.warn { background: alpha(@warning_color, 0.14); }
.ks-hero.off  { background: alpha(@window_fg_color, 0.05); }
.ks-hero-icon { -gtk-icon-size: 40px; }
.ks-hero-icon.ok   { color: @success_color; }
.ks-hero-icon.bad  { color: @error_color; }
.ks-hero-icon.warn { color: @warning_color; }
.ks-hero-title { font-size: 1.45em; font-weight: 800; }
.ks-hero-sub   { opacity: 0.75; }
.ks-pill { border-radius: 999px; padding: 1px 9px; font-size: 0.76em; font-weight: 700; }
.ks-pill.now { background: @success_bg_color; color: @success_fg_color; }
.ks-pill.on  { background: alpha(@success_color, 0.20); color: @success_color; }
.ks-pill.off { background: alpha(@window_fg_color, 0.10); opacity: 0.75; }
.ks-note { opacity: 0.8; }
"""


_css_on: set = set()


def _add_css(display) -> None:
    """The app's stylesheet, once per display however many windows there are."""
    if display in _css_on:
        return
    _css_on.add(display)
    provider = Gtk.CssProvider()
    provider.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_display(
        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )


class Setting:
    """One row of the settings pages that stands for one daemon setting."""

    def __init__(self, key, row, kind, subtitle="", values=None):
        self.key, self.row, self.kind = key, row, kind
        self.subtitle = subtitle  # the row's own words; notes go after them
        self.values = values or []  # a combo's values, in its order
        self.shown = None  # the text an entry last got from the daemon
        self.lock = None  # the icon a locked entry row shows


class Window(Pages, Adw.ApplicationWindow):
    def __init__(self, daemon, **kwargs) -> None:
        super().__init__(title=INFO.name, **kwargs)
        self.d = daemon
        self.store = Store(INFO, {})
        geometry.restore(self, INFO)
        self._loading = False
        self._busy = False  # a refresh is under way
        self._again = False  # ...and another one was asked for meanwhile
        self._retry = 0
        self._retry_ms = 1000  # the next retry while the daemon is not answering
        self._st: dict = {}
        self._cfg: dict = {}
        self._pend: dict = {}
        self._vpns: list = []
        self._nodes: list = []
        self._splits: dict = {}  # "Only its networks", per own connection
        self._expanded: dict = {}  # which own connections are open in the list
        self._settings: dict[str, Setting] = {}
        self._notes: list = []  # (note row, keys) — what a group's settings do now
        self._list_rows: list = []
        self._list_key = None
        self._entry_rows: list = []  # (entry, row, check) of the connection list
        self._radio_leader = None  # the hidden first member of the list's radio group
        self._dialog = None  # a question the window is asking (tests answer it)
        self._nav_rows: dict = {}
        self.only_net = None  # the switch under a Kiwi network's entry
        self._split_widgets: dict = {}

        _add_css(self.get_display())

        self.header = header.build(
            self, INFO, on_refresh=self.refresh, on_preferences=self.open_preferences
        )
        # The settings pages sit under the one header bar, so the way back is
        # a button of our own; Alt+Left and a swipe work as well.
        self.back = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Back", visible=False)
        self.back.connect("clicked", lambda *_a: self.nav.pop())
        self.header.pack_start(self.back)

        # A problem with the protection itself: one line, at most one button.
        self.banner = Adw.Banner(revealed=False)
        self.banner.connect("button-clicked", lambda *_a: self._confirm_hardening())

        # The apply bar lives outside the pages on purpose: staged changes
        # belong to the whole configuration, not to the page you happen to be
        # looking at, and burying Apply on one page is how people end up
        # thinking a change took effect when it did not.
        self.apply_label = Gtk.Label(xalign=0, wrap=True)
        self.apply_label.add_css_class("dim-label")
        discard = Gtk.Button(label="Discard", tooltip_text="Forget the staged changes")
        discard.connect("clicked", lambda *_a: self._revert())
        apply_btn = Gtk.Button(label="Apply", tooltip_text="Put the staged changes in effect")
        apply_btn.add_css_class("suggested-action")
        apply_btn.connect("clicked", lambda *_a: self._apply())
        self.apply_btn = apply_btn
        self.bar = Gtk.ActionBar(revealed=False)
        self.bar.pack_start(self.apply_label)
        self.bar.pack_end(apply_btn)
        self.bar.pack_end(discard)

        self.nav = Adw.NavigationView()
        self.nav.connect("notify::visible-page", lambda *_a: self._on_page())
        self.toasts = Adw.ToastOverlay(child=self.nav)
        tv = Adw.ToolbarView(content=self.toasts)
        tv.add_top_bar(self.header)
        tv.add_top_bar(self.banner)
        tv.add_bottom_bar(self.bar)
        self.set_content(tv)

        self._root = self._root_page()
        self.nav.add(self._root)
        for page in self.build_pages():
            self.nav.add(page)

        self._gone = False  # the window is closed: late answers are dropped
        self._limited = False  # no admin rights: only what the network lets everyone see
        self._offline = False  # the daemon is not answering
        self._set_hero("off", "content-loading-symbolic", "Checking…", "")
        self.arm_switch.set_sensitive(False)
        self.list_group.set_sensitive(False)
        self._watch = self.d.watch(self.refresh)
        # the daemon says nothing when it stops or comes back; its name does
        watch_name = getattr(self.d, "watch_name", None)
        self._name_watch = watch_name(self.refresh, self._vanished) if watch_name else 0
        # not "destroy": GTK 4 emits it at dispose, which never comes while
        # Python still holds the window — the signal subscriptions outlived it.
        # A window is unrealized when it is destroyed, by a close or in code.
        self.connect("unrealize", lambda *_a: self._unwatch())
        self.connect("close-request", lambda *_a: self._unwatch() or False)
        # The daemon signals what it enforces, not your connection list: one
        # added in GNOME Settings while the switch is off says nothing. Look
        # again whenever the window comes to the front.
        self.connect("notify::is-active", lambda w, _p: w.is_active() and self.refresh())
        if not self._name_watch:
            self.refresh()  # the watch reports the name once, which is the first look

    def _unwatch(self) -> None:
        self._gone = True
        if self._retry:
            GLib.source_remove(self._retry)
            self._retry = 0
        if self._watch and hasattr(self.d, "bus"):
            self.d.bus.signal_unsubscribe(self._watch)
        self._watch = None
        if self._name_watch:
            self.d.unwatch_name(self._name_watch)
            self._name_watch = 0

    def open_preferences(self) -> None:
        Preferences(INFO, self.store, self).present(self)

    def toast(self, text: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=4))

    # ── the root page ─────────────────────────────────────────────────────
    def _hero(self) -> Adw.PreferencesGroup:
        self.hero_icon = Gtk.Image(icon_name="changes-allow-symbolic")
        self.hero_icon.add_css_class("ks-hero-icon")
        self.hero_title = Gtk.Label(xalign=0, label="Off", wrap=True)
        self.hero_title.add_css_class("ks-hero-title")
        self.hero_sub = Gtk.Label(xalign=0, label="", wrap=True, width_chars=24, max_width_chars=48)
        self.hero_sub.add_css_class("ks-hero-sub")
        text = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True, valign=Gtk.Align.CENTER
        )
        text.append(self.hero_title)
        text.append(self.hero_sub)
        self.arm_switch = Gtk.Switch(valign=Gtk.Align.CENTER, tooltip_text="Kill switch on or off")
        self.arm_switch.connect("notify::active", self._on_arm)
        self.hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        self.hero.add_css_class("ks-hero")
        self.hero.append(self.hero_icon)
        self.hero.append(text)
        self.hero.append(self.arm_switch)
        group = Adw.PreferencesGroup()
        group.add(self.hero)
        return group

    def _root_page(self) -> Adw.NavigationPage:
        page = Adw.PreferencesPage()
        page.add(self._hero())
        # The connection list is the point of the application, so it is here on
        # the front page: a Kiwi network's entry, your own connections, Off.
        self.list_group = Adw.PreferencesGroup(title="Protected Connection")
        page.add(self.list_group)

        self.own_group = Adw.PreferencesGroup(
            title="Settings for Your Own VPNs",
            description="Used when one of your own connections is ticked.",
        )
        self._note(self.own_group, view.OWN_KEYS, root="own")
        self.every_group = Adw.PreferencesGroup(
            title="Settings for Every Connection",
            description="Used with every entry above but Off.",
        )
        self._note(self.every_group, view.KILL_KEYS, root="every")
        for group, tag, icon, title, subtitle in (
            (
                self.own_group,
                "dns",
                "network-server-symbolic",
                "DNS",
                "where name lookups are allowed to go",
            ),
            (
                self.own_group,
                "mode",
                "network-workgroup-symbolic",
                "Mode and Trusted Node",
                "skip the VPN on a gateway that already tunnels",
            ),
            (
                self.own_group,
                "nodes",
                "network-wired-symbolic",
                "kiwi-nodes",
                "gateways that already tunnel for you",
            ),
            (
                self.every_group,
                "reach",
                "network-wireless-symbolic",
                "Reachable While Armed",
                "LAN, bypass subnets, admin access",
            ),
            (
                self.every_group,
                "hardening",
                "security-high-symbolic",
                "Hardening",
                "how deep the enforcement goes",
            ),
            (
                self.every_group,
                "advanced",
                "emblem-system-symbolic",
                "Advanced",
                "endpoint lookup and staging",
            ),
        ):
            row = Adw.ActionRow(title=title, subtitle=subtitle, activatable=True)
            row.add_prefix(Gtk.Image(icon_name=icon))
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.connect("activated", lambda _r, t=tag: self.nav.push_by_tag(t))
            group.add(row)
            self._nav_rows[tag] = row
        page.add(self.own_group)
        page.add(self.every_group)
        return Adw.NavigationPage(child=page, title=INFO.name, tag="root")

    def _on_page(self) -> None:
        page = self.nav.get_visible_page()
        root = page is None or page.get_tag() == "root"
        self.back.set_visible(not root)
        self.header.kit_title.set_title(INFO.name if root else page.get_title())

    # ── setting rows (the pages build them; refresh keeps them current) ──────
    def _note(self, group, keys, root=None) -> Adw.ActionRow:
        """A line at the top of a group that says what its settings do not do
        with the entry ticked now (docs/network.md, "Which setting applies
        where"). Hidden while they all apply."""
        row = Adw.ActionRow(visible=False)
        row.add_prefix(Gtk.Image(icon_name="dialog-information-symbolic"))
        row.add_css_class("ks-note")
        group.add(row)
        self._notes.append((row, tuple(keys), root))
        return row

    def _register(self, setting: Setting) -> Setting:
        self._settings[setting.key] = setting
        return setting

    def _switch(self, group, key, title, subtitle="") -> Adw.SwitchRow:
        row = Adw.SwitchRow(title=title, subtitle=subtitle)
        row.connect("notify::active", lambda w, _p: self._stage(key, w.get_active()))
        group.add(row)
        self._register(Setting(key, row, "switch", subtitle))
        return row

    def _combo(self, group, key, title, options, subtitle="") -> Adw.ComboRow:
        """options: [(value, label, explanation)]"""
        row = Adw.ComboRow(title=title, subtitle=subtitle)
        row.set_model(Gtk.StringList.new([o[1] for o in options]))
        s = self._register(Setting(key, row, "combo", subtitle, [o[0] for o in options]))
        row.connect("notify::selected", lambda w, _p: self._stage(key, s.values[w.get_selected()]))
        group.add(row)
        return row

    def _entry(self, group, key, title, tooltip="") -> Adw.EntryRow:
        """Entry rows carry no subtitle, so the explanation for these lives in
        the group's description, and the example in the tooltip."""
        row = Adw.EntryRow(title=title, show_apply_button=True)
        if tooltip:
            row.set_tooltip_text(tooltip)
        s = self._register(Setting(key, row, "entry", tooltip))

        def apply(w) -> None:
            s.shown = w.get_text()  # theirs now: refresh may show the daemon's answer
            self._stage(key, w.get_text().strip())

        row.connect("apply", apply)
        group.add(row)
        return row

    def _val(self, key, default=""):
        """The value the person should see: staged if staged, else in effect."""
        return str(self._pend.get(key, self._cfg.get(key, default)))

    def _sync_setting(self, s: Setting) -> None:
        value, row = self._val(s.key), s.row
        staged = s.key in self._pend
        lock = view.locked(s.key, self._st)
        if s.kind == "switch":
            row.set_active(value == "1")
        elif s.kind == "combo":
            if value in s.values:
                row.set_selected(s.values.index(value))
        elif s.kind == "entry" and (s.shown is None or row.get_text() == s.shown):
            # only while the person is not typing in it
            row.set_text(value)
            s.shown = value
        row.set_sensitive(not lock)
        if staged:
            row.add_css_class("accent")
        else:
            row.remove_css_class("accent")
        # "Set by your network" is said once, by the group's note; the row is
        # greyed (and an entry shows a lock)
        extra = [view.STAGED] if staged else []
        if s.kind == "entry":
            # an entry row has no subtitle: the marks go to its tooltip
            tip = [s.subtitle, *([lock] if lock else []), *extra]
            row.set_tooltip_text("\n".join(tip).strip() or None)
            if lock and not s.lock:
                s.lock = Gtk.Image(icon_name="changes-prevent-symbolic", tooltip_text=lock)
                row.add_suffix(s.lock)
            if s.lock:
                s.lock.set_visible(bool(lock))
        else:
            row.set_subtitle("  •  ".join([w for w in (s.subtitle, *extra) if w]))

    def _sync_notes(self) -> None:
        st, cfg = self._st, self._cfg
        for row, keys, root in self._notes:
            if root:
                note = view.root_note(root, st, cfg)
            else:
                said = [(k, view.locked(k, st) or view.unused(k, st, cfg)) for k in keys]
                if len({w for _k, w in said}) == 1:
                    note = said[0][1]  # the same for all of them: once
                else:  # name the rows it is about, each note once
                    by_note: dict = {}
                    for k, w in said:
                        if w:
                            by_note.setdefault(w, []).append(self._title(k))
                    note = "; ".join(
                        f"{', '.join(titles)}: {w[:1].lower() + w[1:]}"
                        for w, titles in by_note.items()
                    )
            row.set_title(GLib.markup_escape_text(note[:1].upper() + note[1:]))
            row.set_visible(bool(note))

    def _title(self, key) -> str:
        s = self._settings.get(key)
        return s.row.get_title() if s else key

    # ── the connection list ───────────────────────────────────────────────
    def _rebuild_list(self) -> None:
        """One row per choice, the one in force ticked: a Kiwi network's entry
        (with its switch and its settings), your own connections, Off. Rebuilt
        only when what it shows changed, so hover and focus survive the
        daemon's frequent Changed signals."""
        st = self._st
        items = view.entries(st, self._cfg, self._pend, self._vpns, self._nodes, self._splits)
        only = view.only_network(st) if view.net_of(st) else None
        key = repr((items, only))
        if key == self._list_key:
            self._reconcile_list(items, only)
            return
        self._list_key = key
        for row in self._list_rows:
            self.list_group.remove(row)
        self._list_rows, self._entry_rows = [], []
        self._split_widgets = {}  # own connection: (switch, networks, domains)
        self.only_net = None
        net = view.net_of(st)
        if view.is_held(st):
            self.list_group.set_description(view.HELD + ".")
        elif view.is_locked(st):
            self.list_group.set_description(
                view.CHOICE if only and only[0] and only[2] else view.LOCKED
            )
        elif net:
            self.list_group.set_description(view.VPN_BESIDE.format(net=net))
        else:
            self.list_group.set_description(view.VPN_ALONE)
        esc = GLib.markup_escape_text
        # One choice, so radio buttons — grouped under a leader that is never
        # shown, so that a list of one (a locked computer) still looks like a
        # choice, not like a box to tick.
        leader = self._radio_leader = Gtk.CheckButton()  # kept: a group needs it alive
        for item in items:
            sub = item["subtitle"] + (f"  •  {view.STAGED}" if item["staged"] else "")
            own = item["kind"] == "vpn"
            # your own connection opens to show "Only its networks"
            row = (Adw.ExpanderRow if own else Adw.ActionRow)(
                title=esc(item["title"]), subtitle=esc(sub)
            )
            check = None
            if item["kind"] == "empty":
                row.add_prefix(Gtk.Image(icon_name="dialog-information-symbolic"))
            else:
                check = Gtk.CheckButton(valign=Gtk.Align.CENTER, group=leader)
                check.set_active(item["ticked"])
                check.set_sensitive(item["can"])
                check.connect("toggled", self._on_pick, item)
                row.add_prefix(check)
                if item["can"] and not own:
                    row.set_activatable_widget(check)
            if item["pill"]:
                word, colour = item["pill"]
                pill = Gtk.Label(label=word, valign=Gtk.Align.CENTER)
                pill.add_css_class("ks-pill")
                pill.add_css_class(colour)
                row.add_suffix(pill)
            if item["staged"]:
                row.add_css_class("accent")
            self.list_group.add(row)
            self._list_rows.append(row)
            self._entry_rows.append((item, row, check))
            if item["kind"] == "net":
                self._network_rows(item, only)
            if own:
                self._split_rows(item, row)

    def _reconcile_list(self, items, only) -> None:
        """The list is not rebuilt (that would lose hover and focus), but its
        ticks and switches must say what the daemon says. After a refused
        choice the daemon's answer is unchanged — so the list was left alone,
        still showing the refused tick under a header naming the old one.
        Called while _loading, so putting a widget back asks for nothing."""
        ticked = False
        for (item, _row, check), now in zip(self._entry_rows, items):
            if check is not None and check.get_active() != now["ticked"]:
                check.set_active(now["ticked"])
            ticked = ticked or (check is not None and now["ticked"])
        if not ticked and self._radio_leader is not None:
            self._radio_leader.set_active(True)  # none is in force: clear the tick
        if self.only_net is not None and only and self.only_net.get_active() != only[1]:
            self.only_net.set_active(only[1])

    def _split_rows(self, item, row) -> None:
        """Inside your own connection: "Only its networks" — its networks
        through it, its domains to its resolver, everything else direct — and
        the networks and domains, the connection's own unless named here. In
        effect at once, like a tick (WriteSplit), never staged."""
        name, split = item["name"], item["split"]
        esc = GLib.markup_escape_text
        row.set_expanded(self._expanded.get(name, item["ticked"]))
        row.connect(
            "notify::expanded", lambda r, _p: self._expanded.__setitem__(name, r.get_expanded())
        )
        sub = "its networks through it, its domains to its resolver, everything else direct"
        switch = Adw.SwitchRow(
            title="Only its networks",
            subtitle=esc(sub + (f"  •  {split['note']}" if split["note"] else "")),
            active=split["on"],
        )
        switch.connect(
            "notify::active",
            lambda r, _p: self._write_split(name, split="1" if r.get_active() else "0"),
        )
        row.add_row(switch)
        if split["now"] is not None:
            nets, doms = split["now"]
            now = Adw.ActionRow(
                title="In Effect Now",
                subtitle=esc(f"networks {nets or 'none known'} · domains {doms or 'none'}"),
            )
            now.add_css_class("property")
            row.add_row(now)
        entries = {}
        for key, title, tip in (
            (
                "subnets",
                "Its Networks",
                "Space separated CIDR, e.g. 10.20.0.0/16. Empty: the networks the "
                "connection routes",
            ),
            (
                "domains",
                "Its Domains",
                "Space separated, e.g. corp.example. Empty: the connection's own search "
                "and routing domains",
            ),
        ):
            entry = Adw.EntryRow(title=title, text=split[key], show_apply_button=True)
            entry.set_tooltip_text(tip)
            entry.connect(
                "apply", lambda w, k=key: self._write_split(name, **{k: w.get_text().strip()})
            )
            row.add_row(entry)
            entries[key] = entry
        self._split_widgets[name] = (switch, entries["subnets"], entries["domains"])

    def _write_split(self, name, **change) -> None:
        if self._loading:
            return
        # rebuilt afterwards in any case: a refused value goes back to what
        # the daemon keeps
        self._list_key = None
        self._do(lambda: self.d.write_split({"vpn": name, **change}), failed="Failed: ")

    def _network_rows(self, item, only) -> None:
        """Under the network's entry: "Only the network" while it is ticked,
        and what the network decides, always."""
        net = item["name"]
        shown, on, can = only
        if item["ticked"] and shown:
            vpn = str(self._st.get("network_vpn") or "")
            sub = f"on: {net} through {vpn}, every name asked of {net}, the Internet direct"
            row = Adw.SwitchRow(
                title="Only the network",
                subtitle=GLib.markup_escape_text(sub),
                active=on,
                sensitive=can,
            )
            row.connect("notify::active", self._on_only_net)
            self.list_group.add(row)
            self._list_rows.append(row)
            self.only_net = row
        if self._limited:
            return  # its gateways, resolvers and ranges are for administrators
        facts = Adw.ActionRow(
            title=GLib.markup_escape_text(f"Settings from {net}"),
            subtitle="its connection, gateways, resolvers, mesh subnets and domains",
            activatable=True,
        )
        facts.add_prefix(Gtk.Image(icon_name="network-workgroup-symbolic"))
        facts.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        facts.connect("activated", lambda *_a: self.nav.push_by_tag("network"))
        self.list_group.add(facts)
        self._list_rows.append(facts)

    # ── refresh ───────────────────────────────────────────────────────────
    def refresh(self) -> None:
        """Ask the daemon for everything, off the main loop, and show it."""
        if self._gone:
            return
        if self._busy:
            self._again = True
            return
        self._busy = True
        worker.run(self._fetch, self._show, self._unavailable)

    def _fetch(self):
        try:
            st = self.d.status()
            if self.d.limited:
                return st, {}, {}, [], [], {}  # the rest is for administrators
            cfg, pend = self.d.config(), self.d.pending()
        except AdminsOnly as err:
            return err
        except GLib.Error as err:
            # Not running (stopped, restarting): expected, and the window
            # says so. Raised, it put a traceback in the journal for every
            # retry as long as the daemon was down.
            return err
        try:
            vpns = list(self.d.list_vpns())
        except GLib.Error:
            vpns = []
        try:
            nodes = list(self.d.list_nodes())
        except GLib.Error:
            nodes = []
        try:  # a daemon from before "Only its networks" has no ListSplit
            splits = {e.get("vpn", ""): dict(e) for e in self.d.list_split()}
        except GLib.Error:
            splits = {}
        return st, cfg, pend, vpns, nodes, splits

    def _done(self) -> None:
        self._busy = False
        if self._again:
            self._again = False
            self.refresh()

    def _vanished(self) -> None:
        """The daemon's name left the bus: say so at once, not at the next
        click. A refresh under way is answered by nobody and fails too."""
        if not self._gone and not self._busy:
            self._unavailable(None)

    def _unavailable(self, _err) -> None:
        if self._gone:
            return
        self._busy = self._again = False
        self._offline = True
        self._st = {}
        # Nothing on the window may go on saying what the daemon said last:
        # the header kept "Protected" and Apply stayed clickable. What the
        # firewall does now is whatever it last loaded — nobody can say.
        self._set_hero(
            "off",
            "dialog-question-symbolic",
            "Daemon unavailable",
            "Cannot reach kiwi-killswitchd. The rules it last loaded stay as they are. "
            "Start it: sudo systemctl enable --now kiwi-killswitchd",
        )
        self.header.kit_title.set_subtitle("Daemon unavailable · state unknown")
        self.arm_switch.set_sensitive(False)
        self.list_group.set_sensitive(False)
        self.bar.set_sensitive(False)
        self.banner.set_revealed(False)
        # name ownership on the bus is asynchronous, so a call issued in the
        # first moments can legitimately fail. Retry rather than leaving a dead
        # window that only a restart fixes — soon at first, then less and less
        # often: the name watch brings the window back the moment the daemon
        # returns, so this is the fallback, not a poll of the system bus every
        # second for as long as the daemon is down.
        if not self._retry:
            self._retry = GLib.timeout_add(self._retry_ms, self._retry_now)
            self._retry_ms = min(self._retry_ms * 2, 30000)

    def _admins_only(self) -> None:
        """No admin rights, and no network that lets everyone see the status.
        It used to say the daemon was not running, and how to start it. The
        daemon's signals reach everyone, so a network's file that changes this
        brings the window back; nothing to retry."""
        self._offline, self._st = False, {}
        self._set_hero("off", "dialog-information-symbolic", "For administrators only",
                       view.ADMINS_ONLY)
        self.header.kit_title.set_subtitle("For administrators only")
        self.bar.set_revealed(False)
        self.banner.set_revealed(False)
        self._done()

    def _retry_now(self) -> bool:
        self._retry = 0
        self.refresh()
        return GLib.SOURCE_REMOVE

    def _show(self, got) -> None:
        if self._gone:
            return
        if isinstance(got, GLib.Error):
            self._unavailable(got)
            return
        self._retry_ms = 1000
        self._limited = bool(self.d.limited)
        for group in (self.own_group, self.every_group):
            group.set_visible(not self._limited)
        self.list_group.set_visible(not isinstance(got, AdminsOnly))
        self.arm_switch.set_visible(not self._limited)
        if self._limited and self.nav.get_visible_page() is not self._root:
            self.nav.pop_to_tag("root")
        if isinstance(got, AdminsOnly):
            self._admins_only()
            return
        self._st, self._cfg, self._pend, self._vpns, self._nodes, self._splits = got
        st = self._st
        self._offline = False
        self.list_group.set_sensitive(True)
        self.bar.set_sensitive(True)
        self._loading = True
        try:
            locked = view.is_locked(st)
            # on a locked computer the network decides on and off as well;
            # after root's --panic an admin may turn its protection back on,
            # where the file has a mode to turn on (the daemon refuses "off" only)
            back = (
                locked
                and bool(st.get("network_aside"))
                and not st.get("armed")
                and any(m != "off" for m in view.net_modes(st))
            )
            self.arm_switch.set_sensitive(not locked or back)
            self.arm_switch.set_tooltip_text(
                "Turn the network's protection back on" if back
                else view.HELD if view.is_held(st)
                else view.LOCKED.rstrip(".") if locked else "Kill switch on or off"
            )
            self.arm_switch.set_active(bool(st.get("armed")))
            self._set_hero(*view.hero(st))
            self._rebuild_list()
            for s in self._settings.values():
                self._sync_setting(s)
            self._sync_notes()
            self.sync_pages()
            self._sync_banner()
            n = len(self._pend)
            self.bar.set_revealed(n > 0)
            self.apply_label.set_label(
                f"{n} change{'s' if n != 1 else ''} staged — not in effect yet" if n else ""
            )
            kind, vpn = view.pick(st, self._cfg)
            picked = {
                "net": f"{view.net_of(st)} (Kiwi network)",
                "own": vpn or "no VPN",
                "off": "",
            }[kind]
            if view.is_held(st):
                # not the connection ticked before: the hold decides what gets out
                picked = "held by your network"
            words = self.hero_title.get_label()
            self.header.kit_title.set_subtitle(f"{words} · {picked}" if picked else words)
            self._on_page()  # the network page's title may have changed
        finally:
            self._loading = False
            self._done()

    def _sync_banner(self) -> None:
        st, cfg = self._st, self._cfg
        conflicts = str(st.get("conflicts") or "")
        net_error = str(st.get("network_error") or "")
        provisional = (
            not self._limited  # confirming is for administrators
            and bool(st.get("armed"))
            and str(st.get("hardening")) == "paranoid"
            and cfg.get("hardening_confirmed") != "1"
            # only the full kill switch has a Paranoid layer to confirm
            and str(st.get("mode") or "full") == "full"
        )
        if provisional:
            self.banner.set_title(
                "Paranoid hardening is provisional — confirm while you still have a connection"
            )
            self.banner.set_button_label("Confirm")
        elif conflicts:
            self.banner.set_title(
                f"Another tunnel is running: {conflicts}. It cannot reach its server while armed."
            )
            self.banner.set_button_label(None)
        elif net_error and not st.get("network_refused"):
            # the file is in force, less a part that could never work
            self.banner.set_title(f"Your network's settings are in use, with one part left out: {net_error}.")
            self.banner.set_button_label(None)
        elif net_error:
            self.banner.set_title(
                f"Your network's settings could not be used: {net_error}."
                + (" The last good ones stay in force." if view.net_of(st) else "")
            )
            self.banner.set_button_label(None)
        self.banner.set_revealed(bool(provisional or conflicts or net_error))

    def _set_hero(self, tone, icon, title, subtitle) -> None:
        for widget, classes in (
            (self.hero, ("ok", "bad", "warn", "off")),
            (self.hero_icon, ("ok", "bad", "warn")),
        ):
            for c in classes:
                widget.remove_css_class(c)
        self.hero.add_css_class(tone)
        if tone in ("ok", "bad", "warn"):
            self.hero_icon.add_css_class(tone)
        self.hero_icon.set_from_icon_name(icon)
        self.hero_title.set_label(title)
        self.hero_sub.set_label(subtitle)

    # ── actions ───────────────────────────────────────────────────────────
    def _do(self, work, done="", failed="") -> None:
        """Ask the daemon off the main loop; say what came of it; show it."""
        if self._offline:
            self.toast("The kill switch daemon is not running — nothing was changed")
            self.refresh()  # puts back whatever was just flipped, and looks again
            return

        def ok(_result) -> None:
            if self._gone:
                return
            if done:
                self.toast(done)
            self.refresh()

        def bad(err) -> None:
            if self._gone:
                return
            self.toast(failed + reason(err))
            self.refresh()

        worker.run(work, ok, bad)

    def _stage(self, key, value) -> None:
        if self._loading:
            return
        value = "1" if value is True else "0" if value is False else str(value)
        self._do(lambda: self.d.set_pending(key, value), failed="Failed: ")

    def _on_arm(self, *_a) -> None:
        # what the daemon already says needs no call (and a refresh that puts
        # the switch back is not the person flipping it)
        if self._loading or self.arm_switch.get_active() == bool(self._st.get("armed")):
            return
        if self.arm_switch.get_active():
            self._do(lambda: self.d.arm(""))
        else:
            self._do(self.d.disarm)

    def _on_pick(self, check, item) -> None:
        """A tick in the connection list: a complete action, at once."""
        if self._loading or not check.get_active() or item["ticked"]:
            return
        kind = item["kind"]
        if kind == "net":
            target = view.network_target(self._st)
            self._do(lambda: self.d.set_mode(target))
        elif kind == "vpn":
            name = item["name"]
            self._do(lambda: self.d.arm(name))
        elif kind == "off":
            self._do(self.d.disarm)
        elif kind == "none":
            others = [k for k in self._pend if k != "vpn"]
            if others:
                self._ask_no_vpn(others)
            else:
                self._do(self._no_vpn)

    def _ask_no_vpn(self, others) -> None:
        """"No VPN" is applied through the staging bar, so everything else
        staged goes in with it. That used to happen first and be said after;
        now the person decides before anything is in effect."""
        n = len(others)
        dialog = self._dialog = Adw.AlertDialog(
            heading="Apply the other staged changes too?",
            body=f"“No VPN” takes effect through Apply, and {n} other staged "
            f"change{'s' if n != 1 else ''} would be applied with it: "
            f"{', '.join(self._title(k) for k in others)}.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("apply", "Apply All")
        dialog.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_close_response("cancel")

        def done(_d, response) -> None:
            self._dialog = None
            if response == "apply":
                self._do(self._no_vpn, done=self._no_vpn_words())
            else:
                self._list_key = None  # put the tick back where the daemon has it
                self.refresh()

        dialog.connect("response", done)
        dialog.present(self)

    def _no_vpn_words(self) -> str:
        others = [k for k in self._pend if k != "vpn"]
        if others:
            return (
                f"Applied, with {len(others)} other staged change{'s' if len(others) > 1 else ''}"
            )
        return ""

    def _no_vpn(self) -> None:
        """No VPN, a trusted node only: there is no single call for it, so it
        is staged, applied (with whatever else is staged — the toast says so)
        and turned on."""
        self.d.set_pending("vpn", "")
        self.d.apply()
        if view.net_of(self._st):
            self.d.set_mode("own")
        else:
            self.d.arm("")

    def _on_only_net(self, row, _p) -> None:
        # What the daemon already says needs no call. Not only while _loading:
        # a switch row reports a value it was given after the refresh that
        # gave it has finished, and that is not the person flipping it.
        if self._loading or row.get_active() == view.only_network(self._st)[1]:
            return
        mode = "network" if row.get_active() else "full"
        self._do(lambda: self.d.set_mode(mode))

    def _apply(self) -> None:
        self._do(self.d.apply, done="Applied", failed="Failed: ")

    def _revert(self) -> None:
        for s in self._settings.values():
            s.shown = None  # entries show the daemon's value again
        self._do(self.d.revert, done="Discarded", failed="Failed: ")

    def _confirm_hardening(self) -> None:
        self._do(self.d.confirm, done="Paranoid hardening confirmed", failed="Failed: ")
