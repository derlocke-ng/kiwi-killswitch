"""A stand-in daemon for the settings app, and the states it is shown in.

Used by tests/gui_smoke.py (what the window says in each state) and
tests/gui_shots.py (pictures of it). The settings round trip in gui_smoke.py
talks to the real daemon instead.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from kiwi_killswitch.core.daemon import AdminsOnly  # noqa: E402

CONFIG = {"vpn": "wg-home", "mode": "full", "trusted_node": "", "auto_node": "0",
          "dns_mode": "tunnel", "dns_custom": "", "dns_dot": "0", "dns_search": "",
          "bypass_subnets": "", "allow_lan": "0", "allow_in_ports": "22",
          "mgmt_subnets": "", "strict_input": "0", "hardening": "strict",
          "hardening_confirmed": "0", "instant_apply": "0", "developer_mode": "1",
          "deadman_sec": "0", "hardening_confirm_sec": "90",
          "doh_servers": "1.1.1.1 9.9.9.9", "doh_path": "/dns-query"}


class FakeDaemon:
    def __init__(self, status, config=None, pending=None, vpns=None, nodes=None, splits=None):
        self._status = dict({"armed": True, "enforcing": True, "mode": "full",
                             "exit_iface": "", "vpn": "wg-home", "dns_path": "tunnel",
                             "hardening": "strict", "node": "", "conflicts": "",
                             "pending": 0, "detail": ""}, **status)
        self._config = dict(CONFIG, **(config or {}))
        self._pending = dict(pending or {})
        self._vpns = vpns if vpns is not None else [("wg-home", "wireguard", "yes"),
                                                    ("work-ovpn", "vpn", "no")]
        self._nodes = nodes if nodes is not None else [
            {"name": "m1", "ip": "192.168.50.1", "mac": "", "dns": "192.168.50.1"}]
        self._splits = splits or []         # ListSplit: [{vpn, split, subnets, domains}]
        self.calls = []                     # (method, args) of every action asked for
        self.limited = False                # True: a person without admin rights

    def status(self):
        if self.limited and not self._status.get("network_locked"):
            raise AdminsOnly
        return dict(self._status)

    def config(self):
        return dict(self._config)

    def pending(self):
        return dict(self._pending)

    def list_vpns(self):
        return list(self._vpns)

    def list_nodes(self):
        return list(self._nodes)

    def list_split(self):
        return [dict(e) for e in self._splits]

    def watch(self, cb):
        return None

    def watch_name(self, appeared, vanished):
        return 0                            # no bus: the window looks once by itself

    def unwatch_name(self, watch_id):
        return None

    def __getattr__(self, name):            # set_pending, apply, arm, set_mode, ...
        return lambda *a, **k: self.calls.append((name, a))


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

# A Kiwi network: (name, status, hero title, hero tone, the entry ticked, locked)
NET = {"network": "home", "vpn": "kiwi-home", "network_vpn": "kiwi-home",
       "network_modes": "full network off", "network_default": "full",
       "network_locked": False, "network_gateways": "home gateway 10.9.0.2",
       "network_dns": "10.9.0.1", "network_mesh": "10.9.0.0/16", "network_domains": "home",
       "network_error": ""}
NET_CASES = [
    ("network, full, through the tunnel",
     dict(NET, state="protected", mode="full", network_mode="full", exit_iface="kiwi-home",
          dns_path="network", detail="protected via kiwi-home"), "Protected", "ok", "net", False),
    ("network, full, through its gateway",
     dict(NET, state="trusted-node", mode="full", network_mode="full", exit_iface="lan0",
          node="home gateway", detail="protected by home gateway"), "Protected", "ok", "net", False),
    ("network, only the network",
     dict(NET, state="dns-only", mode="network", network_mode="network", exit_iface="kiwi-home",
          detail="only home through kiwi-home, its DNS for every name, internet open"),
     "Only the network", "off", "net", False),
    ("network, only the network, tunnel not up yet",
     dict(NET, state="dns-only", mode="network", network_mode="network", exit_iface="",
          detail="waiting for kiwi-home — home unreachable, lookups blocked, internet open"),
     "Only the network", "off", "net", False),
    ("network, off", dict(NET, armed=False, enforcing=False, state="off", mode="off",
                          network_mode="off", detail="disarmed"), "Not protecting", "off", "off", False),
    ("network, your own VPN beside it",
     dict(NET, state="protected", mode="full", network_mode="own", vpn="wg-home",
          exit_iface="wg0", detail="protected via wg0"), "Protected", "ok", "wg-home", False),
    ("network that offers only full, your own VPN and off still there",
     dict(NET, state="blocking", mode="full", network_mode="full", network_modes="full",
          detail="blocking — waiting for kiwi-home"), "Blocking everything", "warn", "net", False),
    ("network, locked to full, blocking",
     dict(NET, state="blocking", mode="full", network_mode="full", network_modes="full off",
          network_locked=True, detail="blocking — waiting for kiwi-home"),
     "Blocking everything", "warn", "net", True),
]
