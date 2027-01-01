"""The settings pages behind the front page, built once with the window.

Every daemon setting has one row here (the protected connection and the
Paranoid confirmation excepted: the front page's list and banner). The rows are
registered with the window, which keeps them current on every refresh: the
value in effect or staged, the staged mark, and what a setting does with the
connection ticked now (core/view.py).
"""

from __future__ import annotations

from gi.repository import Adw, GLib, Gtk

from ..core import view


def _page(tag, title, *groups) -> Adw.NavigationPage:
    page = Adw.PreferencesPage()
    for group in groups:
        page.add(group)
    return Adw.NavigationPage(child=page, title=title, tag=tag)


class Pages:
    """The window's settings pages (a mixin of Window)."""

    def build_pages(self) -> list:
        return [
            self._page_dns(),
            self._page_mode(),
            self._page_nodes(),
            self._page_reach(),
            self._page_hardening(),
            self._page_advanced(),
            self._page_network(),
        ]

    def sync_pages(self) -> None:
        """What the setting rows cannot show by themselves."""
        dns = self._val("dns_mode")
        why = next((w for v, _l, w in view.DNS_MODES if v == dns), "")
        self.dns_group.set_description(self.dns_text + ("\n\n" + why if why else ""))

        # the trusted node to pick from: the nodes there are now
        names = [""] + [n.get("name", "") for n in self._nodes]
        # the labels, not just the names: a node whose address was edited kept
        # its old address in the picker
        labels = ["None"] + [f"{n.get('name')} ({n.get('ip')})" for n in self._nodes]
        trusted = self._settings["trusted_node"]
        if trusted.values != names or getattr(trusted, "labels", None) != labels:
            trusted.values, trusted.labels = names, labels
            trusted.row.set_model(Gtk.StringList.new(labels))
        cur = self._val("trusted_node")
        trusted.row.set_selected(names.index(cur) if cur in names else 0)
        auto = self._val("auto_node", "0") == "1"
        trusted.subtitle = (
            "overridden while “any node” is on" if auto else "none means the VPN is always required"
        )
        self._sync_setting(trusted)
        if not view.locked("trusted_node", self._st):
            trusted.row.set_sensitive(not auto)

        self._fill_nodes()
        self._fill_hardening()
        self.deadman_group.set_visible(self._val("developer_mode", "0") == "1")

        net = view.net_of(self._st)
        self.network_page.set_title(net or "Your Network")
        self._fill_network()

    # ── DNS ───────────────────────────────────────────────────────────────
    def _page_dns(self):
        self.dns_text = (
            "Applications always talk to the local resolver stub, so what matters is "
            "where that stub forwards to. Anything else is blocked outright."
        )
        g = Adw.PreferencesGroup(title="Lookup Policy", description=self.dns_text)
        self.dns_group = g
        self._note(g, ("dns_mode",))
        self._combo(g, "dns_mode", "Send Lookups", view.DNS_MODES)

        c = Adw.PreferencesGroup(
            title="Chosen Resolver",
            description="Used when “A resolver I choose” is selected above. Turn on "
            "DNS-over-TLS for a public resolver; leave it off for one you own on a "
            "trusted path.",
        )
        self._note(c, ("dns_custom", "dns_dot"))
        self._entry(c, "dns_custom", "Resolver Address", "An IP address, e.g. 9.9.9.9")
        self._switch(c, "dns_dot", "DNS-over-TLS", "encrypt lookups to that resolver")

        s = Adw.PreferencesGroup(
            title="Internal Names",
            description="Extra routing domains, space separated — e.g. ~kiwi sends *.kiwi "
            "lookups to the chosen resolver, so internal names resolve the same at home "
            "and away.",
        )
        self._note(s, ("dns_search",))
        self._entry(s, "dns_search", "Routing Domains", "e.g. ~kiwi")
        return _page("dns", "DNS", g, c, s)

    # ── Mode and trusted node ─────────────────────────────────────────────
    def _page_mode(self):
        m = Adw.PreferencesGroup(
            title="Mode",
            description="Full is the kill switch. Node mode only pins DNS and is not leak "
            "protection.",
        )
        self._note(m, ("mode",))
        self._combo(m, "mode", "Mode", view.MODES)

        n = Adw.PreferencesGroup(
            title="Trusted Node",
            description="A kiwi-node that already tunnels for you can stand in for the VPN "
            "on its own network, matched on IP and MAC together. This is opt-in: with no "
            "node picked and the switch below off, the VPN is always required.",
        )
        self._note(n, ("trusted_node", "auto_node", "auto_connect"))
        self._combo(n, "trusted_node", "Satisfied by This Node", [("", "None", "")])
        self._switch(
            n,
            "auto_node",
            "Accept Any Trusted Node",
            "trust whichever configured node is the gateway; this overrides the pick above",
        )
        self._switch(
            n,
            "auto_connect",
            "Auto-connect",
            "the kill switch turns your VPN off at a trusted node, and on everywhere else",
        )
        return _page("mode", "Mode and Trusted Node", m, n)

    # ── kiwi-nodes ────────────────────────────────────────────────────────
    def _page_nodes(self):
        g = Adw.PreferencesGroup(
            title="Trusted kiwi-nodes",
            description="Gateways that already tunnel for you, so the VPN can be skipped on "
            "their network. Matched on IP and MAC together: MAC binding defeats a hostile "
            "network handing out your router's address. It does not defeat an attacker "
            "already on the wire forging a MAC — a deliberate tradeoff, not an oversight.",
        )
        add = Gtk.Button(
            icon_name="list-add-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Add Node"
        )
        add.add_css_class("flat")
        add.connect("clicked", lambda *_a: self._edit_node(None))
        g.set_header_suffix(add)
        self._nodes_add = add
        self.nodes_note = Adw.ActionRow(visible=False)
        self.nodes_note.add_prefix(Gtk.Image(icon_name="dialog-information-symbolic"))
        self.nodes_note.add_css_class("ks-note")
        g.add(self.nodes_note)
        self.nodes_group, self._node_rows, self._nodes_key = g, [], None
        return _page("nodes", "kiwi-nodes", g)

    def _fill_nodes(self) -> None:
        if view.is_held(self._st):
            note = view.HELD
        elif view.is_locked(self._st):
            note = "Not used on this computer: your network locks it to its own gateways"
        else:
            note = view.unused("nodes", self._st, self._cfg)
            note = note[:1].upper() + note[1:]
        locked = view.is_locked(self._st)
        self._nodes_add.set_sensitive(not locked)
        self.nodes_note.set_title(GLib.markup_escape_text(note))
        self.nodes_note.set_visible(bool(note))
        key = repr((self._nodes, locked))
        if key == self._nodes_key:
            return
        self._nodes_key = key
        for row in self._node_rows:
            self.nodes_group.remove(row)
        self._node_rows = []
        if not self._nodes:
            row = Adw.ActionRow(title="No nodes configured", subtitle="use + to add one")
            self.nodes_group.add(row)
            self._node_rows.append(row)
        esc = GLib.markup_escape_text
        for n in self._nodes:
            sub = f"{n.get('ip', '')}  ·  {n.get('mac') or 'any MAC (weaker)'}"
            if n.get("dns"):
                sub += f"  ·  DNS {n['dns']}"
            row = Adw.ActionRow(title=esc(n.get("name", "")), subtitle=esc(sub), activatable=True)
            row.connect("activated", lambda _r, nd=n: self._edit_node(nd))
            remove = Gtk.Button(
                icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Remove"
            )
            remove.add_css_class("flat")
            remove.add_css_class("error")
            name = n.get("name", "")
            remove.connect("clicked", lambda _b, nm=name: self._delete_node(nm))
            row.add_suffix(remove)
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            # the daemon refuses changes to them there as well (refuse_nodes)
            row.set_sensitive(not locked)
            self.nodes_group.add(row)
            self._node_rows.append(row)

    def _edit_node(self, node) -> None:
        node = node or {}
        fields = {}
        box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        box.add_css_class("boxed-list")
        for key, title in (
            ("name", "Name"),
            ("ip", "Gateway IP"),
            ("mac", "Gateway MAC"),
            ("dns", "Resolver on This Node"),
        ):
            r = Adw.EntryRow(title=title, text=str(node.get(key, "")))
            if key == "name" and node:
                # A node is saved under its name: a new name here was saved as
                # a second node beside the old one, or over another node of
                # that name. To rename one, add it anew and remove the old.
                r.set_editable(False)
                r.set_tooltip_text("A node keeps its name. To rename it, add a new one.")
            fields[key] = r
            box.append(r)
        dialog = Adw.AlertDialog(
            heading="Edit Node" if node else "Add Node",
            body="Leave the MAC blank to match on IP alone — weaker, and any network can "
            "then impersonate this node.",
        )
        dialog.set_extra_child(box)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("save", "Save")
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("save")
        dialog.set_close_response("cancel")

        def done(_d, response) -> None:
            if response != "save":
                return
            entry = {k: w.get_text().strip() for k, w in fields.items()}
            if not node and any(n.get("name") == entry["name"] for n in self._nodes):
                # saving would quietly replace that node
                self.toast(f"There is already a node called {entry['name']} — edit that one")
                return
            self.save_node(entry)

        dialog.connect("response", done)
        dialog.present(self)

    def save_node(self, node: dict) -> None:
        self._do(lambda: self.d.write_node(node), done="Saved", failed="Failed: ")

    def _delete_node(self, name) -> None:
        self._do(lambda: self.d.delete_node(name), done=f"Removed {name}", failed="Failed: ")

    # ── Reachable while armed ─────────────────────────────────────────────
    def _page_reach(self):
        g = Adw.PreferencesGroup(
            title="Things This Machine May Reach",
            description="Outgoing only. Replies to connections this machine starts come back, "
            "but nothing on these networks can open a connection TO it. Every entry is a "
            "hole in the kill switch, so keep the list short.",
        )
        self._note(g, ("allow_lan", "bypass_subnets"))
        self._switch(
            g,
            "allow_lan",
            "Allow the Local Network",
            "fills in the subnets your network cards are already on — printers, NAS, other "
            "machines; the same as typing them below",
        )
        self._entry(
            g,
            "bypass_subnets",
            "Always-Allowed Destinations",
            "Space separated CIDR, e.g. 192.168.1.0/24",
        )

        a = Adw.PreferencesGroup(
            title="Networks That May Reach This Machine",
            description="Two-way, and kept off the tunnel: these are the only networks that "
            "can open a connection TO this machine, and their traffic is pinned to the "
            "physical uplink so a full tunnel cannot swallow it.\n\n"
            "Put the network you administer over SSH here, or arming cuts the session you "
            "are sitting in. A NAT'd virtual machine also belongs here — its DHCP and DNS "
            "arrive inbound, so the outgoing lists above will not cover it.",
        )
        self._note(a, ("allow_in_ports", "mgmt_subnets", "strict_input"))
        self._entry(
            a,
            "allow_in_ports",
            "Inbound Ports to Keep Open",
            "Space separated port numbers, e.g. 22",
        )
        self._entry(
            a,
            "mgmt_subnets",
            "Management Networks",
            "Space separated CIDR, e.g. 192.168.200.0/24",
        )
        self._switch(
            a,
            "strict_input",
            "Also Restrict Inbound Replies",
            "tighter, but raises the risk of cutting a remote session; leave off on a "
            "machine you administer over the network",
        )
        return _page("reach", "Reachable While Armed", g, a)

    # ── Hardening ─────────────────────────────────────────────────────────
    def _page_hardening(self):
        g = Adw.PreferencesGroup(
            title="Enforcement Depth",
            description="Each level adds a layer the one below cannot see.",
        )
        self._note(g, ("hardening",))
        self._combo(g, "hardening", "Level", view.HARDENING)

        self.levels_group = Adw.PreferencesGroup(title="What Each Level Costs You")
        self._level_rows, self._levels_key = [], None

        c = Adw.PreferencesGroup(
            title="Confirming Paranoid",
            description="The first apply of Paranoid is provisional: confirm it in the banner "
            "within this many seconds, or the kill switch goes back to Strict by itself. "
            "15 to 3600; 90 by default.",
        )
        self._note(c, ("hardening_confirm_sec",))
        self._entry(
            c,
            "hardening_confirm_sec",
            "Seconds to Confirm Paranoid",
            "15 to 3600 seconds, e.g. 90",
        )
        return _page("hardening", "Hardening", g, self.levels_group, c)

    def _fill_hardening(self) -> None:
        # "In use" is what is in effect, never a staged pick: with Paranoid
        # staged and Strict enforced the page used to badge Paranoid "IN USE".
        cur = str(self._cfg.get("hardening", ""))
        staged = str(self._pend.get("hardening", ""))
        staged = staged if staged and staged != cur else ""
        if (cur, staged) == self._levels_key:
            return
        self._levels_key = (cur, staged)
        for row in self._level_rows:
            self.levels_group.remove(row)
        self._level_rows = []
        for value, label, icon, pro, con in view.HARDENING_DETAIL:
            row = Adw.ActionRow(title=label)
            row.set_subtitle(
                f"<b>+</b>  {GLib.markup_escape_text(pro)}\n<b>−</b>  {GLib.markup_escape_text(con)}"
            )
            row.set_subtitle_lines(0)
            row.set_use_markup(True)
            img = Gtk.Image(icon_name=icon)
            if value == cur:
                img.add_css_class("accent")
                row.add_css_class("accent")
            row.add_prefix(img)
            if value == cur:
                tag = Gtk.Label(label="IN USE", valign=Gtk.Align.CENTER)
                tag.add_css_class("ks-pill")
                tag.add_css_class("now")
                row.add_suffix(tag)
            elif value == staged:
                tag = Gtk.Label(label="STAGED", valign=Gtk.Align.CENTER,
                                tooltip_text=view.STAGED)
                tag.add_css_class("ks-pill")
                tag.add_css_class("off")
                row.add_suffix(tag)
            self.levels_group.add(row)
            self._level_rows.append(row)

    # ── Advanced ──────────────────────────────────────────────────────────
    def _page_advanced(self):
        g = Adw.PreferencesGroup(
            title="Staging",
            description="By default a change is queued and the bar at the bottom applies the "
            "whole batch at once, so switching setup never leaves a half-applied state.",
        )
        self._switch(
            g,
            "instant_apply",
            "Apply Changes Immediately",
            "skip staging; convenient, but you lose the guarantee that a reconfiguration "
            "lands as one transaction",
        )

        r = Adw.PreferencesGroup(
            title="Endpoint Lookup",
            description="When a VPN's server is a hostname it has to be resolved before the "
            "tunnel exists — and while armed the normal resolver is blocked. These servers "
            "are queried directly over HTTPS instead. They must be IP addresses: a hostname "
            "here would need resolving first, which is the problem it exists to solve. "
            "Servers are space separated; the query path is normally /dns-query.",
        )
        self._note(r, ("doh_servers", "doh_path"))
        self._entry(
            r,
            "doh_servers",
            "DNS-over-HTTPS Servers",
            "Space separated IP addresses, e.g. 1.1.1.1 9.9.9.9",
        )
        self._entry(r, "doh_path", "Query Path", "Usually /dns-query")

        dev = Adw.PreferencesGroup(
            title="Developer Mode",
            description="Recovery aids for working on a machine you can only reach over the "
            "network. They can switch your protection off, so they stay hidden until you "
            "ask for them.",
        )
        self._note(dev, ("developer_mode",))
        self._switch(
            dev, "developer_mode", "Show Recovery Aids", "reveals the auto-disarm timer below"
        )
        self.deadman_group = Adw.PreferencesGroup(
            title="Auto-Disarm (Deadman)",
            description="⚠  After arming, the kill switch DISARMS ITSELF unless you run "
            "“kiwi-killswitch confirm” within this many seconds. It exists so a bad rule on a "
            "remote machine cannot strand you — and it means this machine will deliberately "
            "stop protecting you, unattended. 0 turns it off.\n\n"
            "To recover at any time, from a terminal: kiwi-killswitch panic",
            visible=False,
        )
        self._note(self.deadman_group, ("deadman_sec",))
        self._entry(
            self.deadman_group,
            "deadman_sec",
            "Seconds Before Auto-Disarm",
            "0 disables it; anything below 30 is treated as 30",
        )
        return _page("advanced", "Advanced", g, r, dev, self.deadman_group)

    # ── what a Kiwi network decides ───────────────────────────────────────
    def _page_network(self):
        self.network_group = Adw.PreferencesGroup()
        self._fact_rows = []
        page = _page("network", "Your Network", self.network_group)
        self.network_page = page
        return page

    def _fill_network(self) -> None:
        net = view.net_of(self._st)
        self.network_group.set_title(GLib.markup_escape_text(f"Set by {net}" if net else ""))
        self.network_group.set_description(
            f"What {net}'s file decides for this computer. Used while its entry is ticked; "
            "changed on the network's side, not here."
            if net
            else "This computer is not in a Kiwi network."
        )
        facts = view.network_facts(self._st) if net else []
        if [r.get_title() for r in self._fact_rows] == [t for t, _v in facts] and all(
            r.get_subtitle() == GLib.markup_escape_text(v)
            for r, (_t, v) in zip(self._fact_rows, facts, strict=True)
        ):
            return
        for row in self._fact_rows:
            self.network_group.remove(row)
        self._fact_rows = []
        for title, value in facts:
            row = Adw.ActionRow(title=title, subtitle=GLib.markup_escape_text(value))
            row.add_css_class("property")
            row.set_subtitle_selectable(True)
            self.network_group.add(row)
            self._fact_rows.append(row)
