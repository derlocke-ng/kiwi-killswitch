"""What the window shows, worked out from the daemon's answers. No GTK here.

st   GetStatus: what is enforced right now, and a Kiwi network's policy
cfg  GetConfig: the settings in effect (strings)
pend GetPending: staged settings, not in effect until Apply

Where a setting applies, as the daemon uses it (daemon/kiwi-killswitchd:
Situation, Firewall.full, KillSwitch.refuse_setting):

  OWN_KEYS   your own VPN: the protected connection, node access, the trusted
             node, DNS. In a Kiwi network's modes the network's file decides
             these instead; they stay yours and come back with "your own VPN".
  KILL_KEYS  the kill switch itself: what may pass around the tunnel,
             hardening, endpoint lookup. Used whenever the kill switch is in
             force (your own VPN, or the network's "everything through the
             VPN"); not in node access and not in "only the network", which
             leave the Internet open.
  the rest   instant apply, developer mode and the deadman: always.
  LOCK_KEYS  refused, with OWN_KEYS, on a computer its network locks.
"""

from __future__ import annotations

OWN_KEYS = (
    "vpn",
    "mode",
    "trusted_node",
    "auto_node",
    "auto_connect",
    "dns_mode",
    "dns_custom",
    "dns_dot",
    "dns_search",
)
LOCK_KEYS = ("bypass_subnets", "allow_lan", "developer_mode", "deadman_sec", "doh_servers", "doh_path")
KILL_KEYS = (
    "bypass_subnets",
    "allow_lan",
    "allow_in_ports",
    "mgmt_subnets",
    "strict_input",
    "hardening",
    "hardening_confirmed",
    "hardening_confirm_sec",
    "doh_servers",
    "doh_path",
)

DNS_MODES = [
    (
        "tunnel",
        "Through the VPN",
        "Use the resolver the VPN provides. Queries leave only inside the tunnel.",
    ),
    (
        "system",
        "The network's own (trusted networks only)",
        "Only used when the gateway matches a trusted kiwi-node. On any other "
        "network lookups go to the VPN's resolver while the tunnel is up, and "
        "are blocked while it is down: an untrusted router's resolver is a "
        "surveillance channel.",
    ),
    ("custom", "A resolver I choose", "A fixed resolver, optionally over DNS-over-TLS."),
]

MODES = [
    ("full", "Full kill switch", "Nothing leaves except through the protected connection."),
    (
        "node",
        "Node access (DNS only — internet stays open)",
        "Internet stays open; only DNS is forced to the kiwi-node.",
    ),
]

HARDENING = [
    ("standard", "Standard", "Blocks what this machine sends and receives."),
    (
        "strict",
        "Strict (recommended)",
        "Also blocks traffic this machine forwards for something else.",
    ),
    ("paranoid", "Paranoid", "Also filters at the network card itself."),
]

# Short, concrete trade-offs. Every level is strictly safer than the one above
# it and strictly more likely to get in your way, and that is the only thing
# worth saying about them.
HARDENING_DETAIL = [
    (
        "standard",
        "Standard",
        "security-medium-symbolic",
        "Least likely to break anything.",
        "Containers, virtual machines and Waydroid can still reach the internet "
        "even when this machine itself is blocked.",
    ),
    (
        "strict",
        "Strict",
        "security-high-symbolic",
        "Closes the container and VM hole. The sensible default.",
        "A container is offline whenever the tunnel is down, rather than quietly "
        "using the normal connection.",
    ),
    (
        "paranoid",
        "Paranoid",
        "security-high-symbolic",
        "Catches raw-socket traffic that no other layer can even see.",
        "One wrong allow-rule takes this machine fully offline, so the first "
        "apply undoes itself unless you confirm it.",
    ),
]

# the daemon's dns_path values, in words
DNS_PATH = {
    "tunnel": "through the VPN",
    "system": "the network's own resolver",
    "custom": "a resolver you chose",
    "fallback": "through the VPN (this network isn't trusted)",
    "unmanaged": "left to the system (confined to the VPN)",
    "network": "to your network's resolvers",
    "blocked": "blocked",
    "split": "only its domains, to its resolver",
}

# A Kiwi network's modes: (title, what it means). {net} is the network's name,
# {vpn} its connection. The titles are the ones Quick Settings shows.
NET_MODES = {
    "full": (
        "Everything through the VPN",
        "Nothing leaves outside {vpn}{gw}. Every name is asked of {net}.",
    ),
    "network": (
        "Only the network (and its DNS)",
        "{net} through {vpn}, every name asked of {net}, the Internet direct.",
    ),
    "own": (
        "Your own VPN",
        "The connection you tick below, with your own settings, as without a network.",
    ),
    "off": ("Off", "Normal networking, {vpn} down."),
}

# The connection list's explanation, without a network and beside one.
VPN_ALONE = (
    "Tick the connection this kill switch protects. One at a time — any "
    "other tunnel you start cannot reach its server while armed. You "
    "connect and disconnect them yourself in GNOME Settings."
)
VPN_BESIDE = (
    "How this computer uses {net}: through {net}, through your own VPN with "
    "your own settings, or Off. Ticking one switches to it at once. You "
    "connect and disconnect your own connections in GNOME Settings."
)
LOCKED = "Set by your network."
# a refused first file, with no good one before it (the daemon's network_held)
HELD = "Held until your network sends a good file"
HELD_CARD = (
    "Your network's file was refused, and there was no good one before it. Only "
    "WireGuard gets out, and nothing here can be changed until a good file comes."
)
HELD_OUT = "To let this computer go, as root: kiwi-killswitch panic"
CHOICE = (
    "Set by your network. You choose whether everything goes through it, or only "
    "the network itself."
)
ADMINS_ONLY = (
    "Only administrators can see and change the kill switch on this computer. Your "
    "account is not in the admin group."
)
STAGED = "Staged — not applied yet"


def state(st: dict) -> str:
    """The daemon's one-word verdict. Derived here only for a daemon that
    predates the field — updating one scope and not the other is easy."""
    if st.get("state"):
        return str(st["state"])
    if not st.get("armed"):
        return "off"
    if not st.get("enforcing"):
        return "unprotected"
    if st.get("mode") == "node":
        return "dns-only"
    return "protected" if st.get("exit_iface") else "blocking"


def net_of(st: dict) -> str:
    return str(st.get("network") or "")


def is_held(st: dict) -> bool:
    """A refused first file holds this computer, locked: the daemon refuses
    every change until a good file comes, or root lets it go."""
    return bool(st.get("network_held"))


def is_locked(st: dict) -> bool:
    """Its network decides here: a file that locks it, or one that holds it."""
    return bool(net_of(st) and st.get("network_locked")) or is_held(st)


def may_choose(st: dict) -> bool:
    """Can the person pick between the network's modes? On a computer the
    network locks, only where its file leaves that to them."""
    return not is_locked(st) or bool(st.get("network_choice"))


def net_modes(st: dict) -> list[str]:
    return str(st.get("network_modes") or "").split()


def pick(st: dict, cfg: dict) -> tuple[str, str]:
    """What the connection list has ticked: ("net", ""), ("own", connection;
    "" for no VPN) or ("off", "")."""
    if net_of(st):
        mode = str(st.get("network_mode") or "")
        if mode in ("full", "network"):
            return "net", ""
        if mode == "own":
            return "own", str(cfg.get("vpn") or "")
        return "off", ""
    if st.get("armed"):
        return "own", str(cfg.get("vpn") or "")
    return "off", ""


def own_mode(st: dict, cfg: dict) -> str:
    """full or node, while one of your own connections is picked; "" else."""
    kind, _vpn = pick(st, cfg)
    return str(cfg.get("mode") or "full") if kind == "own" else ""


def network_target(st: dict) -> str:
    """The mode to ask for when the network's entry is picked: the one it is
    in, else the network's default, else its first one; "" if it offers none
    but off."""
    modes = net_modes(st)
    cur = str(st.get("network_mode") or "")
    if cur in ("full", "network"):
        return cur
    default = str(st.get("network_default") or "")
    if default in ("full", "network") and default in modes:
        return default
    return next((m for m in ("full", "network") if m in modes), "")


def only_network(st: dict) -> tuple[bool, bool, bool]:
    """The switch under the network's entry: (shown, on, can change). As in
    Quick Settings it is there only when the network offers both of its
    modes; with one, the entry's own line says which it is. Locked, it shows
    what the file says and cannot be changed (the list says why, once)."""
    modes = net_modes(st)
    on = str(st.get("network_mode") or network_target(st)) == "network"
    return "full" in modes and "network" in modes, on, may_choose(st)


# What a setting does in each case, by the table "Which setting applies where"
# in docs/network.md (checked cell by cell by tests/run.sh netsettings). A
# setting that applies says nothing; one that does nothing with what is ticked
# says why, in the words below.
STORED = {  # the network's full and network modes: kept, used again in `own`
    "vpn": "stored: {net}'s own connection is used now",
    "mode": "stored: {net}'s mode is used now",
    "trusted_node": "stored: {net}'s gateways stand in now",
    "auto_node": "stored: {net}'s gateways stand in now",
    "auto_connect": "stored: {net}'s own connection is used now",
    "nodes": "stored: {net}'s gateways stand in now",
    "dns_mode": "stored: every name goes to {net}'s resolvers now",
    "dns_custom": "stored: every name goes to {net}'s resolvers now",
    "dns_dot": "stored: every name goes to {net}'s resolvers now",
    "dns_search": "stored: every name goes to {net}'s resolvers now",
}
OPEN = {  # the network's `network` mode: the Internet stays open
    "allow_in_ports": "not used: in “Only the network” nothing inbound is filtered",
    "strict_input": "not used: in “Only the network” nothing inbound is filtered",
    "hardening": "in “Only the network” Strict covers forwarded traffic and Paranoid acts as Strict",
    "hardening_confirmed": "not used: in “Only the network” there is no Paranoid layer",
    "hardening_confirm_sec": "not used: in “Only the network” there is no Paranoid layer",
    "doh_servers": "not used: in “Only the network” nothing is blocked",
    "doh_path": "not used: in “Only the network” nothing is blocked",
}
SPLIT = {  # your own connection with "Only its networks" (design/ARCHITECTURE.md)
    "dns_mode": "not used: with “Only its networks” only its domains go to its resolver",
    "dns_custom": "not used: with “Only its networks” only its domains go to its resolver",
    "dns_dot": "not used: with “Only its networks” only its domains go to its resolver",
    "dns_search": "not used: with “Only its networks” only its domains go to its resolver",
    "trusted_node": "not used with “Only its networks”",
    "auto_node": "not used with “Only its networks”",
    "auto_connect": "not used with “Only its networks”",
    "nodes": "not used with “Only its networks”",
}
NODE = "not used: with node access the Internet stays open"
NODE_DNS = (
    "with node access every lookup goes to the trusted node's resolver; "
    "these apply when it has none, or while the VPN carries the traffic"
)
LOCK_WORDS = {  # refused on a locked computer
    "bypass_subnets": "Set by your network; yours is kept, but not used here",
    "allow_lan": "Set by your network; yours is kept, but not used here",
    "developer_mode": "Set by your network; the timer never turns this computer off",
    "deadman_sec": "Set by your network; the timer never turns this computer off",
    "doh_servers": "Fixed on a computer your network manages: the default is used, yours is kept",
    "doh_path": "Fixed on a computer your network manages: the default is used, yours is kept",
}


def locked(key: str, st: dict) -> str:
    """Why the network refuses this setting here; "" if it does not."""
    if is_locked(st) and (key in OWN_KEYS or key in LOCK_KEYS or key == "nodes"):
        return HELD if is_held(st) else LOCK_WORDS.get(key, LOCKED.rstrip("."))
    return ""


def unused(key: str, st: dict, cfg: dict) -> str:
    """What this setting does not do with the entry ticked now; "" when it
    applies. Off is said once, by the list, not on every setting."""
    net = net_of(st)
    kind, _vpn = pick(st, cfg)
    if is_held(st) and key == "hardening":
        return "Strict applies until your network sends a good file, whichever level is chosen"
    if is_locked(st) and key == "hardening":
        return "your network does not allow Standard; Strict and Paranoid apply"
    if is_locked(st) and key == "mgmt_subnets":
        return "private networks only, and only to get in: this computer connects to nothing there"
    if kind == "net":
        if key in STORED:
            return STORED[key].format(net=net)
        if st.get("network_mode") == "network" and key in OPEN:
            return OPEN[key]
    if kind == "own" and str(cfg.get("mode") or "full") == "node":
        # management networks are kept off a VPN up beside the node (_sync_mgmt)
        if key in KILL_KEYS and key != "mgmt_subnets":
            return NODE
        if key in ("dns_mode", "dns_custom"):
            return NODE_DNS
    if kind == "own" and in_split(st):
        if key in OPEN:
            return OPEN[key].replace("“Only the network”", "“Only its networks”")
        if key in SPLIT:
            return SPLIT[key]
    return ""


def in_split(st: dict) -> bool:
    """Your own connection with "Only its networks", in effect now."""
    return bool(st.get("armed")) and st.get("mode") == "split"


def root_note(which: str, st: dict, cfg: dict) -> str:
    """One line over a group of the front page: "own" (your own VPNs' pages)
    or "every" (the pages for every connection)."""
    net = net_of(st)
    kind, _vpn = pick(st, cfg)
    if which == "own":
        if is_held(st):
            return HELD + "."
        if is_locked(st):
            return LOCKED
        if kind == "net":
            return (
                f"Stored: {net} decides these while its entry is ticked. They apply "
                "again when you tick one of your own connections."
            )
        if kind == "own" and in_split(st):
            return (
                "With “Only its networks”, DNS and trusted nodes are not used: only "
                "its domains go to its resolver."
            )
        return ""
    if kind == "net" and st.get("network_mode") == "network":
        return (
            "With “Only the network”, incoming ports, inbound replies, endpoint lookup "
            "and confirming Paranoid do nothing; the rest applies."
        )
    if kind == "own" and str(cfg.get("mode") or "full") == "node":
        return (
            "With node access the Internet stays open: of these, only the management "
            "networks apply now."
        )
    if kind == "own" and in_split(st):
        return (
            "With “Only its networks”, incoming ports, inbound replies, endpoint lookup "
            "and confirming Paranoid do nothing; the rest applies."
        )
    if is_held(st):
        return "Some of these wait for a good file from your network; their pages say which."
    if is_locked(st):
        return "Some of these are set by your network; their pages say which."
    return ""


def hero(st: dict) -> tuple[str, str, str, str]:
    """(tone, icon, title, subtitle) of the status card.

    A kill switch has exactly one question — am I protected — and burying the
    answer in a subtitle is how people end up trusting a switch that is not
    actually enforcing anything."""
    tone, icon, title, sub = _hero(st)
    # held: the state keeps its colour and word, the card says why nothing can
    # be changed and the one way out. Never over NOT PROTECTED (INVARIANT 5).
    if is_held(st) and state(st) in ("blocking", "protected"):
        sub = f"{HELD_CARD}\n{HELD_OUT}"
    return tone, icon, title, sub


def _hero(st: dict) -> tuple[str, str, str, str]:
    net = net_of(st)
    locked_here = is_locked(st)
    detail = str(st.get("detail", ""))
    core = detail.split(" — conflicting tunnel")[0]
    vpn = str(st.get("vpn") or "")
    now = state(st)
    if now == "off" and net:
        return (
            "off",
            "changes-allow-symbolic",
            "Not protecting",
            LOCKED
            if locked_here
            else f"Normal networking. Pick how this computer uses {net} below.",
        )
    if now == "off":
        return (
            "off",
            "changes-allow-symbolic",
            "Not protecting",
            "Normal networking. Pick a connection below and turn this on.",
        )
    if now == "unprotected":
        # INVARIANT 5: armed-but-not-enforcing looks safe and is not. This is
        # the one state the UI must never soften.
        return (
            "bad",
            "dialog-error-symbolic",
            "NOT PROTECTED",
            f"{detail}\nCheck: journalctl -u kiwi-killswitchd",
        )
    if now == "blocking":
        return (
            "warn",
            "network-offline-symbolic",
            "Blocking everything",
            f"{core}\nNothing can leave until a permitted path is back. This is the switch working.",
        )
    if net and st.get("network_mode") == "network":
        # The network's open mode: not a kill switch, and not shown in the
        # colour that means one — but not an alarm either, since the network
        # offers it on purpose. Not network-vpn-symbolic: Adwaita draws that
        # as a padlock.
        waiting = (
            ""
            if st.get("exit_iface")
            else f"\nWaiting for {vpn}: until then names cannot be looked up."
        )
        return (
            "off",
            "network-workgroup-symbolic",
            "Only the network",
            f"Only {net} goes through {vpn}, and every name is asked of {net}. "
            f"The Internet goes direct.{waiting}",
        )
    if now == "dns-only" and st.get("mode") == "split":
        # your own VPN with "Only its networks": not a kill switch either, and
        # chosen on purpose — grey, like the network's open mode
        return (
            "off",
            "network-workgroup-symbolic",
            "Only its networks",
            f"{detail[:1].upper() + detail[1:]}.\nNot a kill switch.",
        )
    if now == "dns-only":
        # Node mode leaves the internet open. It must never be shown in the
        # colour, or with the word, that means traffic cannot leak.
        return (
            "warn",
            "dialog-warning-symbolic",
            "DNS only — not a kill switch",
            f"{core}\nNothing stops traffic from leaving in this mode. For leak protection "
            "choose “Full kill switch” under Mode and Trusted Node.",
        )
    dns = DNS_PATH.get(str(st.get("dns_path")), str(st.get("dns_path")))
    return (
        "ok",
        "changes-prevent-symbolic",
        "Protected",
        f"{core}  ·  DNS {dns}  ·  {st.get('hardening', '?')} hardening",
    )


def vpn_type(typ: str) -> str:
    return typ.replace("wireguard", "WireGuard").replace("vpn", "OpenVPN / plugin")


def entries(
    st: dict, cfg: dict, pend: dict, vpns: list, nodes: list, splits: dict | None = None
) -> list[dict]:
    """The connection list, top to bottom. Each entry: kind (net, vpn, none,
    off, empty), name, title, subtitle, pill (word, colour) or None, ticked,
    can (may be picked), staged; your own connections also `split` (see
    split_of).

    On a Kiwi network its entry comes first, then your own connections, then
    Off; a network adds itself, it takes nothing away. A computer the network
    locks shows only the network's entry (and Off while it is off)."""
    if is_held(st):
        # nothing to pick: there is no network's entry yet, and the daemon
        # refuses the person's own connections until a good file comes
        return [
            {
                "kind": "empty",
                "name": "",
                "title": "Held by your network",
                "subtitle": "Your own connections wait until it sends a good file.",
                "pill": None,
                "ticked": False,
                "can": False,
                "staged": False,
            }
        ]
    net, locked_here = net_of(st), is_locked(st)
    kind, picked_vpn = pick(st, cfg)
    now = state(st)
    staged_vpn = pend.get("vpn")
    out: list[dict] = []
    if net:
        nvpn = str(st.get("network_vpn") or st.get("vpn") or "")
        # without admin rights neither the gateways nor the connections are
        # listed: go by what is in force
        gated = st.get("network_gateways") or now == "trusted-node"
        gw = " or the network's gateway" if gated else ""
        target = network_target(st)
        title, what = NET_MODES.get(target, ("Off", NET_MODES["off"][1]))
        up = any(n == nvpn and a == "yes" for n, _t, a in vpns) or (
            not vpns and bool(st.get("exit_iface"))
        )
        if (
            kind == "net"
            and st.get("network_mode") == "full"
            and now in ("protected", "trusted-node")
        ):
            pill = ("PROTECTING", "now")
        else:
            pill = ("CONNECTED", "on") if up else ("OFF", "off")
        out.append(
            {
                "kind": "net",
                "name": net,
                "title": f"{net} (Kiwi network)",
                "subtitle": f"{title}. " + what.format(net=net, vpn=nvpn, gw=gw)
                if target
                else f"{net} offers no mode but Off on this computer",
                "pill": pill,
                "ticked": kind == "net",
                "can": bool(target) and not locked_here,
                "staged": False,
            }
        )
        vpns = [v for v in vpns if v[0] != nvpn]
    if not locked_here:
        # only while the TUNNEL is the exit — on a trusted node the selected
        # connection is not what is protecting anything
        protecting = now == "protected" and kind == "own"
        for name, typ, active in vpns:
            if protecting and name == picked_vpn:
                pill = ("PROTECTING", "now")
            elif active == "yes":
                pill = ("CONNECTED", "on")
            else:
                pill = ("OFF", "off")
            sub = vpn_type(typ)
            if net:
                sub += " · your own VPN, with your own settings"
            split = split_of(name, st, cfg, (splits or {}).get(name))
            if split["on"]:
                sub += " · only its networks"
            out.append(
                {
                    "kind": "vpn",
                    "name": name,
                    "title": name,
                    "subtitle": sub,
                    "pill": pill,
                    "ticked": kind == "own" and name == picked_vpn,
                    "can": True,
                    "staged": staged_vpn is not None and staged_vpn == name != picked_vpn,
                    "split": split,
                }
            )
        if not vpns and not net:
            out.append(
                {
                    "kind": "empty",
                    "name": "",
                    "title": "No VPN connections yet",
                    "subtitle": "Add a WireGuard or OpenVPN connection in GNOME Settings → "
                    "Network, then come back",
                    "pill": None,
                    "ticked": False,
                    "can": False,
                    "staged": False,
                }
            )
        # "None" is a real choice: a trusted kiwi-node can stand in for the VPN
        # on its own network, and away from it everything is blocked. Offered
        # while there is a node to stand in, or while it is what is in force.
        if nodes or str(cfg.get("auto_node")) == "1" or (kind == "own" and not picked_vpn):
            out.append(
                {
                    "kind": "none",
                    "name": "",
                    "title": "No VPN (a trusted node only)",
                    "subtitle": "Protected on a trusted kiwi-node's network; "
                    "anywhere else everything is blocked.",
                    "pill": ("PROTECTING", "now")
                    if kind == "own" and not picked_vpn and now == "trusted-node"
                    else None,
                    "ticked": kind == "own" and not picked_vpn,
                    "can": True,
                    "staged": staged_vpn == "" and picked_vpn != "",
                }
            )
    if not locked_here or kind == "off":
        nvpn = str(st.get("network_vpn") or "")
        out.append(
            {
                "kind": "off",
                "name": "",
                "title": "Off",
                "subtitle": NET_MODES["off"][1].format(vpn=nvpn)
                if net
                else "Normal networking, the kill switch is off.",
                "pill": None,
                "ticked": kind == "off",
                "can": not locked_here,
                "staged": False,
            }
        )
    return out


def split_of(name: str, st: dict, cfg: dict, stored: dict | None) -> dict:
    """ "Only its networks" for one of your own connections: on, the networks
    and domains named by hand ("" = the connection's own), what is in effect
    now (only while it is), and a note when the switch does nothing now."""
    stored = stored or {}
    kind, vpn = pick(st, cfg)
    on = str(stored.get("split", "0")) == "1"
    here = kind == "own" and vpn == name
    now = (
        (str(st.get("split_subnets") or ""), str(st.get("split_domains") or ""))
        if here and in_split(st)
        else None
    )
    note = ""
    if kind == "net":
        note = f"kept, not used now: {net_of(st)}'s own connection is in use"
    elif here and on and str(cfg.get("mode") or "full") == "node":
        note = "not used now: node access comes first (Mode and Trusted Node)"
    return {
        "on": on,
        "subnets": str(stored.get("subnets", "")),
        "domains": str(stored.get("domains", "")),
        "now": now,
        "note": note,
    }


def network_facts(st: dict) -> list[tuple[str, str]]:
    """What the network's file decides for this computer, as (title, value)."""
    words = {m: NET_MODES[m][0] for m in NET_MODES}
    modes = [words.get(m, m) for m in net_modes(st)]
    return [
        ("Connection", str(st.get("network_vpn") or "") or "none"),
        ("Modes", ", ".join(modes) or "none"),
        ("Default Mode", words.get(str(st.get("network_default") or ""), "none")),
        ("Gateways", str(st.get("network_gateways") or "") or "none"),
        ("Resolvers", str(st.get("network_dns") or "") or "the ones its connection gives"),
        ("Mesh Subnets", str(st.get("network_mesh") or "") or "none"),
        ("Domains", str(st.get("network_domains") or "") or "none"),
        (
            "Locked",
            "no"
            if not is_locked(st)
            else "yes: you choose between its modes"
            if may_choose(st)
            else "yes: only its modes, set by your network",
        ),
    ]
