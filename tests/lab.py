#!/usr/bin/env python3
"""Regression lab for kiwi-killswitchd — run it through tests/run.sh.

It loads the REAL daemon file, unmodified, inside a throwaway user + network
namespace and drives it for real: real nft, real routing, real sockets.

Guard: only `ip` and `nft` are actually executed by the daemon code, and they
act on the private namespace. nmcli / wg / resolvectl / systemctl are answered
from canned text, so nothing here can reach the host's NetworkManager,
resolved or systemd — and nothing here needs root.

Every test is named for the failure it guards against. Each of those failures
happened; see design/TODO.md.
"""
import errno
import importlib.machinery
import importlib.util
import ipaddress
import itertools
import hashlib
import json
import os
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
DAEMON = os.path.join(HERE, "..", "daemon", "kiwi-killswitchd")
SCR = os.environ.get("LAB_DIR", "/nonexistent")


def load():
    ld = importlib.machinery.SourceFileLoader("ksd", DAEMON)
    spec = importlib.util.spec_from_loader("ksd", ld)
    m = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    ld.exec_module(m)
    return m


ksd = load()
ksd.STATE_DIR = SCR
ksd.CONFIG_JSON = SCR + "/config.json"
ksd.NETWORK_JSON = SCR + "/network.json"     # never the host's /etc copy
ksd.RUNTIME_RULESET = SCR + "/run.nft"
ksd.BOOT_RULESET = SCR + "/boot.nft"
ksd.nft_apply.__defaults__ = (ksd.RUNTIME_RULESET,)
LOG = []
ksd.log = LOG.append                     # keep the daemon's chatter out of the report

REAL = {"ip", "nft", "ss"}   # (ss only reads, and only this namespace's sockets)
FAKE = {"active": [], "all": [], "show": {}, "calls": [], "wg": {}}
# A Kiwi network's own connection, as NetworkManager would keep its profile:
# just enough of `connection show/modify/up/down id <name>` for NetConn.
NM = {}
_real_run = ksd.run


def nm_conn(cmd):
    """(stdout, rc) for the nmcli verbs NetConn uses; None for anything else."""
    if "connection" not in cmd or "id" not in cmd:
        return None
    i = cmd.index("connection")
    verb, name = cmd[i + 1], cmd[cmd.index("id") + 1]
    if name not in NM:
        return "", 10
    props = NM[name]
    if verb == "show":
        fields = cmd[cmd.index("-f") + 1].split(",")
        return "\n".join(f"{f}:{props.get(f, '')}" for f in fields), 0
    if verb == "modify":
        args = cmd[cmd.index("id") + 2:]
        for k, v in zip(args[::2], args[1::2]):
            have = [x for x in re.split(r",\s*", props.get(k.lstrip("+-"), "")) if x]
            if k.startswith("+"):
                props[k[1:]] = ", ".join(have + [v])
            elif k.startswith("-"):
                gone = {x.strip() for x in v.split(",")}
                props[k[1:]] = ", ".join(x for x in have if x not in gone)
            else:
                props[k] = v
        return "", 0
    return "", 0                              # up / down: the test decides the world


def guarded(cmd, **kw):
    if cmd[0] in REAL:
        return _real_run(cmd, **kw)
    FAKE["calls"].append(cmd)
    out, rc = "", 0
    handled = nm_conn(cmd) if cmd[0] == "nmcli" else None
    if handled is not None:
        out, rc = handled
    elif cmd[0] == "nmcli":
        fields = cmd[cmd.index("-f") + 1] if "-f" in cmd else ""
        if "--active" in cmd:           # NAME,TYPE,DEVICE — tests may omit the device
            out = "\n".join(ln if ln.count(":") >= 2 else ln + ":" for ln in FAKE["active"])
        elif fields == "NAME,TYPE":
            out = "\n".join(FAKE["all"])
        else:
            out = FAKE["show"].get((fields, cmd[-1]), "")
    elif cmd[0] == "wg" and cmd[3:4] == ["peers"] and cmd[2] in FAKE["wg"]:
        out = "\n".join(peer[0] for peer in FAKE["wg"][cmd[2]])
    elif cmd[0] == "wg" and cmd[3:4] in (["latest-handshakes"], ["persistent-keepalive"]) \
            and cmd[2] in FAKE["wg"]:
        # FAKE["wg"][iface] = [(public key, latest handshake, keepalive), ...]
        col = 1 if cmd[3] == "latest-handshakes" else 2
        out = "\n".join(f"{peer[0]}\t{peer[col]}" for peer in FAKE["wg"][cmd[2]])
    elif cmd[0] == "wg":
        rc = 1
    elif cmd[0] == "systemctl" and "InvocationID" in cmd:
        out = FAKE.get("nm_invocation", "")
    elif cmd[0] == "resolvectl" and cmd[1:2] == ["domain"] and len(cmd) > 2:
        # resolved's routing domains per link, as far as Dns.intact() asks
        if len(cmd) > 3:
            RESOLVED[cmd[2]] = cmd[3:]
        else:
            out = f"Link 9 ({cmd[2]}): " + " ".join(RESOLVED.get(cmd[2], []))
    elif cmd[0] == "resolvectl" and cmd[1:2] == ["revert"]:
        RESOLVED.pop(cmd[2], None)
    return subprocess.CompletedProcess(cmd, rc, out + ("\n" if out else ""), "")


RESOLVED = {}


ksd.run = guarded
Net = ksd.Net

# ---------------------------------------------------------------------------
RESULTS = {"ok": 0, "fail": 0}


def check(name, cond, detail=""):
    RESULTS["ok" if cond else "fail"] += 1
    print(f"  {'ok  ' if cond else 'FAIL'}  {name}" + (f"   [{detail}]" if detail and not cond else ""))
    return cond


def raises(fn, *a):
    try:
        fn(*a)
        return False
    except ValueError:
        return True


def sh(*cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    return (r.stdout + r.stderr).strip()


def fresh(**over):
    for suffix in ("", ".bak", ".tmp"):
        try:
            os.remove(ksd.CONFIG_JSON + suffix)
        except OSError:
            pass
    net_gone()
    cfg = ksd.Config()
    for k, v in over.items():
        cfg[k] = v
    cfg.save()
    ks = ksd.KillSwitch(cfg, None)
    ks.notified = 0

    def _notify():
        ks.notified += 1
    ks._notify = _notify
    return cfg, ks


def tables():
    return sh("nft", "list", "tables")


def our_rules():
    """Policy rules at our priority, either family."""
    return [ln for ln in (sh("ip", "rule") + "\n" + sh("ip", "-6", "rule")).splitlines()
            if ln.startswith(f"{ksd.MGMT_RULE_PRIO}:")]


def chain(name):
    """A chain's rules, with those of the gateway's own chains it jumps to."""
    out = sh("nft", "list", "chain", "inet", ksd.TABLE, name)
    for sub in ("via_gate_dns", "via_gate", "via_gate_in", "via_home"):
        if f"jump {sub} " in out:
            out += "\n" + sh("nft", "list", "chain", "inet", ksd.TABLE, sub)
    return out


def mkev(exit="", tunnel=True, eps=(), hostnames=False, resolver="", dns_link="", node=None):
    ev = ksd.Eval()
    ev.exit_iface, ev.exit_is_tunnel, ev.complete = exit, tunnel, bool(exit)
    ev.endpoints, ev.hostnames = list(eps), hostnames
    ev.resolver, ev.dns_link, ev.node = resolver, dns_link, node
    return ev


def fake_physical(*names):
    """veth/dummy links have no sysfs `device`; let these stand in for real NICs."""
    orig = Net.is_physical
    Net.is_physical = staticmethod(lambda i: i in names or orig(i))


class Peer:
    """A second netns (the LAN / gateway / VPN server), joined by a veth."""

    def __init__(self):
        self.p = subprocess.Popen(["unshare", "-n", "sleep", "600"])
        time.sleep(0.4)
        self.pid = str(self.p.pid)

    def run(self, *cmd):
        r = subprocess.run(["nsenter", "-t", self.pid, "-n", *cmd],
                           capture_output=True, text=True)
        return (r.stdout + r.stderr).strip()

    def popen(self, *cmd):
        return subprocess.Popen(["nsenter", "-t", self.pid, "-n", *cmd],
                                stdout=subprocess.PIPE, text=True)

    def close(self):
        self.p.kill()


def link(peer, dev="lan0"):
    sh("ip", "link", "add", dev, "type", "veth", "peer", "name", "peer0")
    sh("ip", "link", "set", "peer0", "netns", peer.pid)
    sh("ip", "addr", "add", "10.9.0.1/24", "dev", dev)
    sh("ip", "-6", "addr", "add", "fd00:9::1/64", "dev", dev, "nodad")
    sh("ip", "link", "set", dev, "up")
    peer.run("ip", "link", "set", "lo", "up")
    peer.run("ip", "addr", "add", "10.9.0.2/24", "dev", "peer0")
    peer.run("ip", "addr", "add", "203.0.113.9/32", "dev", "peer0")
    peer.run("ip", "-6", "addr", "add", "fd00:9::2/64", "dev", "peer0", "nodad")
    peer.run("ip", "link", "set", "peer0", "up")
    peer.run("ip", "route", "add", "default", "via", "10.9.0.1")
    time.sleep(2.0)


RECV = r'''
import socket, select, sys, time
s4 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s4.bind(("0.0.0.0", int(sys.argv[2])))
s6 = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
s6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1); s6.bind(("::", int(sys.argv[2])))
end = time.time() + float(sys.argv[1]); got = set()
while time.time() < end:
    r, _, _ = select.select([s4, s6], [], [], 0.2)
    for s in r:
        d, a = s.recvfrom(100); got.add(d.decode())
print(" ".join(sorted(got)))
'''


def probe(peer, targets, secs=3.5, port=51820, dev=""):
    """Send UDP to each (label, family, addr); return the labels the peer got.
    With `dev`, out of that link only, the way resolved sends a link's
    lookups (IP_UNICAST_IF, 50 on Linux: ifindex in network byte order)."""
    rx = peer.popen("python3", "-c", RECV, str(secs), str(port))
    time.sleep(0.5)
    end = time.time() + secs - 1.2
    while time.time() < end:
        for label, fam, addr in targets:
            s = socket.socket(fam, socket.SOCK_DGRAM)
            try:
                if dev:
                    s.setsockopt(socket.IPPROTO_IP, 50,
                                 struct.pack("!I", socket.if_nametoindex(dev)))
                s.sendto(label.encode(), (addr, port))
            except OSError:
                pass
            s.close()
        time.sleep(0.4)
    return set(rx.communicate()[0].split())


# ---- a Kiwi network ---------------------------------------------------------
# The contract's example, moved to addresses that do not collide with the lab
# LAN (10.9.0.0/24, gateway 10.9.0.2): the mesh is 10.99.0.0/16.
POLICY = {"version": 1, "network": "home", "vpn": "kiwi-home",
          "modes": ["full", "network", "off"], "default": "full", "locked": False,
          "gateways": [{"name": "home gateway", "ip": "10.9.0.2",
                        "macs": ["02:00:00:00:00:01", "02:00:00:00:00:02"]}],
          "dns": ["10.99.0.1"], "mesh": ["10.99.0.0/16"], "domains": ["home"]}


def net_file(d=None, raw=None, mode=0o644, **over):
    """Write network.json the way kiwi-server's agent does: whole, by rename."""
    tmp = ksd.NETWORK_JSON + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(raw if raw is not None else json.dumps(dict(d or POLICY, **over)).encode())
    os.chmod(tmp, mode)
    os.replace(tmp, ksd.NETWORK_JSON)


def net_gone():
    for fn in (os.remove, os.rmdir):
        try:
            fn(ksd.NETWORK_JSON)
            return
        except OSError:
            continue


def net_world():
    """kiwi-home as kiwi-server leaves it: a WireGuard profile whose server is
    the lab gateway, never the default route, IPv6 off, not connected."""
    FAKE["calls"].clear()
    FAKE["active"] = []
    FAKE["all"] = ["kiwi-home:wireguard", "other-vpn:wireguard"]
    FAKE["show"] = {("wireguard.peers", "kiwi-home"):
                    "wireguard.peers:KEY= allowed-ips=0.0.0.0/0 endpoint=10.9.0.2:51820"}
    NM.clear()
    NM["kiwi-home"] = {"connection.autoconnect": "yes", "ipv4.never-default": "yes",
                       "ipv4.dns-search": "~home", "ipv4.routes": "",
                       "ipv6.method": "disabled", "ipv6.never-default": "no",
                       "ipv6.routes": ""}
    NM["other-vpn"] = dict(NM["kiwi-home"])


def tunnel_up(default=False):
    """kiwi-home connected: a real WireGuard link carrying a mesh address."""
    sh("ip", "link", "add", "kiwi-home", "type", "wireguard")
    sh("ip", "addr", "add", "10.99.0.7/16", "dev", "kiwi-home")
    sh("ip", "link", "set", "kiwi-home", "up")
    if default:
        # a full tunnel's way of taking everything (OpenVPN's def1): two /1
        # routes beat the LAN's default. A second default at a worse metric
        # does not — the kernel would still use the LAN, which the status
        # now (rightly) reports as "does not carry everything"
        sh("ip", "route", "add", "0.0.0.0/1", "dev", "kiwi-home")
        sh("ip", "route", "add", "128.0.0.0/1", "dev", "kiwi-home")
    FAKE["active"] = ["kiwi-home:wireguard:kiwi-home"]
    FAKE["show"][("IP4.ADDRESS,IP6.ADDRESS,IP4.GATEWAY", "kiwi-home")] = \
        "IP4.ADDRESS[1]:10.99.0.7/16"


def tunnel_down():
    sh("ip", "link", "del", "kiwi-home")
    FAKE["active"] = []


def nm(verb):
    """The nmcli calls of one kind the daemon made: modify, up or down."""
    return [c for c in FAKE["calls"] if c[0] == "nmcli" and verb in c[:5]]


def nm_rechecks(ks):
    """How often the daemon asked NetworkManager to re-test the Internet (it
    asks from a thread of its own: wait for that first)."""
    if ks.nm_check is not None:
        ks.nm_check.join(5)
    return sum(c[:4] == ["nmcli", "networking", "connectivity", "check"] for c in FAKE["calls"])


def named_only(name="kiwi-home"):
    """Every nmcli call that changes a connection names the network's own."""
    return all(c[c.index("id") + 1] == name
               for c in FAKE["calls"] if c[0] == "nmcli"
               and any(v in c for v in ("modify", "up", "down")))


def on_network(**over):
    """A fresh config, a policy file and the daemon following it."""
    cfg, ks = fresh()
    net_file(**over)
    ks.load_policy()
    ks.follow_policy()
    return cfg, ks


def lan(peer):
    """The lab LAN with the peer as its router; lan0 counts as a real NIC."""
    link(peer)
    fake_physical("lan0")
    sh("ip", "route", "add", "default", "via", "10.9.0.2", "dev", "lan0")
    return peer.run("ip", "-o", "link", "show", "peer0").split("link/ether ")[1].split()[0]


def raised(fn, *a):
    """The reason a call was refused, or "" when it was not."""
    try:
        fn(*a)
        return ""
    except ValueError as e:
        return str(e) or "refused"


def resolvectl(*args):
    return ["resolvectl", *args] in FAKE["calls"]


# ---------------------------------------------------------------------------
def t_netfile():
    """The contract: what kiwi-server writes, and what is refused as a whole."""
    P = ksd.NetworkPolicy
    good = P.from_dict(POLICY)
    check("the contract's example is accepted",
          good.network == "home" and good.vpn == "kiwi-home" and good.modes == list(ksd.NET_MODES)
          and good.gateways[0]["macs"] == ["02:00:00:00:00:01", "02:00:00:00:00:02"])
    n = P.from_dict(dict(POLICY, modes=["off", "full"], default="off", dns=["2620:FE::FE"],
                         gateways=[{"name": " gw ", "ip": "10.9.0.2",
                                    "macs": ["AA-BB-CC-DD-EE-01", "aa:bb:cc:dd:ee:01"]}],
                         mesh=["10.99.0.5/255.255.0.0"], domains=["Home."]))
    check("modes come back in the contract's order", n.modes == ["full", "off"], str(n.modes))
    check("MACs are normalised and de-duplicated", n.gateways[0]["macs"] == ["aa:bb:cc:dd:ee:01"]
          and n.gateways[0]["name"] == "gw")
    check("a netmask becomes CIDR, a domain loses its dot and its capitals",
          n.mesh == ["10.99.0.0/16"] and n.domains == ["home"] and n.dns == ["2620:fe::fe"])
    gw = POLICY["gateways"][0]
    nolock = {k: v for k, v in POLICY.items() if k != "locked"}
    for label, d in (
            ("version 2", dict(POLICY, version=2)), ("version as text", dict(POLICY, version="1")),
            ("version true", dict(POLICY, version=True)), ("no modes", dict(POLICY, modes=[])),
            ("an unknown mode", dict(POLICY, modes=["full", "everything"])),
            # the words of the first draft were never released
            ("the old word vpn", dict(POLICY, modes=["vpn", "off"], default="vpn")),
            ("the old word split", dict(POLICY, modes=["full", "split"])),
            ("the old word dns", dict(POLICY, modes=["full", "dns"])),
            ("an old word as the default", dict(POLICY, default="vpn")),
            ("a mode twice", dict(POLICY, modes=["full", "full"])),
            ("a default that is not a mode", dict(POLICY, modes=["full", "off"], default="network")),
            ("locked as text", dict(POLICY, locked="false")), ("locked as 0", dict(POLICY, locked=0)),
            ("locked missing", nolock),
            ("a connection name that reads as an option", dict(POLICY, vpn="--help")),
            ("a connection name with a newline", dict(POLICY, vpn="kiwi\nhome")),
            ("no connection name", dict(POLICY, vpn="")),
            ("a network name with markup", dict(POLICY, network="<b>home</b>")),
            ("a network name with a newline", dict(POLICY, network="ho\nme")),
            ("a network name too long", dict(POLICY, network="x" * 65)),
            ("a gateway without MACs", dict(POLICY, gateways=[dict(gw, macs=[])])),
            ("a gateway with a short MAC", dict(POLICY, gateways=[dict(gw, macs=["aa:bb"])])),
            ("a gateway address with nft in it", dict(POLICY, gateways=[dict(gw, ip="10.9.0.2; accept")])),
            ("a scoped gateway address", dict(POLICY, gateways=[dict(gw, ip="fe80::1%eth0")])),
            ("a gateway that is not an object", dict(POLICY, gateways=["10.9.0.2"])),
            ("a resolver with nft in it", dict(POLICY, dns=["10.99.0.1 accept"])),
            ("a resolver by name", dict(POLICY, dns=["dns.home"])),
            ("a list given as text", dict(POLICY, dns="10.99.0.1")),
            ("a mesh that is not a network", dict(POLICY, mesh=["home"])),
            ("a mesh of the whole Internet", dict(POLICY, mesh=["0.0.0.0/0"])),
            ("a scoped mesh", dict(POLICY, mesh=["fe80::/64%eth0"])),
            ("a domain with a tilde", dict(POLICY, domains=["~home"])),
            ("the root domain", dict(POLICY, domains=["."])),
            ("a domain with a space", dict(POLICY, domains=["ho me"])),
            ("own in a file: it is the person's, not the network's", dict(POLICY, modes=["full", "own"])),
            ("own as the default", dict(POLICY, default="own"))):
        why = raised(P.from_dict, d)
        check(f"refuses {label}", bool(why), "accepted")
    for label, raw in (("an array", b"[]"), ("broken JSON", b'{"version": 1,'),
                       ("deep nesting", b"[" * 100000), ("256 KiB and more", b" " * 270000),
                       ("not UTF-8", b'{"network": "\xff"}')):
        check(f"refuses {label}", bool(raised(P.parse, raw)))
    check("a refusal names the field",
          "gateways" in raised(P.from_dict, dict(POLICY, gateways=[dict(gw, ip="x")])))
    check("...and an old mode word is named too", "'split'" in raised(
        P.from_dict, dict(POLICY, modes=["full", "split"])))

    # the file itself
    cfg, ks = fresh()
    check("no file: no policy, no error", ksd.read_network(cfg) == (None, "", ""))
    net_file()
    pol, err, digest = ksd.read_network(cfg)
    check("a root-owned 0644 file is read", pol is not None and not err and len(digest) == 64, err)
    net_file(mode=0o666)
    check("a file others can write is refused", "other than root" in ksd.read_network(cfg)[1])
    net_gone()
    os.symlink(ksd.CONFIG_JSON, ksd.NETWORK_JSON)
    check("a symlink is refused", "symbolic link" in ksd.read_network(cfg)[1])
    net_gone()
    os.mkdir(ksd.NETWORK_JSON)
    check("a directory is refused", "regular file" in ksd.read_network(cfg)[1])
    net_gone()
    net_file()
    ks.load_policy()
    check("the last good policy is remembered in the config",
          ksd.Config()["network"].get("policy", {}).get("network") == "home")


def t_netabsent():
    """Without network.json nothing changes: the behaviour before this feature."""
    cfg, ks = fresh()
    ks.load_policy()
    check("no file: no policy, no error, no network in the status",
          ks.policy is None and ks.policy_error == "" and ks.status["network"] == ""
          and ks.status["network_mode"] == "")
    why = raised(ks.request_mode, "full")
    check("...a mode cannot be picked, and the reason says why", "not on a Kiwi network" in why, why)
    check("...no setting is refused", all(ks.refuse_setting(k, "0.0.0.0/0") == ""
                                         for k in ksd.SETTABLE))
    FAKE["calls"].clear()
    ks.arm()
    check("...arming is the kill switch it always was",
          ks.status["state"] == "blocking" and ks.status["mode"] == "full"
          and "ks-drop-out" in chain("output") and "mesh off" not in chain("output"),
          str(ks.status))
    check("...and NetworkManager is only asked, never told",
          not nm("modify") and not nm("up") and not nm("down"), str(FAKE["calls"]))
    ks.disarm()
    check("...disarming leaves nothing", "kiwi_ks" not in tables() and ks.status["state"] == "off")
    check("...the boot unit does nothing while disarmed",
          ksd.restore_only() == 0 and "kiwi_ks" not in tables())

    # a network that comes and goes again
    net_world()
    net_file()
    ks.load_policy()
    ks.follow_policy()
    check("a file appears: the network decides", ks.status["network"] == "home"
          and ks.status["network_mode"] == "full" and cfg["armed"])
    ks.request_mode("network")
    ks.request_mode("full")
    net_gone()
    check("the file goes: noticed, and the pick made for it forgotten "
          "(a network joined later starts at its own default)",
          ks.load_policy() and ks.policy is None and ksd.Config()["network_mode"] == "")
    ks.follow_policy()
    check("...the person's own settings apply again, still armed (fail-closed)",
          ks.status["network"] == "" and cfg["armed"] and ks.status["mode"] == "full"
          and ks.status["state"] == "blocking" and cfg["network"] == {}
          and "kiwi-home" not in open(ksd.RUNTIME_RULESET).read(), str(ks.status))
    check("...and nothing is refused any more", ks.refuse_setting("vpn", "x") == "")


def t_netfull():
    peer = Peer()
    try:
        lan(peer)
        net_world()
        cfg, ks = on_network()
        st = ks.status
        check("full: armed by the network, blocking while kiwi-home is down",
              cfg["armed"] and st["state"] == "blocking" and "waiting for kiwi-home" in st["detail"]
              and st["network_mode"] == "full" and st["mode"] == "full", str(st))
        got = probe(peer, [("endpoint", socket.AF_INET, "10.9.0.2")])
        check("...the network's server is reachable for the handshake", "endpoint" in got, str(got))
        got = probe(peer, [("leak", socket.AF_INET, "203.0.113.9")])
        check("...and nothing else leaves", not got, str(got))
        check("...a gateway answering from an unlisted MAC is not trusted",
              st["node"] == "" and any("MAC does not" in line for line in LOG))
        p = NM["kiwi-home"]
        check("...kiwi-home is set for a full tunnel: default route, ~home, the mesh route",
              p["ipv4.never-default"] == "no" and p["connection.autoconnect"] == "yes"
              and p["ipv4.dns-search"] == "~home" and "10.99.0.0/16" in p["ipv4.routes"], str(p))
        check("...and asked to come up", len(nm("up")) == 1, str(nm("up")))
        check("...that connection and no other", named_only() and NM["other-vpn"]["ipv4.never-default"] == "yes")
        mods, ups = len(nm("modify")), len(nm("up"))
        for _ in range(3):
            ks.sync()
        check("an unchanged world changes nothing on the connection",
              len(nm("modify")) == mods and len(nm("up")) == ups)
        from gi.repository import GLib
        if ks.conn._retry:                              # the syncs above set one, 30 s out
            GLib.source_remove(ks.conn._retry)
            ks.conn._retry = 0
        ks.conn.UP_EVERY = 2
        ks.conn._asked_up = time.monotonic()            # just asked: too soon to ask again
        ks.sync()
        soon = len(nm("up"))
        loop = GLib.MainLoop()
        GLib.timeout_add(4500, loop.quit)
        loop.run()
        check("a connection still down is asked for again by itself once the wait is over "
              "(no event has to come along)", soon == ups and len(nm("up")) == ups + 1,
              f"{ups} {soon} {len(nm('up'))}")

        # the saved configuration cannot be read; the network's file can
        tunnel_up(default=True)
        ks.sync()
        want = ks.status["state"]
        for suffix in ("", ".bak"):
            with open(ksd.CONFIG_JSON + suffix, "w") as fh:
                fh.write("")
        c2 = ksd.Config()
        ks2 = ksd.KillSwitch(c2, None)
        ks2.load_policy()
        ks2.follow_policy()
        check("the saved configuration cannot be read, the network's file is in force: the status says what is so",
              c2.unreadable and want == "protected" and ks2.status["state"] == want
              and "could not be read" not in ks2.status["detail"], f"{want} {ks2.status}")
        tunnel_down()

        tunnel_up(default=True)
        FAKE["calls"].clear()
        ks.sync()
        st = ks.status
        check("full: kiwi-home up — protected via it",
              st["state"] == "protected" and st["exit_iface"] == "kiwi-home", str(st))
        check("...every name goes to the network's resolver, inside the tunnel",
              resolvectl("dns", "kiwi-home", "10.99.0.1")
              and resolvectl("domain", "kiwi-home", "~.", "~home")
              and resolvectl("default-route", "lan0", "no") and st["dns_path"] == "network")
        svc = ksd.Service.__new__(ksd.Service)
        svc.cfg, svc.ks, svc.conn = cfg, ks, None
        svc._fp, svc._last_sync = Net.fingerprint(), time.monotonic()
        RESOLVED["kiwi-home"] = ["~home"]           # NetworkManager pushed its own view
        FAKE["calls"].clear()
        svc._reconcile()
        check("NetworkManager pushing its own DNS over ours is noticed on the next tick "
              "and undone (seen on the test box after a re-activation)",
              resolvectl("domain", "kiwi-home", "~.", "~home")
              and any("lost our DNS" in line for line in LOG), str(FAKE["calls"]))
        FAKE["calls"].clear()
        svc._reconcile()
        check("...and an intact one costs one question and changes nothing",
              FAKE["calls"] == [["resolvectl", "domain", "kiwi-home"]], str(FAKE["calls"]))
        check("...and that resolver needs no rule of its own", '"resolver"' not in chain("output"))
        check("...the status shows the network's policy",
              st["network"] == "home" and st["network_modes"] == "full network off"
              and st["network_locked"] is False and st["network_dns"] == "10.99.0.1"
              and st["network_mesh"] == "10.99.0.0/16" and st["network_domains"] == "home"
              and st["network_gateways"] == "home gateway 10.9.0.2" and st["vpn"] == "kiwi-home")
        check("...and the person's own settings are not refused: they are `own`'s",
              all(ks.refuse_setting(k, "x") == "" for k in ksd.NET_DECIDES))
        ksd.nft_drop_tables()
        ks.sync()
        check("a ruleset removed behind its back is put back", "kiwi_ks" in tables()
              and ks.status["state"] == "protected")

        # The test box: the server stopped answering, the interface stayed up,
        # and the status read "protected" for 18 minutes while nothing got through.
        FAKE["wg"]["kiwi-home"] = [("PEER=", "0", "25")]
        FAKE["calls"].clear()
        ks.sync()
        st = ks.status
        check("full: kiwi-home up without a WireGuard session — still protected, and the status "
              "says nothing gets through",
              st["state"] == "protected" and "no WireGuard session" in st["detail"]
              and "nothing gets through" in st["detail"], st["detail"])
        check("...the reconcile loop watches that session",
              ks.watch_exit[:2] == ("kiwi-home", True), str(ks.watch_exit))
        check("...and a tunnel that stays protected is no reason to re-test the Internet",
              nm_rechecks(ks) == 0, str(FAKE["calls"]))
        check("...a session still missing re-syncs nothing", not svc._tunnel_changed())
        FAKE["wg"]["kiwi-home"] = [("PEER=", str(int(time.time())), "25")]
        check("...a session that comes back is noticed on the next tick", svc._tunnel_changed())
        ks.sync()
        check("...and the note is gone", ks.status["state"] == "protected"
              and "no WireGuard session" not in ks.status["detail"], ks.status["detail"])
        del FAKE["wg"]["kiwi-home"]
        ks.sync()
        check("a tunnel that is not WireGuard (wg cannot read it) is not watched",
              ks.watch_exit == ("", False, "") and "no WireGuard session" not in ks.status["detail"],
              str(ks.watch_exit))
        FAKE["calls"].clear()
        ks.disarm()
        check("disarmed: NetworkManager is asked once to re-test the Internet — the card is let "
              "out again, and the penalty for the tests we dropped would last up to five minutes",
              nm_rechecks(ks) == 1, str(FAKE["calls"]))
    finally:
        peer.close()


# A version 2 network: two masters, each with its own connection, ranges,
# resolvers and domains (docs/network.md, "Version 2"); the lab gateway as its
# gateway, with the agent's check on 10.9.0.2:443.
POLICY2 = {"version": 2, "network": "home2", "modes": ["full", "network", "off"],
           "default": "full", "locked": False,
           "gateways": [{"name": "home gateway", "ip": "10.9.0.2",
                         "macs": ["02:00:00:00:00:01"], "check": ["10.9.0.2:443"]}],
           "masters": [
               {"name": "a", "vpn": "kiwi-a", "mesh": ["10.99.0.0/16"],
                "dns": ["10.99.0.1"], "domains": ["home"]},
               {"name": "b", "vpn": "kiwi-b", "mesh": ["10.98.0.0/16"],
                "dns": ["10.98.0.1"], "domains": ["b.home"]}]}
ACTIVE7 = "/org/freedesktop/NetworkManager/ActiveConnection/7"
NM_RUN = "4f1c2d3e5a6b7c8d9e0f1a2b3c4d5e6f"      # systemd's InvocationID of NetworkManager


def v2_world():
    FAKE["calls"].clear()
    FAKE["all"] = ["kiwi-a:wireguard", "kiwi-b:wireguard"]
    FAKE["show"] = {("wireguard.peers", "kiwi-a"):
                    "wireguard.peers:KA= allowed-ips=0.0.0.0/0 endpoint=10.9.0.2:51820",
                    ("wireguard.peers", "kiwi-b"):
                    "wireguard.peers:KB= allowed-ips=0.0.0.0/0 endpoint=10.9.0.2:51821"}
    FAKE["active"] = []
    for name, addr in (("kiwi-a", "10.99.0.7/16"), ("kiwi-b", "10.98.0.7/16")):
        sh("ip", "link", "add", name, "type", "wireguard")
        sh("ip", "addr", "add", addr, "dev", name)
        sh("ip", "link", "set", name, "up")
        FAKE["active"].append(f"{name}:wireguard:{name}")
        FAKE["show"][("IP4.ADDRESS,IP6.ADDRESS,IP4.GATEWAY", name)] = f"IP4.ADDRESS[1]:{addr}"


def v2_route(dev):
    """The agent's switch: everything through `dev` (OpenVPN's def1 shape),
    or through the LAN again with dev=""."""
    for half in ("0.0.0.0/1", "128.0.0.0/1"):
        sh("ip", "route", "del", half)
        if dev:
            sh("ip", "route", "add", half, "dev", dev)


def t_netv2():
    pol = ksd.NetworkPolicy.from_dict(POLICY2)
    check("version 2: two masters parse; version 1's single fields say the whole network",
          pol.version == 2 and [m["name"] for m in pol.masters] == ["a", "b"]
          and pol.prefer == "a" and pol.vpn == "kiwi-a" and pol.verified is None
          and pol.mesh == ["10.99.0.0/16", "10.98.0.0/16"] and pol.domains == ["home", "b.home"]
          and pol.gateways[0]["check"] == ["10.9.0.2:443"])
    again = ksd.NetworkPolicy.from_dict(pol.to_dict())
    check("...and survive being kept as the last good policy", again.to_dict() == pol.to_dict())
    A, B = POLICY2["masters"]
    bad = {
        "missing masters": {k: v for k, v in POLICY2.items() if k != "masters"},
        "is not inside its mesh": dict(POLICY2, masters=[dict(A, dns=["10.98.0.1"]), B]),
        "both claim": dict(POLICY2, masters=[A, dict(B, mesh=["10.99.128.0/17"],
                                                     dns=["10.99.128.1"])]),
        "a connection is listed twice": dict(POLICY2, masters=[A, dict(B, vpn="kiwi-a")]),
        "a domain belongs to two masters": dict(POLICY2, masters=[A, dict(B, domains=["home"])]),
        "is not one of the masters": dict(POLICY2, prefer="c"),
        "is not one of the gateways": dict(POLICY2, verified={"gateway": "x", "device": "lan0",
                                                             "activation": ACTIVE7}),
        "is not a NetworkManager active connection": dict(POLICY2, verified={
            "gateway": "home gateway", "device": "lan0", "activation": "/tmp/x"}),
        "is not NetworkManager's systemd invocation ID": dict(POLICY2, verified={
            "gateway": "home gateway", "device": "lan0", "activation": ACTIVE7}),
        "is not address:port": dict(POLICY2, gateways=[dict(POLICY2["gateways"][0],
                                                            check=["gw.home:443"])]),
        "more than 8": dict(POLICY2, masters=[dict(A, name=f"m{i}", vpn=f"c{i}",
                                                   mesh=[f"10.{i}.0.0/16"], dns=[], domains=[])
                                              for i in range(9)]),
        "at least one network": dict(POLICY2, masters=[dict(A, mesh=[], dns=[]), B]),
    }
    for why, d in bad.items():
        check(f"version 2 refused: {why}", why in raised(ksd.NetworkPolicy.from_dict, d),
              raised(ksd.NetworkPolicy.from_dict, d))

    # a network of many sites (docs/network-masters.md, "Limits")
    def big(gws, ranges):
        return dict(POLICY2, gateways=[
            {"name": f"site {i}", "ip": f"10.{i // 250}.{i % 250}.1",
             "macs": [f"02:00:00:{i // 256:02x}:{i % 256:02x}:{k:02x}" for k in range(16)],
             "check": ["10.9.0.2:443"]} for i in range(gws)],
            masters=[dict(m, mesh=m["mesh"] + [f"172.{16 + k}.{i}.0/24" for i in range(ranges - 1)])
                     for k, m in enumerate(POLICY2["masters"])])
    raw = json.dumps(big(256, 64), indent=2).encode()
    t0 = time.monotonic()
    pol = ksd.NetworkPolicy.from_dict(json.loads(raw))
    dt = time.monotonic() - t0
    check("256 gateways with 16 MACs, and 64 ranges for each master, fit into one file",
          len(pol.gateways) == 256 and len(pol.mesh) == 128 and len(raw) < ksd.NETWORK_MAX_BYTES
          and dt < 1, f"{len(raw)} bytes, {dt:.2f}s")
    for g, n in ((257, 64), (256, 65)):
        why = raised(ksd.NetworkPolicy.from_dict, big(g, n))
        check(f"...{g} gateways and {n} ranges do not", "more than" in why, why)

    peer = Peer()
    try:
        real = lan(peer)
        v2_world()
        v2_route("kiwi-a")
        cfg, ks = fresh()
        net_file(d=dict(POLICY2, gateways=[dict(POLICY2["gateways"][0], macs=[real])]))
        ks.load_policy()
        ks.follow_policy()
        st, out = ks.status, chain("output")
        check("full: both masters up, the agent routes through a — protected via kiwi-a",
              cfg["armed"] and st["state"] == "protected" and st["exit_iface"] == "kiwi-a"
              and st["network_exit"] == "a" and st["network_vpn"] == "kiwi-a"
              and st["network_version"] == 2 and st["conflicts"] == "", str(st))
        check("...the status names both masters",
              st["network_masters"] == "a kiwi-a 10.99.0.0/16, b kiwi-b 10.98.0.0/16",
              st["network_masters"])
        exit_rule = [ln.strip() for ln in out.splitlines() if 'comment "exit"' in ln]
        check("...both tunnels are exits: a switch between them needs no other rules",
              len(exit_rule) == 1 and '"kiwi-a"' in exit_rule[0] and '"kiwi-b"' in exit_rule[0],
              str(exit_rule))
        got = probe(peer, [("ep-a", socket.AF_INET, "10.9.0.2")], port=51820) | \
            probe(peer, [("ep-b", socket.AF_INET, "10.9.0.2"),
                         ("leak", socket.AF_INET, "203.0.113.9")], port=51821)
        check("...both masters' servers can be reached for their handshakes, nothing else",
              got == {"ep-a", "ep-b"}, str(got))
        check("...every name to a's resolver on its link, b's domain to b's resolver on b's",
              resolvectl("dns", "kiwi-a", "10.99.0.1") and resolvectl("domain", "kiwi-a", "~.", "~home")
              and resolvectl("dns", "kiwi-b", "10.98.0.1") and resolvectl("domain", "kiwi-b", "~b.home")
              and resolvectl("default-route", "kiwi-b", "no"), str(FAKE["calls"]))
        check("...and no connection is changed: version 2's are the agent's",
              not nm("modify") and not nm("up") and not nm("down"))

        FAKE["calls"].clear()
        v2_route("kiwi-b")
        ks.sync()
        st, out2 = ks.status, chain("output")
        check("the agent switches to b: protected via kiwi-b",
              st["state"] == "protected" and st["exit_iface"] == "kiwi-b"
              and st["network_exit"] == "b" and st["network_vpn"] == "kiwi-b", str(st))
        check("...with the same exit rule as before",
              [ln.strip() for ln in out2.splitlines() if 'comment "exit"' in ln] == exit_rule)
        check("...every name now to b's resolver, and a keeps only its own domain (no ~.)",
              resolvectl("domain", "kiwi-b", "~.", "~b.home") and resolvectl("dns", "kiwi-b", "10.98.0.1")
              and resolvectl("domain", "kiwi-a", "~home") and resolvectl("dns", "kiwi-a", "10.99.0.1")
              and resolvectl("default-route", "kiwi-a", "no"), str(FAKE["calls"]))
        check("...and still no connection changed", not nm("modify") and not nm("up") and not nm("down"))

        # home: the lab gateway with its real MAC — not trusted on that alone
        v2_route("")
        ks.sync()
        st, out = ks.status, chain("output")
        check("on the gateway's LAN without the agent's check: not trusted",
              st["state"] != "trusted-node" and st["node"] == "", str(st))
        check("...only the agent's check may go there: root, lan0, 10.9.0.2 tcp 443",
              'meta skuid 0 oifname "lan0" ip daddr 10.9.0.2 tcp dport 443 accept' in out, out)
        check("...and the status says why: not checked", st["network_gateway"] == "not checked",
              st["network_gateway"])
        states = json.loads(st["network_master_states"])
        check("...each master's state for the agent (up: wg cannot read the fakes)",
              states == [{"name": "a", "vpn": "kiwi-a", "state": "up"},
                         {"name": "b", "vpn": "kiwi-b", "state": "up"}], str(states))
        svc = ksd.Service.__new__(ksd.Service)
        svc.cfg, svc.ks, svc.conn = cfg, ks, None
        check("...an unchanged state re-syncs nothing", not svc._tunnel_changed())
        FAKE["wg"]["kiwi-b"] = [("KB=", "0", "25")]
        check("...b losing its session is noticed on the next tick", svc._tunnel_changed())
        ks.sync()
        check("...and said", json.loads(ks.status["network_master_states"])[1]["state"] == "no session",
              ks.status["network_master_states"])
        FAKE["wg"]["kiwi-b"] = [("KB=", str(int(time.time())), "25")]
        ks.sync()
        check("...and its session back", json.loads(ks.status["network_master_states"])[1]["state"]
              == "session", ks.status["network_master_states"])
        del FAKE["wg"]["kiwi-b"]
        ks.sync()
        got = probe(peer, [("leak", socket.AF_INET, "203.0.113.9"), ("lan", socket.AF_INET, "10.9.0.2")],
                    port=5353)
        check("...and nothing else leaves on the LAN", not got, str(got))

        FAKE["show"][("GENERAL.CON-PATH", "lan0")] = f"GENERAL.CON-PATH:{ACTIVE7}"
        FAKE["nm_invocation"] = NM_RUN
        here = {"gateway": "home gateway", "device": "lan0", "activation": ACTIVE7,
                "nm_invocation": NM_RUN}
        net_file(d=dict(POLICY2, gateways=[dict(POLICY2["gateways"][0], macs=[real])],
                        verified=here))
        ks.load_policy()
        ks.sync()
        st, out = ks.status, chain("output")
        check("the agent checked lan0 in this activation: the gateway stands in",
              st["state"] == "trusted-node" and st["node"] == "home gateway"
              and st["exit_iface"] == "lan0" and st["network_exit"] == "home gateway", str(st))
        check("...and the check hole is gone", "gateway check" not in out, out)
        check("...the status says trusted", st["network_gateway"] == "trusted", st["network_gateway"])
        # the same activation, another LAN: NetworkManager keeps it when the
        # cable is out for a few seconds only
        def record(**kw):
            net_file(d=dict(POLICY2, gateways=[dict(POLICY2["gateways"][0], macs=[real])],
                            verified=dict(here, **kw)))
            ks.load_policy()
            ks.sync()
            return ks.status["network_gateway"]

        def replug():
            peer.run("ip", "link", "set", "peer0", "down")
            time.sleep(0.3)
            peer.run("ip", "link", "set", "peer0", "up")
            time.sleep(0.3)
            sh("ip", "route", "replace", "default", "via", "10.9.0.2", "dev", "lan0")
            ks.sync()
            return ks.status["network_gateway"]

        lost = "lan0 lost its link since the check"
        n = Net.link_losses("lan0")
        check("the kernel counts lost links", type(n) is int and Net.link_losses("nope") is None, str(n))
        check("a record with that count: trusted", record(link_losses=n) == "trusted")
        got = replug()
        check("...the cable out and in, in the same activation: no longer", got == lost
              and ks.status["state"] != "trusted-node" and Net.link_losses("lan0") == n + 1, got)
        check("...the agent may check again", "gateway check" in chain("output"))
        check("...checked again: trusted", record(link_losses=n + 1) == "trusted")
        check("a record without the count holds for the link this activation was first seen on",
              record() == lost, ks.status["network_gateway"])
        ks._link_seen = {}
        check("...and no longer than that", record() == "trusted" and replug() == lost,
              ks.status["network_gateway"])
        for v in (-1, "3", True, 1.5, None):
            net_file(d=dict(POLICY2, verified=dict(here, link_losses=v)))
            ks.load_policy()
            check(f"...{v!r} is not a count: the file is refused", "is not a count" in str(ks.policy_error),
                  str(ks.policy_error))
        ks._link_seen = {}
        check("...and a good file again", record(link_losses=Net.link_losses("lan0")) == "trusted")
        FAKE["nm_invocation"] = "feedfacefeedfacefeedfacefeedface"
        ks.sync()
        st = ks.status
        check("NetworkManager restarted (or a reboot): the activation path repeats, the record "
              "does not count", st["state"] != "trusted-node"
              and st["network_gateway"] == "checked before NetworkManager last started", str(st))
        FAKE["nm_invocation"] = ""
        ks.sync()
        check("...nor when the run cannot be read", ks.status["state"] != "trusted-node")
        FAKE["nm_invocation"] = NM_RUN
        ks.sync()
        check("...the same run again: trusted again", ks.status["state"] == "trusted-node")
        check("...both masters still carry their ranges beside it",
              '"kiwi-a"' in out and '"kiwi-b"' in out)

        FAKE["show"][("GENERAL.CON-PATH", "lan0")] = \
            "GENERAL.CON-PATH:/org/freedesktop/NetworkManager/ActiveConnection/8"
        ks.sync()
        st, out = ks.status, chain("output")
        check("a replug or a resume (a new activation): trust ends before the agent writes",
              st["state"] != "trusted-node" and "gateway check" in out
              and st["network_gateway"] == "lan0 was connected again since the check", str(st))
        got = probe(peer, [("leak", socket.AF_INET, "203.0.113.9")])
        check("...and nothing leaves on the LAN meanwhile", not got, str(got))

        net_file(d=dict(POLICY2, gateways=[dict(POLICY2["gateways"][0], macs=[real])],
                        verified=dict(here, device="lan1")))
        FAKE["show"][("GENERAL.CON-PATH", "lan1")] = f"GENERAL.CON-PATH:{ACTIVE7}"
        sh("ip", "link", "add", "lan1", "type", "dummy")
        ks.load_policy()
        ks.sync()
        sh("ip", "link", "del", "lan1")
        check("checked on another card: not trusted on this one",
              ks.status["state"] != "trusted-node"
              and ks.status["network_gateway"] == "home gateway does not answer on lan1",
              str(ks.status))

        v2_route("kiwi-a")
        ks.request_mode("network")
        st, out = ks.status, chain("output")
        check("network mode: both masters' ranges only through the network",
              st["state"] == "dns-only"
              and 'ip daddr 10.99.0.0/16 oifname != { "kiwi-a", "kiwi-b" } counter' in out
              and 'ip daddr 10.98.0.0/16 oifname != { "kiwi-a", "kiwi-b" } counter' in out, out)
        check("...and both masters' resolvers allowed, for their own names",
              "ip daddr 10.99.0.1 udp dport 53 accept" in out and "ip daddr 10.98.0.1 udp dport 53 accept" in out,
              out)

        net_file(d=dict(POLICY2, locked=True, gateways=[dict(POLICY2["gateways"][0], macs=[real])]))
        ks.load_policy()
        ks.follow_policy()
        check("locked: either master's connection may be armed",
              raised(ks.arm_network, "kiwi-b") == "", raised(ks.arm_network, "kiwi-b"))
        check("...and no other", "protects kiwi-a and kiwi-b" in raised(ks.arm_network, "other"))
        net_gone()
        ks.load_policy()
        ks.follow_policy()
        ks.disarm()
    finally:
        for name in ("kiwi-a", "kiwi-b"):
            sh("ip", "link", "del", name)
        peer.close()


def t_netv2dns():
    """Masters without `domains`, as kiwi-server's agent writes them: both
    connections name the network's domains themselves. Measured on a test
    desktop: with the second master away, no internal name was found."""
    search = "ipv4.dns-search,ipv6.dns-search,IP4.DOMAIN,IP6.DOMAIN"
    live = "IP4.SEARCHES,IP6.SEARCHES,IP4.DOMAIN,IP6.DOMAIN"
    pushed = ["~.", "~internal", "~home"]       # what NetworkManager gives each link

    def world():
        v2_world()
        for c in ("kiwi-a", "kiwi-b"):
            FAKE["show"][(search, c)] = "ipv4.dns-search:~.,~internal,~home\nipv6.dns-search:"
            FAKE["show"][(live, c)] = "\n".join(
                f"IP4.SEARCHES[{i}]:{d}" for i, d in enumerate(pushed, 1)) + \
                "\nIP4.DOMAIN[1]:fromdhcp.test"
            FAKE["show"][("IP4.DNS,IP6.DNS", c)] = \
                "IP4.DNS[1]:" + {"kiwi-a": "10.99.0.1", "kiwi-b": "10.98.0.1"}[c]
            RESOLVED[c] = list(pushed)

    def names(c):
        return [d for d in RESOLVED.get(c, []) if d]

    A, B = (dict(m, domains=[]) for m in POLICY2["masters"])
    peer = Peer()
    try:
        real = lan(peer)
        gws = [dict(POLICY2["gateways"][0], macs=[real])]
        world()
        v2_route("kiwi-a")
        cfg, ks = fresh()
        net_file(d=dict(POLICY2, masters=[A, B], gateways=gws))
        ks.load_policy()
        ks.follow_policy()
        check("two masters without `domains`: protected via a", ks.status["state"] == "protected"
              and ks.status["network_exit"] == "a", str(ks.status))
        check("...b's link gets no names at all: an internal name does not go to b alone",
              names("kiwi-b") == [], str(RESOLVED))
        check("...a's link gets every name, and the domains its connection sets itself, so a "
              "LAN that hands out the same domain does not take them",
              names("kiwi-a") == ["~.", "~internal", "~home"], str(RESOLVED))
        check("...b's link is on the list of those to hand back", "kiwi-b" in ks.dns.served,
              str(ks.dns.served))

        svc = ksd.Service.__new__(ksd.Service)
        svc.cfg, svc.ks, svc.conn = cfg, ks, None
        svc._fp, svc._last_sync = Net.fingerprint(), time.monotonic()
        FAKE["calls"].clear()
        svc._reconcile()
        check("an intact state changes nothing on the next tick",
              not [c for c in FAKE["calls"] if c[0] == "resolvectl" and len(c) > 3], str(FAKE["calls"]))
        check("...and reverts no link", not any(c[:2] == ["resolvectl", "revert"] for c in FAKE["calls"]))
        RESOLVED["kiwi-b"] = list(pushed)
        svc._reconcile()
        check("NetworkManager giving b its domains back is noticed on the next tick and undone",
              names("kiwi-b") == [], str(RESOLVED))
        FAKE["calls"].clear()
        ks.sync()
        check("...a sync in between never hands b's link back for a moment",
              not resolvectl("revert", "kiwi-b"), str(FAKE["calls"]))

        v2_route("kiwi-b")
        ks.sync()
        check("the agent switches to b: every name to b, none to a",
              ks.status["network_exit"] == "b" and names("kiwi-a") == []
              and names("kiwi-b") == ["~.", "~internal", "~home"]
              and resolvectl("dns", "kiwi-b", "10.98.0.1"), str(RESOLVED))

        net_file(d=dict(POLICY2, masters=[dict(A, domains=["home"]), B], gateways=gws))
        ks.load_policy()
        ks.sync()
        check("the file gives `home` to a: it goes to a alone, though b's connection names it too",
              names("kiwi-a") == ["~home"] and names("kiwi-b") == ["~.", "~internal"], str(RESOLVED))
        svc._fp, svc._last_sync = Net.fingerprint(), time.monotonic()
        RESOLVED["kiwi-a"] = list(pushed)
        svc._reconcile()
        check("...and NetworkManager pushing a's own list over it is undone too",
              names("kiwi-a") == ["~home"], str(RESOLVED))

        net_file(d=dict(POLICY2, masters=[A, B], gateways=gws))
        ks.load_policy()
        ks.request_mode("network")
        check("network mode: the same, one link for every name",
              ks.status["state"] == "dns-only" and names("kiwi-a") == []
              and names("kiwi-b") == ["~.", "~internal", "~home"], str(RESOLVED))
        v2_route("")
        FAKE["wg"]["kiwi-a"] = [("KA=", "0", "25")]
        FAKE["wg"]["kiwi-b"] = [("KB=", str(int(time.time())), "25")]
        ks.sync()
        check("network mode, the preferred master has no session and the other one has: every name to that one",
              names("kiwi-a") == [] and names("kiwi-b") == ["~.", "~internal", "~home"]
              and ks.status["network_exit"] == "b", f"{ks.status} {RESOLVED}")
        FAKE["show"][("IP4.DNS,IP6.DNS", "kiwi-b")] = ""
        net_file(d=dict(POLICY2, masters=[A, dict(B, dns=[])], gateways=gws))
        ks.load_policy()
        ks.sync()
        check("...not to one with no resolver, in the file or on its connection: the preferred one stays",
              ks.status["network_exit"] == "a" and ks.status["dns_path"] != "blocked", f"{ks.status} {RESOLVED}")
        FAKE["show"][("IP4.DNS,IP6.DNS", "kiwi-b")] = "IP4.DNS[1]:10.98.0.1"
        FAKE["calls"].clear()
        ks.sync()
        check("...one with a resolver on its connection only, and no gateway: that one, asked in its tunnel",
              ks.status["network_exit"] == "b" and ks.status["dns_path"] == "network"
              and resolvectl("dns", "kiwi-b", "10.98.0.1"), f"{ks.status} {FAKE['calls']}")
        net_file(d=dict(POLICY2, masters=[A, B], gateways=gws))
        ks.load_policy()
        FAKE["wg"]["kiwi-b"] = [("KB=", "0", "25")]
        ks.sync()
        check("...neither has one: the preferred master, as before", ks.status["network_exit"] == "a"
              and names("kiwi-b") == [], f"{ks.status} {RESOLVED}")
        del FAKE["wg"]["kiwi-a"], FAKE["wg"]["kiwi-b"]
        ks.request_mode("full")

        v2_route("")
        FAKE["show"][("GENERAL.CON-PATH", "lan0")] = f"GENERAL.CON-PATH:{ACTIVE7}"
        FAKE["nm_invocation"] = NM_RUN
        FAKE["wg"]["kiwi-a"] = [("KA=", "0", "25")]
        net_file(d=dict(POLICY2, masters=[A, B], gateways=gws, verified={
            "gateway": "home gateway", "device": "lan0", "activation": ACTIVE7,
            "nm_invocation": NM_RUN}))
        ks.load_policy()
        ks.sync()
        check("at home, the masters have no session: names go through the gateway, no link of "
              "a master takes any",
              ks.status["state"] == "trusted-node" and names("kiwi-a") == []
              and names("kiwi-b") == [] and names("lan0") == ["~.", "~internal", "~home"],
              f"{ks.status} {RESOLVED}")
        # b has a session but nothing a gateway could ask for it: a's resolvers
        # through the gateway go on working, so a stays
        FAKE["wg"]["kiwi-b"] = [("KB=", str(int(time.time())), "25")]
        for conn in ("", "IP4.DNS[1]:10.98.0.1"):
            FAKE["show"][("IP4.DNS,IP6.DNS", "kiwi-b")] = conn
            net_file(d=dict(POLICY2, masters=[A, dict(B, dns=[])], gateways=gws, verified={
                "gateway": "home gateway", "device": "lan0", "activation": ACTIVE7,
                "nm_invocation": NM_RUN}))
            ks.load_policy()
            ks.sync()
            check("...b has a session, but no resolver in the file" + (" (only on its connection, which "
                  "the gateway does not ask)" if conn else "") + ": a's resolvers through the gateway",
                  ks.status["state"] == "trusted-node" and ks.status["dns_path"] == "network"
                  and names("lan0") == ["~.", "~internal", "~home"], f"{ks.status} {RESOLVED}")
        del FAKE["wg"]["kiwi-a"], FAKE["wg"]["kiwi-b"]

        net_gone()
        ks.load_policy()
        ks.follow_policy()
        ks.disarm()
        check("disarmed: both links have NetworkManager's domains again — the connection's own, "
              "not the network's",
              names("kiwi-a") == pushed and names("kiwi-b") == pushed
              and not ks.dns.served and not ks.dns.touched, str(RESOLVED))
        FAKE["show"][(live, "lan0")] = "IP4.DOMAIN[1]:fritz.box"
        check("a link without its own domains: what the network handed out",
              Net.device_domains("lan0") == ["fritz.box"], str(Net.device_domains("lan0")))
    finally:
        for name in ("kiwi-a", "kiwi-b"):
            sh("ip", "link", "del", name)
        peer.close()


def t_nexthop():
    """A trusted gateway lets out what goes to that gateway, not the whole card
    (scan of 2026-12-20). The peer is the gateway, a second router and the
    attacker at once: 10.9.0.66 is somebody else on the LAN."""
    peer = Peer()
    box = None
    try:
        real = lan(peer)
        for a in ("10.9.0.66/24", "198.51.100.1/32", "192.0.2.77/32", "10.99.0.5/32"):
            peer.run("ip", "addr", "add", a, "dev", "peer0")
        peer.run("ip", "link", "add", "other0", "link", "peer0", "type", "macvlan", "mode", "bridge")
        peer.run("ip", "link", "set", "other0", "up")
        for a, d in (("fd00:9::66/64", "other0"), ("fe80::66/64", "other0"), ("fe80::2/64", "peer0"),
                     ("2001:db8::1/128", "peer0"), ("2001:db8:66::1/128", "peer0")):
            peer.run("ip", "-6", "addr", "add", a, "dev", d, "nodad")
        peer.run("ip", "-6", "route", "add", "default", "via", "fd00:9::1", "dev", "peer0")
        FAKE["active"], FAKE["all"], FAKE["show"] = [], [], {}
        cfg, ks = fresh(nodes=[{"name": "m1", "ip": "10.9.0.2", "mac": real, "dns": "10.9.0.2"}],
                        trusted_node="m1")
        # a more specific route, a range claimed to be on-link, an IPv6 router:
        # what a DHCP server, a redirect or a router advertisement can do
        sh("ip", "route", "add", "198.51.100.0/24", "via", "10.9.0.66", "dev", "lan0")
        sh("ip", "route", "add", "192.0.2.64/26", "dev", "lan0")
        sh("ip", "-6", "route", "add", "default", "via", "fe80::66", "dev", "lan0")
        targets = [("internet", socket.AF_INET, "203.0.113.9"),
                   ("lan-device", socket.AF_INET, "10.9.0.66"),
                   ("other-hop", socket.AF_INET, "198.51.100.1"),
                   ("on-link", socket.AF_INET, "192.0.2.77"),
                   ("ipv6", socket.AF_INET6, "2001:db8::1")]
        got = probe(peer, targets)
        check("(the LAN itself delivers all five without the kill switch)",
              got == {t[0] for t in targets}, str(got))
        ks.arm()
        check("trusted node: recognised", ks.status["state"] == "trusted-node", str(ks.status))
        got = probe(peer, targets)
        check("...the Internet through it, and devices on its LAN", {"internet", "lan-device"} <= got,
              str(got))
        check("...nothing through another router on the same card", "other-hop" not in got, str(got))
        check("...nor to a range somebody claims is on this LAN", "on-link" not in got, str(got))
        check("...no IPv6 through a router that was never recognised", "ipv6" not in got, str(got))
        t0 = time.monotonic()
        why = ""
        try:
            socket.create_connection(("2001:db8::1", 443), timeout=4).close()
        except OSError as e:
            why = type(e).__name__ + str(e)
        check("...and a program is told so at once, instead of waiting for IPv6",
              why and time.monotonic() - t0 < 0.5, f"{why} {time.monotonic() - t0:.1f}s")
        # the same with a tunnel that carries no IPv6, on a LAN that does
        ksd.nft_apply(ks.fw.full(mkev(exit="wg9"), cfg.settings(), []))
        t0 = time.monotonic()
        try:
            socket.create_connection(("2001:db8::1", 443), timeout=4).close()
        except OSError:
            pass
        check("...with a VPN as the exit as well", time.monotonic() - t0 < 0.5
              and "ipv6" not in probe(peer, targets), f"{time.monotonic() - t0:.1f}s")
        ks._loaded = None
        ks.sync()

        # the gateway itself as the IPv6 router: the same MAC, so the same machine
        sh("ip", "-6", "route", "replace", "default", "via", "fe80::2", "dev", "lan0")
        sh("ip", "-6", "route", "add", "2001:db8:66::/48", "via", "fe80::66", "dev", "lan0")
        check("the gateway announces IPv6 too: noticed", Net.fingerprint() != ks._fp
              if hasattr(ks, "_fp") else True)
        ks.sync()
        six = [("six", socket.AF_INET6, "2001:db8::1"), ("six-other", socket.AF_INET6, "2001:db8:66::1"),
               ("six-lan", socket.AF_INET6, "fd00:9::66")]
        got = probe(peer, six)
        check("...IPv6 goes through it, and to devices on its LAN", {"six", "six-lan"} <= got, f"{got} {LOG[-3:]}")
        check("...not through another IPv6 router beside it", "six-other" not in got, str(got))
        before = Net.fingerprint()
        sh("ip", "-6", "neigh", "replace", "fe80::2", "lladdr", "02:de:ad:00:00:01", "dev", "lan0",
           "nud", "permanent")
        check("...its address moving to another machine is noticed at the next look",
              Net.fingerprint() != before)
        ks.sync()
        check("...and ends it", "ip6 nexthop" not in chain("output"), chain("output"))
        sh("ip", "-6", "neigh", "del", "fe80::2", "dev", "lan0")
        ks.sync()
        check("...until it is the gateway again", "rt ip6 nexthop fe80::2 accept" in chain("output")
              and "rt ip6 nexthop fe80::2 accept" in chain("forward"), chain("output"))
        cfg["nodes"] = [{"name": "m1", "ip": "10.9.0.2", "mac": "", "dns": ""}]
        ks.sync()
        check("...the same for a node saved without a MAC: the machine that has its address",
              "rt ip6 nexthop fe80::2 accept" in chain("output"), chain("output"))
        cfg["nodes"] = [{"name": "m1", "ip": "10.9.0.2", "mac": real, "dns": "10.9.0.2"}]
        sh("ip", "-6", "route", "del", "default")
        sh("ip", "-6", "route", "add", "default", "proto", "ra", "metric", "1024",
           "nexthop", "via", "fe80::66", "dev", "lan0", "nexthop", "via", "fe80::2", "dev", "lan0")
        check("...two routers in one route are told apart", Net.routers6()
              == [("fe80::66", "lan0"), ("fe80::2", "lan0")], str(Net.routers6()))
        ks.sync()
        check("...and only the gateway is let out", "nexthop fe80::2 " in chain("output")
              and "nexthop fe80::66" not in chain("output"), chain("output"))

        # an open connection must not follow a route that changes under it
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("203.0.113.9", 51820))
        s.send(b"before")
        sh("ip", "route", "add", "203.0.113.0/24", "via", "10.9.0.66", "dev", "lan0")
        got = probe(peer, [("moved", socket.AF_INET, "203.0.113.9")])
        check("...nor a destination whose route moves to another router later", not got, str(got))
        s.close()
        sh("ip", "route", "del", "203.0.113.0/24")

        # containers and VMs
        box = Peer()
        sh("ip", "link", "add", "c0", "type", "veth", "peer", "name", "c1")
        sh("ip", "link", "set", "c1", "netns", box.pid)
        sh("ip", "addr", "add", "10.50.0.1/24", "dev", "c0")
        sh("ip", "link", "set", "c0", "up")
        sh("sysctl", "-qw", "net.ipv4.ip_forward=1")
        for c in (("addr", "add", "10.50.0.2/24", "dev", "c1"), ("link", "set", "c1", "up"),
                  ("route", "add", "default", "via", "10.50.0.1")):
            box.run("ip", *c)
        peer.run("ip", "route", "add", "10.50.0.0/24", "via", "10.9.0.1")
        rx = peer.popen("python3", "-c", RECV, "3", "51820")
        time.sleep(0.6)
        for _ in range(3):
            box.run("python3", "-c", "import socket\ns=socket.socket(2,2)\n"
                    "for a in ('203.0.113.9','198.51.100.1'):\n"
                    " s.sendto(b'fwd-'+a[:3].encode(),(a,51820))")
        got = set(rx.communicate()[0].split())
        check("...the same for containers: through the gateway, not through another router",
              got == {"fwd-203"}, str(got))
        ks.disarm()

        # a network's `network` mode: its ranges through the recognised gateway only
        net_world()
        gws = [dict(POLICY["gateways"][0], macs=[real])]
        cfg, ks = on_network(default="network", gateways=gws)
        got = probe(peer, [("mesh", socket.AF_INET, "10.99.0.5")])
        check("network mode at the gateway: the mesh goes through it", got == {"mesh"},
              f"{got} {ks.status}")
        sh("ip", "route", "add", "10.99.0.0/24", "via", "10.9.0.66", "dev", "lan0")
        got = probe(peer, [("mesh", socket.AF_INET, "10.99.0.5")])
        check("...not through another router on its LAN", not got, str(got))
        got = probe(peer, [("dns", socket.AF_INET, "10.99.0.1")], port=53)
        check("...and no lookup goes there either", not got, str(got))
        sh("ip", "route", "del", "10.99.0.0/24")
        sh("ip", "addr", "add", "10.99.0.50/24", "dev", "lan0")
        ks.sync()
        got = probe(peer, [("mesh", socket.AF_INET, "10.99.0.5"), ("lan", socket.AF_INET, "10.9.0.66")])
        check("...nor to a device, when the gateway's LAN uses the mesh's range", got == {"lan"}, str(got))
        net_gone()
    finally:
        if box:
            box.close()
        peer.close()


def t_gatecut():
    """The gateway's rules go the moment the card's connection ends, long
    before the debounced look at the new LAN (2026-12-22: a router with the
    trusted gateway's address carried traffic for over a second)."""
    ended = Net.link_ended
    for line, want, what in (
            ("2: lan0: <NO-CARRIER,BROADCAST,UP> mtu 1500 state DOWN \\ link/ether 02:00", "lan0", "the cable is out"),
            ("2: lan0: <BROADCAST,MULTICAST> mtu 1500 state DOWN \\ link/ether 02:00", "lan0", "the card is off"),
            ("Deleted 2: lan0    inet 10.9.0.1/24 brd 10.9.0.255 scope global lan0", "lan0", "its address is gone"),
            ("Deleted 7: br0.5@br0: <BROADCAST,UP,LOWER_UP> mtu 1500", "br0.5", "the device is gone"),
            ("2: lan0@if3: <BROADCAST,UP,LOWER_UP> mtu 1500 state UP", "", "the link is up"),
            ("2: lan0    inet 10.9.0.1/24 scope global lan0", "", "a new address"),
            ("Deleted 2: lan0    inet6 2001:db8::5/64 scope global deprecated", "", "a temporary IPv6 address runs out"),
            ("Deleted default via 10.9.0.2 dev lan0 proto dhcp metric 20100", "", "NetworkManager changes a metric"),
            ("junk", "", "junk"), ("", "", "nothing")):
        check(f"{what}: {'ends the connection' if want else 'does not'}", ended(line) == want, ended(line))

    peer = Peer()
    mon = None
    try:
        real = lan(peer)
        peer.run("ip", "addr", "add", "10.99.0.5/32", "dev", "peer0")
        FAKE["active"], FAKE["all"], FAKE["show"] = [], [], {}
        cfg, ks = fresh(nodes=[{"name": "m1", "ip": "10.9.0.2", "mac": real, "dns": ""}],
                        trusted_node="m1")
        poked = []
        # events arrive, and nobody looks again until the test says so: what
        # leaves in between is what left during the debounce
        mon = ksd.LinkMonitor(lambda: poked.append(1), ks.link_event)
        out = [("internet", socket.AF_INET, "203.0.113.9"), ("lan", socket.AF_INET, "10.9.0.2")]

        def back(*_):
            sh("ip", "route", "replace", "default", "via", "10.9.0.2", "dev", "lan0")

        def readdress():
            sh("ip", "addr", "del", "10.9.0.1/24", "dev", "lan0")
            sh("ip", "addr", "add", "10.9.0.1/24", "dev", "lan0")
            back()

        def recable():
            peer.run("ip", "link", "set", "peer0", "down")
            time.sleep(0.3)
            peer.run("ip", "link", "set", "peer0", "up")
            time.sleep(0.3)
            back()

        ks.arm()
        for what, move in (("another address", readdress), ("the cable out and in", recable)):
            ks.sync()
            check(f"{what}: the gateway carries traffic before",
                  probe(peer, out) == {"internet", "lan"}, str(ks.status))
            move()
            got = probe(peer, out)
            check("...nothing leaves until it is recognised again, not even to its LAN", not got, str(got))
            check("...the rest of the ruleset stays in force", ksd.nft_present()
                  and "policy drop" in chain("output"))
            ks.sync()
            check("...recognised: traffic again", probe(peer, out) == {"internet", "lan"}, str(ks.status))
        n = sum("nothing through the gateway" in x for x in LOG)
        check("...and the journal says so, once each time", n == 2, str(n))

        # from the gateway's LAN in: as from any exit while it is trusted. One
        # way, as a packet that needs no answer: a TCP test cannot see this
        # rule, its answer stops at the way out
        lsn = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        lsn.bind(("0.0.0.0", 2222))
        lsn.settimeout(0.3)

        def came_in():
            while True:                         # nothing left over from before
                try:
                    lsn.recv(99)
                except OSError:
                    break
            peer.run("python3", "-c", "import socket,time\ns=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)\n"
                     "for i in range(5):\n s.sendto(b'in',('10.9.0.1',2222)); time.sleep(0.1)")
            try:
                return lsn.recv(99) == b"in"
            except OSError:
                return False
        check("from the gateway's LAN in: open while it is trusted, as from any exit", came_in(), chain("input"))
        ks.link_event("Deleted 2: lan0    inet 10.9.0.1/24 x")
        check("...closed the moment its card's connection ends, like the way out", not came_in(), chain("input"))
        ks.sync()
        check("...open again once it is recognised", came_in(), chain("input"))
        lsn.close()
        text = chain("output")
        sh("ip", "link", "add", "ev9", "type", "dummy")
        sh("ip", "link", "set", "ev9", "up")
        sh("ip", "link", "del", "ev9")
        sh("ip", "-6", "addr", "add", "fd00:9::77/64", "dev", "lan0", "nodad")
        sh("ip", "-6", "addr", "del", "fd00:9::77/64", "dev", "lan0")
        sh("ip", "route", "add", "default", "via", "10.9.0.2", "dev", "lan0", "metric", "20100")
        sh("ip", "route", "del", "default", "via", "10.9.0.2", "dev", "lan0", "metric", "20100")
        time.sleep(0.5)
        check("another card, an IPv6 address or a changed metric cuts nothing", chain("output") == text)

        # the connection ends while the kill switch is still looking at it
        load = ksd.nft_apply
        ks._loaded = None
        ksd.nft_apply = lambda t: load(t) and (ks.link_event("Deleted 2: lan0    inet 10.9.0.1/24 x") or True)
        ks.sync()
        ksd.nft_apply = load
        check("it ends while the rules are being loaded: they go too",
              "nexthop" not in chain("output") and "jump via_gate" in chain("output"), chain("output"))
        ks.sync()
        check("...until the next look", "nexthop 10.9.0.2" in chain("output"))
        look = Net.default_routes
        Net.default_routes = staticmethod(lambda: ks._ended.update(lan0=ks._ended.get("lan0", 0) + 1) or look())
        ks.sync()
        Net.default_routes = staticmethod(look)
        check("...or between the look and the load", "nexthop" not in chain("output"), chain("output"))
        ks.sync()
        ks.link_event("Deleted 2: lan0    inet 10.9.0.1/24 x")
        sh("nft", "delete", "table", "inet", ksd.TABLE)
        check("cut, then our table deleted: loaded again, without the gateway it had cut",
              ks.reassert() and ksd.nft_present() and "nexthop" not in chain("output"), chain("output"))
        ks.sync()
        # the two at once: the card's connection ends while the deleted table
        # is loaded again, after the rules to load were read
        sh("nft", "delete", "table", "inet", ksd.TABLE)
        present = ksd.nft_present
        cutter = threading.Thread(target=ks.link_event, args=("Deleted 2: lan0    inet 10.9.0.1/24 x",))

        def racing(**kw):
            cutter.start()
            cutter.join(0.5)                    # (it waits for the gate lock, where there is one)
            return present(**kw)
        ksd.nft_present = racing
        try:
            again = ks.reassert()
        finally:
            ksd.nft_present = present
        cutter.join(5)
        check("...at the same time: loaded again, and the gateway it cut stays cut",
              again and not cutter.is_alive() and ksd.nft_present() and "nexthop" not in chain("output"),
              chain("output"))
        ks.sync()
        # Paranoid: the same when only its egress table goes. The egress hook
        # leaves out the trusted node's own card, so a second one carries it.
        sh("ip", "link", "add", "eg0", "type", "dummy")
        sh("ip", "link", "set", "eg0", "up")
        fake_physical("eg0")
        cfg["hardening"], cfg["hardening_confirmed"] = "paranoid", "1"
        ks.sync()
        had = ksd.NETDEV_TABLE in tables() and "nexthop 10.9.0.2" in chain("output")
        ks.link_event("Deleted 2: lan0    inet 10.9.0.1/24 x")
        sh("nft", "delete", "table", "netdev", ksd.NETDEV_TABLE)
        again = ks.reassert()
        check("Paranoid, cut, then only its egress table deleted: noticed, closed at once",
              had and again and ks.present() and "nexthop" not in chain("output"), f"{had} {again} {tables()}")
        check("...once: what it loaded is not taken for another deletion", not ks.reassert())
        ks.sync()
        check("...and the look after it loads the egress table again",
              ksd.NETDEV_TABLE in tables() and ks.present(), tables())
        cfg["hardening"] = "strict"
        sh("ip", "link", "del", "eg0")
        ks.sync()

        # turned off while LinkMonitor's cut fails: its lockdown must not come
        # after the tables are gone, under a status that says off
        real_run, meet, gone = ksd.run, threading.Barrier(2, timeout=5), threading.Event()

        def run(cmd, **kw):
            if cmd[:2] == ["nft", "-f"] and "flush chain" in kw.get("input", ""):
                return subprocess.CompletedProcess(cmd, 1, "", "busy")
            r = real_run(cmd, **kw)
            if cmd[:3] == ["nft", "list", "chain"] and threading.current_thread() is cutter:
                meet.wait()                 # the cut has seen its chain is still there
                gone.wait(1.5)              # the disarm's removal, if it gets in first
            return r

        def off():
            meet.wait()
            ks.disarm()
            gone.set()
        had = bool(ks._gate_chains) and "nexthop 10.9.0.2" in chain("output")
        cutter = threading.Thread(target=ks.cut_gate)
        turner = threading.Thread(target=off)
        ksd.run = run
        try:
            cutter.start()
            turner.start()
            cutter.join(10)
            turner.join(10)
        finally:
            ksd.run = real_run
        check("turned off while a failed cut loads its lockdown: no table left, and off",
              had and not cutter.is_alive() and not turner.is_alive() and not ksd.nft_present()
              and ks.status["state"] == "off" and not ks._gate_chains and not ks.netdev_wanted,
              f"{had} {tables()} {ks.status['state']}")
        ks.arm()

        # another machine at the gateway's address, and no event at all
        check("the gateway's own MAC: nothing moved", Net.gate_moved() == "", Net.gate_moved())
        sh("ip", "neigh", "del", "10.9.0.2", "dev", "lan0")
        check("...nor when the kernel has no entry", Net.gate_moved() == "", Net.gate_moved())
        svc = ksd.Service.__new__(ksd.Service)
        svc.cfg, svc.ks, svc.conn, svc._last_sync = cfg, ks, None, time.monotonic()
        svc._check_policy = lambda: None
        cuts = []
        svc._on_event = lambda: cuts.append(chain("output"))
        svc._fp = Net.fingerprint()
        svc._reconcile()
        check("...so the regular check does nothing", not cuts and "nexthop 10.9.0.2" in chain("output"))
        other = "02:de:ad:00:00:02"
        sh("ip", "neigh", "replace", "10.9.0.2", "lladdr", other, "dev", "lan0", "nud", "reachable")
        check("...nor when the gateway still answers with its own MAC (two cards on one LAN)",
              Net.gate_moved() == "", Net.gate_moved())
        peer.run("ip", "link", "set", "peer0", "address", other)
        svc._reconcile()
        check("another machine answers for it: the next regular check cuts it off, then looks again",
              len(cuts) == 1 and "nexthop" not in cuts[0], str(cuts))
        peer.run("ip", "link", "set", "peer0", "address", real)
        sh("ip", "neigh", "del", "10.9.0.2", "dev", "lan0")
        ks.sync()

        # the rules cannot be emptied
        ran = ksd.run
        ksd.run = lambda cmd, **kw: (subprocess.CompletedProcess(cmd, 1, "", "busy")
                                     if "flush chain" in str(kw.get("input")) else ran(cmd, **kw))
        ks.link_event("Deleted 2: lan0    inet 10.9.0.1/24 x")
        ksd.run = ran
        check("the rules cannot be emptied: everything is blocked instead", ksd.nft_present()
              and "nexthop" not in chain("output") and "policy drop" in chain("output"), chain("output"))
        ks.sync()
        check("...until the next look", "nexthop 10.9.0.2" in chain("output"), chain("output"))
        ks._loaded = None
        ksd.nft_apply = lambda t: load(t) and (ks.link_event(None) or True)
        ks.sync()
        ksd.nft_apply = load
        check("the watcher ends while rules are being loaded: they go too",
              "nexthop" not in chain("output"), chain("output"))
        ks.sync()

        mon._proc.kill()
        time.sleep(0.5)
        check("nobody watches the links: nothing through the gateway either",
              "nexthop" not in chain("output"), chain("output"))
        mon = ksd.LinkMonitor(lambda: None, ks.link_event)
        ks.disarm()
        check("disarmed: there is nothing to cut", ks.cut_gate() is None and not ksd.nft_present())

        # a network's `network` mode: its ranges and lookups
        net_world()
        cfg, ks = on_network(default="network", gateways=[dict(POLICY["gateways"][0], macs=[real])])
        mon.at_once = ks.link_event
        mesh = [("mesh", socket.AF_INET, "10.99.0.5")]
        check("network mode: the mesh goes through the gateway before", probe(peer, mesh) == {"mesh"},
              str(ks.status))
        readdress()
        got = probe(peer, mesh) | probe(peer, [("dns", socket.AF_INET, "10.99.0.1")], port=53)
        check("...neither it nor a lookup until the gateway is recognised again", not got, str(got))
        net_gone()
        ks.load_policy()
        ks.follow_policy()
        ks.disarm()
        ksd.nft_drop_tables()
        cfg, ks = fresh(armed=True)
        first = ks.reassert()
        check("a start, armed, with no table yet: closed at once, and only once",
              first and ks.present() and not ks.reassert(), tables())
        ks.disarm()
    finally:
        if mon:
            mon.at_once = lambda _line: None
            mon._proc.kill()
        peer.close()


def t_wayin():
    """A locked computer can be reached over SSH from the LAN when somebody
    allows it, and then only in that direction."""
    peer = Peer()
    srv = {}
    try:
        real = lan(peer)
        peer.run("ip", "-6", "addr", "add", "fd00:9::2/64", "dev", "peer0", "nodad")
        for fam, addr in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):
            x = socket.socket(fam, socket.SOCK_STREAM)
            x.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if fam == socket.AF_INET6:
                x.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            x.bind((addr, 22))
            x.listen(8)
            srv[fam] = x

        def serve():
            while True:
                r, _, _ = select.select(list(srv.values()), [], [])
                for x in r:
                    c, _ = x.accept()
                    c.send(b"SSH-2.0-lab")
                    c.close()
        threading.Thread(target=serve, daemon=True).start()

        def ssh(addr="10.9.0.1"):
            return "SSH-2.0-lab" in peer.run("python3", "-c",
                "import socket,sys\ns=socket.create_connection((sys.argv[1],22),2)\nprint(s.recv(20))", addr)

        def out():
            return probe(peer, [("out", socket.AF_INET, "10.9.0.2")], secs=2.5, port=5353)
        net_world()
        cfg, ks = on_network(locked=True, modes=["full", "off"])
        svc = ksd.Service.__new__(ksd.Service)
        svc.cfg, svc.ks, svc.conn = cfg, ks, None

        def put(key, val):
            why = raised(svc._dispatch, "SetPending", ksd.GLib.Variant("(ss)", (key, val)))
            svc._dispatch("Apply", None)
            return why
        check("locked, nothing allowed: no way in from the LAN", not ssh(), str(ks.status))
        why = put("mgmt_subnets", "10.9.0.0/24 0.0.0.0/1")
        check("...a network that is not private is refused, with the reason",
              "0.0.0.0/1 is not a private network" in why and not ssh(), why)
        why = put("mgmt_subnets", "10.9.0.0/24 fd00:9::/64")
        check("...the LAN allowed as a management network: SSH in works", not why and ssh(),
              f"{why} {chain('output')}")
        check("...over IPv6 too", ssh("fd00:9::1"), chain("output"))
        check("...and nothing on the computer can open a connection to it", not out())
        put("allow_in_ports", "2222")
        check("...only on the inbound ports that are open", not ssh(), chain("input"))
        put("allow_in_ports", "22")
        put("hardening", "paranoid")
        check("...the same in paranoid", ssh() and not out() and "table netdev" in tables(),
              sh("nft", "list", "ruleset"))
        put("hardening", "strict")
        ksd.nft_drop_tables()
        ks._loaded = None
        check("...and under the block at boot, IPv6 included", ksd.restore_only() == 0 and ssh()
              and ssh("fd00:9::1") and not out(), sh("nft", "list", "ruleset"))
        ksd.nft_drop_tables()
        ks._loaded = None
        gws = [dict(POLICY["gateways"][0], macs=[real])]
        net_file(locked=True, modes=["full", "off"], gateways=gws)
        ks.load_policy()
        ks.follow_policy()
        check("...at its network's gateway", ks.status["state"] == "trusted-node" and ssh(),
              str(ks.status))
        tunnel_up(default=True)
        ks.sync()
        check("...and there with the tunnel as the exit", ks.status["exit_iface"] == "kiwi-home"
              and ssh() and not out(), f"{ks.status} {chain('output')}")
        put("mgmt_subnets", "")
        check("...taken back: closed again", not ssh(), chain("output"))
        net_gone()
        ks.load_policy()
        ks.follow_policy()
        tunnel_down()

        # not locked: allow_lan and the management networks, over IPv6
        cfg, ks = fresh(allow_lan=True)
        ks.arm()
        got = probe(peer, [("v4", socket.AF_INET, "10.9.0.2"), ("v6", socket.AF_INET6, "fd00:9::2")])
        check("allow_lan means the LAN's IPv6 as well (ULA)", got == {"v4", "v6"}, str(got))
        ks.disarm()
        check("...a public IPv6 prefix announced as on-link is not the LAN", "2001:db8" not in
              " ".join(Net.lan_subnets()) and sh("ip", "-6", "addr", "add", "2001:db8:1::5/64", "dev",
                                                  "lan0", "nodad") is not None
              and not any("2001" in n for n in Net.lan_subnets()), str(Net.lan_subnets()))
        cfg["allow_lan"] = False
        sh("ip", "link", "add", "wg6", "type", "wireguard")
        sh("ip", "-6", "addr", "add", "fd77::5/128", "dev", "wg6")
        sh("ip", "link", "set", "wg6", "up")
        sh("ip", "-6", "route", "add", "fd77::/16", "dev", "wg6")
        sh("ip", "-6", "route", "add", "default", "via", "fd00:9::2", "dev", "lan0")
        cfg["mgmt_subnets"] = "fd77:1::/64"
        ks.arm()
        r = sh("ip", "-6", "route", "show", "exact", "fd77:1::/64")
        check("an IPv6 management network behind a VPN is kept on the uplink",
              "via fd00:9::2 dev lan0" in r, f"{r} {LOG[-3:]}")
        n = len(LOG)
        ks.sync()
        check("...its route is found again, not added again", ks._pin_present(ks.mgmt_routes[0])
              and not any("mgmt" in line for line in LOG[n:]), str(LOG[n:]))
        ks.disarm()
        check("...and removed on disarm", not sh("ip", "-6", "route", "show", "exact", "fd77:1::/64"))
        sh("ip", "link", "del", "wg6")
    finally:
        for x in srv.values():
            x.close()
        peer.close()


def t_droptables():
    """A table that cannot be deleted is not reported as gone: Disarm and
    --panic said "off" over rules that still blocked everything."""
    peer = Peer()
    ran = ksd.run

    def stuck(cmd, **kw):
        if cmd[:3] == ["nft", "delete", "table"]:
            return subprocess.CompletedProcess(cmd, 1, "", "Device or resource busy")
        return ran(cmd, **kw)
    try:
        lan(peer)
        cfg, ks = fresh()
        ks.arm()
        check("armed", "kiwi_ks" in tables())
        ksd.run = stuck
        ks.disarm()
        ksd.run = ran
        st = ks.status
        check("disarm while the table cannot be deleted: not reported as off",
              "kiwi_ks" in tables() and st["state"] != "off" and "could not be removed" in st["detail"],
              str(st))
        ks.disarm()
        check("...asked again, once it can: off", "kiwi_ks" not in tables() and ks.status["state"] == "off",
              str(ks.status))
        # the way out's route: removed while the rules were still there, it sent
        # the SSH session they let through into the tunnel
        cfg, ks = fresh(mgmt_subnets="10.9.0.0/24")
        ks.arm()
        cfg["runtime"]["mgmt_routes"].append({"subnet": "10.9.0.0/24", "rule": True, "gw": "", "dev": ""})
        ksd.run = stuck
        ks.disarm()
        ksd.run = ran
        check("stuck, the management routes stay for the rules that are still there",
              cfg["runtime"]["mgmt_routes"] and ks.status["state"] == "blocking", str(cfg["runtime"]))
        ksd.run = stuck
        ks.retry_drop()
        ksd.run = ran
        check("...the tick tries again, and while it cannot, nothing changes",
              "kiwi_ks" in tables() and ks.status["state"] == "blocking" and ks._stuck)
        ks.retry_drop()
        check("...once it can: the tables, the routes and the status go as a disarm's",
              "kiwi_ks" not in tables() and not cfg["runtime"]["mgmt_routes"]
              and ks.status["state"] == "off" and not ks._stuck, f"{ks.status} {cfg['runtime']}")

        def mute(cmd, **kw):
            if cmd[:3] == ["nft", "list", "tables"]:
                return subprocess.CompletedProcess(cmd, 124, "", "")
            return ran(cmd, **kw)
        ks.arm()
        ksd.run = mute
        gone = ksd.nft_drop_tables()
        ksd.run = ran
        check("an nft that cannot list the tables is not taken for \"they are gone\"", gone is False)
        ks.disarm()
        ks.arm()
        ksd.run = stuck
        rc = ksd.panic()
        ksd.run = ran
        check("--panic while the table cannot be deleted: exit 1, and the log says why",
              rc == 1 and "kiwi_ks" in tables() and any("could not be removed" in line for line in LOG[-6:]),
              f"rc {rc} {LOG[-4:]}")
        check("...and does not say the rules are gone", not any("rules are gone" in line for line in LOG[-6:]),
              str(LOG[-6:]))
        rc = ksd.panic()
        check("...and 0 once it can", rc == 0 and "kiwi_ks" not in tables(), f"rc {rc} {LOG[-4:]}")
    finally:
        ksd.run = ran
        peer.close()


def t_wayopen():
    """An SSH session that was open before a locked file armed stays up. Its
    conntrack entry began with this computer's next packet, so conntrack took
    the computer for the side that opened it, and the way in lets only
    answers out: the session died."""
    peer = Peer()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    client = None
    try:
        srv.bind(("0.0.0.0", 22))
        srv.listen(4)
        srv.settimeout(5)
        lan(peer)
        client = peer.popen("python3", "-c",
            "import socket\ns=socket.create_connection(('10.9.0.1',22),3)\ns.settimeout(8)\n"
            "b=b''\ntry:\n  while b'bye' not in b:\n    d=s.recv(99)\n    if not d: break\n    b+=d\n"
            "except OSError: pass\nprint(b.decode(), flush=True)\nimport time\ntime.sleep(6)")
        conn, _ = srv.accept()
        conn.send(b"one ")
        time.sleep(0.5)
        net_world()
        cfg, ks = fresh(mgmt_subnets="10.9.0.0/24")
        net_file(locked=True, modes=["full", "off"])
        ks.load_policy()
        ks.follow_policy()
        check("locked, with a way in from the LAN", cfg["armed"] and "way in" in chain("output"),
              chain("output"))
        conn.send(b"two ")
        time.sleep(2)
        conn.send(b"bye")
        got = client.stdout.readline()     # (the client keeps its end open a while)
        check("a session that was open before the lock: still up", "two" in got and "bye" in got,
              f"{got!r} {chain('output')}")
        out = chain("output")
        check("...let out by its own four numbers, never a SYN; the way in still lets only answers out",
              re.search(r"ip saddr 10\.9\.0\.1 ip daddr 10\.9\.0\.2 tcp sport 22 tcp dport \d+ tcp flags ! syn accept", out)
              and "tcp sport 22 ct state established ct direction reply accept" in out, out)
        later = peer.popen("python3", "-c",
            "import socket,time\ns=socket.create_connection(('10.9.0.1',22),3)\ntime.sleep(4)")
        conn2, _ = srv.accept()
        text = ks._loaded
        ks.sync()
        check("...one opened after the lock gets no line of its own: the rules stay as they are",
              ks._loaded == text and chain("output").count("open before") == 1, chain("output"))
        conn.close()
        time.sleep(0.5)
        ks.sync()
        check("...the old one's line goes with it", "open before" not in chain("output"), chain("output"))
        conn2.close()
        later.kill()
    finally:
        if client and client.poll() is None:
            client.kill()
        srv.close()
        peer.close()


def t_waymesh():
    """A management network around the network's own range leaves that range
    in the tunnel; and one whose two ends are local is still checked in
    between."""
    peer = Peer()

    def dev(addr):
        f = sh("ip", "route", "get", addr).split()
        return f[f.index("dev") + 1] if "dev" in f else ""

    def nets(comment):
        """The ranges of the output rules with this comment (one, or a set)."""
        out = []
        for ln in chain("output").splitlines():
            if f'comment "{comment}"' in ln and " daddr " in ln:
                rest = ln.split(" daddr ", 1)[1]
                items = rest[1:rest.index("}")].split(",") if rest.startswith("{") else [rest.split()[0]]
                out += [ipaddress.ip_network(i.strip()) for i in items]
        return out

    def around(comment):
        """Rules with this comment let out 10.5.0.1 and nothing of the mesh."""
        n = nets(comment)
        return bool(n) and not any(ipaddress.ip_address(a) in x for x in n for a in ("10.99.0.1", "10.99.250.3")) \
            and any(ipaddress.ip_address("10.5.0.1") in x for x in n)
    try:
        lan(peer)
        net_world()
        cfg, ks = on_network(locked=True, modes=["full", "off"])
        svc = ksd.Service.__new__(ksd.Service)
        svc.cfg, svc.ks, svc.conn = cfg, ks, None

        def put(key, val):
            why = raised(svc._dispatch, "SetPending", ksd.GLib.Variant("(ss)", (key, val)))
            svc._dispatch("Apply", None)
            return why
        # the network's connection as NetworkManager sets up a full WireGuard
        # tunnel: its one address, and everything, the mesh included, in a
        # table of its own behind two policy rules
        sh("ip", "link", "add", "kiwi-home", "type", "wireguard")
        sh("ip", "addr", "add", "10.99.0.7/32", "dev", "kiwi-home")
        sh("ip", "link", "set", "kiwi-home", "up")
        sh("ip", "route", "add", "default", "dev", "kiwi-home", "table", "51820")
        sh("ip", "route", "add", "10.99.0.0/16", "dev", "kiwi-home", "table", "51820")
        sh("ip", "rule", "add", "lookup", "main", "suppress_prefixlength", "0", "priority", "30999")
        sh("ip", "rule", "add", "not", "fwmark", "0xca6c", "lookup", "51820", "priority", "31000")
        FAKE["active"] = ["kiwi-home:wireguard:kiwi-home"]
        FAKE["show"][("IP4.ADDRESS,IP6.ADDRESS,IP4.GATEWAY", "kiwi-home")] = "IP4.ADDRESS[1]:10.99.0.7/32"
        ks.sync()
        check("locked, the tunnel carries everything, its range included",
              dev("1.1.1.1") == "kiwi-home" and dev("10.99.0.1") == "kiwi-home", str(ks.status))
        why = put("mgmt_subnets", "10.0.0.0/8")
        # the way in's rule and pin sent the mesh and the network's resolvers
        # to the LAN, where the ruleset lets none of it out
        check("...a way in around it (10.0.0.0/8): the network's range stays in the tunnel",
              not why and dev("10.99.0.1") == "kiwi-home" and dev("10.99.250.3") == "kiwi-home",
              f"{why} {sh('ip', 'rule')} {sh('ip', 'route')}")
        check("...the rest of the way in is on the LAN", dev("10.5.0.1") == "lan0"
              and dev("10.100.0.1") == "lan0" and dev("10.98.255.1") == "lan0", sh("ip", "rule"))
        # locked, the way in lets only answers out, but those went to the
        # whole 10.0.0.0/8: with the tunnel down, SSH answered a mesh address
        # on the LAN
        check("...locked, the answers of the way in go around the network's range as well",
              around("way in"), f"{nets('way in')} {chain('output')}")
        with ks._lock:
            ks._load_fallback()
        check("...and those of the hard block when a ruleset fails", around("way in"),
              f"{nets('way in')} {chain('output')}")
        ksd.nft_drop_tables()
        ks._loaded = None
        check("...and those of the block at boot", ksd.restore_only() == 0 and around("way in"),
              f"{nets('way in')} {sh('nft', 'list', 'ruleset')}")
        ksd.nft_drop_tables()
        ks._loaded = None
        ks.sync()
        # Not locked, the management network is accepted as a whole, and that
        # came before anything that keeps the mesh in its tunnel: with the
        # tunnel down, the mesh went out on the LAN. (Locked, it only lets
        # answers out.)
        net_file(locked=False, modes=["full", "off"])
        ks.load_policy()
        ks.follow_policy()
        mg = [ipaddress.ip_network(ln.split(" daddr ")[1].split()[0]) for ln in chain("output").splitlines()
              if 'comment "mgmt"' in ln and " daddr " in ln]
        check("...not locked, the rules go around it as well: no management accept covers the network's range",
              mg and not any(ipaddress.ip_address(a) in n for n in mg for a in ("10.99.0.1", "10.99.250.3"))
              and all(any(ipaddress.ip_address(a) in n for n in mg) for a in ("10.5.0.1", "10.100.0.1")),
              f"{mg} {chain('output')}")
        check("...and the config still says 10.0.0.0/8", cfg["mgmt_subnets"] == "10.0.0.0/8", cfg["mgmt_subnets"])
        with ks._lock:
            ks._load_fallback()
        mg = [ipaddress.ip_network(ln.split(" daddr ")[1].split()[0]) for ln in chain("output").splitlines()
              if 'comment "mgmt"' in ln and " daddr " in ln]
        check("...the hard block, when a ruleset fails, goes around it too",
              mg and not any(ipaddress.ip_address("10.99.0.1") in n for n in mg)
              and any(ipaddress.ip_address("10.5.0.1") in n for n in mg), f"{mg} {chain('output')}")
        ksd.nft_drop_tables()
        ks._loaded = None
        armed, cfg["armed"] = cfg["armed"], True
        cfg.save()
        check("...and the block at boot, when no tunnel can be up yet",
              ksd.restore_only() == 0 and around("mgmt"), f"{nets('mgmt')} {sh('nft', 'list', 'ruleset')}")
        cfg["armed"] = armed
        cfg.save()
        ksd.nft_drop_tables()
        ks._loaded = None
        ks.sync()
        net_file(locked=True, modes=["full", "off"])
        ks.load_policy()
        ks.follow_policy()
        put("mgmt_subnets", "")
        check("...taken back: no rule and no pin of ours left", "lookup main" not in
              sh("ip", "rule", "show", "priority", str(ksd.MGMT_RULE_PRIO))
              and f"metric {ksd.MGMT_METRIC}" not in sh("ip", "route") and not ks.mgmt_routes,
              f"{sh('ip', 'rule')} {ks.mgmt_routes}")
        net_gone()
        ks.load_policy()
        ks.follow_policy()
        for c in (("rule", "del", "priority", "31000"), ("rule", "del", "priority", "30999"),
                  ("route", "flush", "table", "51820"), ("link", "del", "kiwi-home")):
            sh("ip", *c)

        # not on a network: a full tunnel of the person's own, and a management
        # network both of whose ends are local (the LAN at the start, a second
        # address of it at the end); 0.8.2 asked only the two ends
        cfg, ks = fresh()
        sh("ip", "addr", "add", "10.9.255.1/24", "dev", "lan0")
        sh("ip", "link", "add", "own-wg", "type", "wireguard")
        sh("ip", "addr", "add", "10.77.0.2/32", "dev", "own-wg")
        sh("ip", "link", "set", "own-wg", "up")
        for half in ("0.0.0.0/1", "128.0.0.0/1"):
            sh("ip", "route", "add", half, "dev", "own-wg")
        check("a wide management network, local at both ends, in the tunnel between",
              dev("10.9.0.9") == "lan0" and dev("10.9.255.9") == "lan0" and dev("10.9.100.1") == "own-wg")
        ks._sync_mgmt(dict(cfg.settings(), mgmt_subnets="10.9.0.0/16"))
        check("...is pinned to the LAN's router for the part between",
              dev("10.9.100.1") == "lan0" and dev("10.9.0.9") == "lan0" and ks.mgmt_routes
              and ks.mgmt_routes[0]["gw"] == "10.9.0.2", f"{sh('ip', 'route')} {ks.mgmt_routes}")
        ks._sync_mgmt(dict(cfg.settings(), mgmt_subnets=""))
        check("...and let go again", not ks.mgmt_routes and dev("10.9.100.1") == "own-wg")
        sh("ip", "link", "del", "own-wg")
        sh("ip", "addr", "del", "10.9.255.1/24", "dev", "lan0")
    finally:
        peer.close()


def t_lanrange():
    """The LAN picks its own range: one that overlaps a VPN's networks must
    not open them (scan of 2026-12-20)."""
    peer = Peer()
    try:
        lan(peer)
        for a in ("10.99.0.2/24", "10.99.0.5/24", "10.7.0.5/32"):
            peer.run("ip", "addr", "add", a, "dev", "peer0")
        # this LAN leases an address inside the mesh
        sh("ip", "addr", "add", "10.99.0.50/24", "dev", "lan0")
        lan_dev = [("mesh", socket.AF_INET, "10.99.0.5")]

        net_world()
        cfg, ks = on_network(default="network")
        got = probe(peer, lan_dev + [("lan", socket.AF_INET, "10.9.0.2"),
                                     ("internet", socket.AF_INET, "203.0.113.9")])
        check("network mode on a LAN that uses the mesh's range: the mesh stays closed there",
              "mesh" not in got, str(got))
        check("...the rest of the LAN and the Internet are reachable", {"lan", "internet"} <= got, str(got))
        check("...and the status says why its devices are not",
              "10.99.0.0/24" in ks.status["detail"] and "same addresses" in ks.status["detail"],
              ks.status["detail"])
        tunnel_up()
        ks.sync()
        check("...the same with the tunnel up: the LAN's route is the more specific one",
              Net.route_dev("10.99.0.5") == "lan0" and not probe(peer, lan_dev))
        cfg["allow_lan"] = True
        ks.sync()
        got = probe(peer, lan_dev + [("lan", socket.AF_INET, "10.9.0.2")])
        check("...and allow_lan opens the LAN without that part", got == {"lan"}, str(got))
        cfg["bypass_subnets"] = "10.99.0.5/32"
        ks.sync()
        check("...only naming it opens it", probe(peer, lan_dev) == {"mesh"})
        cfg["allow_lan"], cfg["bypass_subnets"] = False, ""

        # what this computer makes itself is not the LAN
        sh("ip", "link", "add", "br-own", "type", "bridge")
        sh("ip", "addr", "add", "10.99.200.1/24", "dev", "br-own")
        sh("ip", "link", "set", "br-own", "up")
        ks.sync()
        check("...a container network of this computer inside the range stays reachable",
              'oifname "br-own" ip daddr 10.99.200.0/24 accept' in chain("output"), chain("output"))
        sh("ip", "link", "del", "br-own")

        ks.request_mode("full")
        cfg["allow_lan"] = True
        ks.sync()
        got = probe(peer, lan_dev + [("lan", socket.AF_INET, "10.9.0.2")])
        check("full mode with allow_lan: the LAN, not the part inside the mesh", got == {"lan"}, str(got))
        check("...and the status says so there too", "same addresses" in ks.status["detail"]
              and "10.9.0.0/24" not in ks.status["detail"], ks.status["detail"])
        ks.request_mode("off")
        net_gone()
        ks.load_policy()
        ks.follow_policy()
        tunnel_down()

        # a VPN of the person's own, no network
        FAKE["show"][("ipv4.routes", "corp")] = "ipv4.routes:10.99.0.0/16, 10.7.0.0/16"
        FAKE["all"] = ["corp:wireguard"]
        cfg, ks = fresh(vpn="corp", allow_lan=True)
        ks.arm()
        got = probe(peer, lan_dev + [("lan", socket.AF_INET, "10.9.0.2")])
        check("the person's own VPN with allow_lan: its networks stay out of the LAN", got == {"lan"},
              str(got))
        ks.disarm()
        cfg["allow_lan"] = False
        cfg["split"] = {"corp": {"split": True, "subnets": "", "domains": ""}}
        FAKE["show"][("IP4.DNS,IP6.DNS", "lan0")] = "IP4.DNS[1]:10.99.0.2"
        ks.arm()
        got = probe(peer, lan_dev + [("internet", socket.AF_INET, "203.0.113.9")])
        check("only its networks: the same LAN does not get them, the Internet goes on",
              got == {"internet"}, str(got))
        check("...with the reason in the status", "same addresses" in ks.status["detail"],
              ks.status["detail"])
        got = probe(peer, [("dns", socket.AF_INET, "10.99.0.2"), ("other", socket.AF_INET, "10.99.0.5")],
                    port=53)
        check("...and the LAN's own resolver still answers, or no name would resolve at all",
              got == {"dns"}, str(got))
        ks.disarm()
        one = ksd.ipaddress.ip_network
        check("cutting a range out of a LAN leaves exactly the rest",
              sum(n.num_addresses for n in Net._without(one("10.0.0.0/8"), [one("10.99.0.0/16")]))
              == 2 ** 24 - 2 ** 16
              and Net._without(one("10.99.1.0/24"), [one("10.99.0.0/16")]) == []
              and Net._without(one("10.1.0.0/16"), [one("fd00::/8"), one("10.2.0.0/16")])
              == [one("10.1.0.0/16")])
    finally:
        peer.close()


def t_netgateway():
    peer = Peer()
    try:
        real = lan(peer)
        net_world()
        two = [dict(POLICY["gateways"][0], macs=["02:00:00:00:00:01", real])]
        cfg, ks = on_network(gateways=two)
        st = ks.status
        check("full: the gateway is recognised on the second of its two MACs",
              st["state"] == "trusted-node" and st["node"] == "home gateway"
              and st["exit_iface"] == "lan0" and st["detail"] == "protected by home gateway", str(st))
        got = probe(peer, [("internet", socket.AF_INET, "203.0.113.9")])
        check("...it stands in for the VPN: traffic goes to it", "internet" in got, str(got))
        # The mesh keeps this computer's own address: services the network
        # limits to some groups (admin pages …) refused it through the
        # gateway, which masquerades its LAN clients to its own address.
        mods = [c for c in nm("modify")]
        check("...kiwi-home is still brought up there, for the mesh only: never the "
              "default route, and set so in the same change that lets it start",
              len(nm("up")) == 1 and NM["kiwi-home"]["ipv4.never-default"] == "yes"
              and NM["kiwi-home"]["connection.autoconnect"] == "yes"
              and all(c.index("ipv4.never-default") < c.index("connection.autoconnect")
                      for c in mods if "connection.autoconnect" in c and "ipv4.never-default" in c),
              f"{nm('up')} {NM['kiwi-home']} {mods}")
        check("...until it is up, every name goes to the network's resolver through the gateway",
              resolvectl("dns", "lan0", "10.99.0.1") and resolvectl("domain", "lan0", "~.", "~home")
              and st["dns_path"] == "network")

        tunnel_up()                                   # NetworkManager brought it up
        FAKE["calls"].clear()
        ks.sync()
        st = ks.status
        check("kiwi-home up beside the gateway: the gateway is still the exit, and the "
              "status says the network goes through kiwi-home",
              st["state"] == "trusted-node" and st["exit_iface"] == "lan0"
              and st["detail"] == "protected by home gateway, home through kiwi-home", str(st))

        def sent(addr, port=9):
            s_ = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s_.sendto(b"x", (addr, port))
                return True
            except OSError as e:
                # EPERM is our output chain; anything else (WireGuard with no
                # peer in the lab answers ENOKEY) happened after it let it go
                return e.errno != errno.EPERM
            finally:
                s_.close()
        check("...the mesh leaves through kiwi-home (this computer's own VPN address)",
              Net.route_dev("10.99.0.5") == "kiwi-home" and sent("10.99.0.5"),
              Net.route_dev("10.99.0.5"))
        got = probe(peer, [("internet", socket.AF_INET, "203.0.113.9")])
        check("...the Internet still goes to the gateway", "internet" in got, str(got))
        check("...lookups go to the network's resolver through kiwi-home too",
              resolvectl("dns", "kiwi-home", "10.99.0.1") and ks.status["dns_path"] == "network")

        def handed_back(link):
            """Our resolver and `~.` taken off `link` (NetworkManager's settings
            back), before it is told to stay out of general lookups: with `~.`
            left on it, resolved would still send it every name."""
            calls = FAKE["calls"]
            try:
                rev = calls.index(["resolvectl", "revert", link])
                off = calls.index(["resolvectl", "default-route", link, "no"])
            except ValueError:
                return False
            return rev < off and link not in cfg["runtime"]["dns_served"]
        check("...and lan0 is handed back: not only out of the default route, but without "
              "our resolver and ~. (seen on kiwi2 VMs: lookups went both ways)",
              handed_back("lan0") and cfg["runtime"]["dns_served"] == ["kiwi-home"],
              str(FAKE["calls"]))
        sh("ip", "route", "add", "203.0.113.0/24", "dev", "kiwi-home")
        check("...and kiwi-home carries nothing else: the Internet sent into it is dropped",
              not sent("203.0.113.9"))
        sh("ip", "route", "del", "203.0.113.0/24", "dev", "kiwi-home")
        out = chain("output")
        check("...in the rules: the mesh through kiwi-home, nothing more",
              'oifname "kiwi-home" ip daddr 10.99.0.0/16 accept' in out
              and 'oifname { "lo", "kiwi-home" } accept' in out.replace("\n", " ")
              and 'oifname "lan0" rt ip nexthop 10.9.0.2 accept' in out, out)

        # A gateway that routes its LAN into its own tunnel swallows ours:
        # kiwi-home never gets a session, and with every lookup inside it no
        # name resolved at all (found on kiwi2 VMs, 0.3.2).
        FAKE["wg"]["kiwi-home"] = [("PEER=", "0", "off")]
        FAKE["calls"].clear()
        ks.sync()
        st = ks.status
        check("kiwi-home has no WireGuard session: names go through the gateway, and the "
              "status says so",
              resolvectl("dns", "lan0", "10.99.0.1") and resolvectl("domain", "lan0", "~.", "~home")
              and not resolvectl("dns", "kiwi-home", "10.99.0.1")
              and st["state"] == "trusted-node" and st["dns_path"] == "network"
              and st["detail"] == "protected by home gateway, home through kiwi-home — no "
                                  "WireGuard session on kiwi-home, so names go through home gateway",
              str(st))
        check("...and kiwi-home is handed back to NetworkManager", handed_back("kiwi-home"),
              str(FAKE["calls"]))
        check("...the rules do not change: the mesh still only through kiwi-home",
              chain("output") == out, chain("output"))
        check("...the reconcile loop is watching kiwi-home",
              ks.watch == ("kiwi-home", True, "10.99.0.1"), str(ks.watch))
        nudged = []

        class Rec:
            def __init__(self, *a):
                self.opts = []

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def setsockopt(self, *a):
                self.opts.append(a)

            def setblocking(self, *a):
                pass

            def sendto(self, data, addr):
                nudged.append((self.opts, data, addr))
        real_socket = ksd.socket.socket
        ksd.socket.socket = Rec
        try:
            svc = ksd.Service.__new__(ksd.Service)
            svc.ks = ks
            unchanged = not ksd.Service._tunnel_changed(svc)
        finally:
            ksd.socket.socket = real_socket
        check("...while it stays silent: nothing to re-sync, but one lookup is sent into "
              "kiwi-home to make WireGuard try a handshake",
              unchanged and len(nudged) == 1 and nudged[0][2] == ("10.99.0.1", 53)
              and (socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"kiwi-home") in nudged[0][0],
              str(nudged))
        check("...and our own rules let that lookup into kiwi-home", sent("10.99.0.1", 53))

        FAKE["wg"]["kiwi-home"] = [("PEER=", str(int(time.time()) - 3), "off")]
        check("a handshake: the reconcile loop sees it without any link event",
              ksd.Service._tunnel_changed(svc))
        FAKE["calls"].clear()
        ks.sync()
        check("...and names go back into kiwi-home",
              resolvectl("dns", "kiwi-home", "10.99.0.1")
              and ks.status["detail"] == "protected by home gateway, home through kiwi-home"
              and ks.watch == ("kiwi-home", False, "10.99.0.1"), str(ks.status))
        check("...all of them: lan0 keeps neither our resolver nor ~.",
              handed_back("lan0") and cfg["runtime"]["dns_served"] == ["kiwi-home"],
              str(FAKE["calls"]))
        # 0.3.3 kept no record of which links carry our resolver: after an
        # upgrade (a new process) a leftover is recognised by its `~.`
        cfg["runtime"]["dns_served"].clear()
        RESOLVED["lan0"] = ["~.", "~home"]
        ks.dns._applied = None
        FAKE["calls"].clear()
        ks.sync()
        check("a leftover ~. from before the record existed is handed back once",
              handed_back("lan0") and cfg["runtime"]["dns_served"] == ["kiwi-home"],
              str(FAKE["calls"]))
        FAKE["calls"].clear()
        ks.sync()
        check("...and only once", not resolvectl("revert", "lan0"), str(FAKE["calls"]))
        FAKE["wg"]["kiwi-home"] = [("PEER=", str(int(time.time()) - 600), "25")]
        check("a keepalive peer without a handshake for ten minutes: silent again",
              ksd.Service._tunnel_changed(svc))
        ks.sync()
        check("...names through the gateway again", "names go through home gateway" in ks.status["detail"])
        del FAKE["wg"]["kiwi-home"]
        ks.sync()
        tunnel_down()
        ks.sync()
        check("kiwi-home down again: the gateway alone, as before",
              ks.status["detail"] == "protected by home gateway"
              and "kiwi-home" not in chain("output"), ks.status["detail"])

        FAKE["calls"].clear()
        net_file(gateways=[dict(POLICY["gateways"][0])])       # two MACs, neither the real one
        ks.load_policy()
        ks.follow_policy()
        check("the address answers from a MAC the network does not list: not trusted",
              ks.status["state"] == "blocking" and ks.status["node"] == "", str(ks.status))
        got = probe(peer, [("internet", socket.AF_INET, "203.0.113.9")])
        check("...nothing leaves", not got, str(got))
        check("...and now kiwi-home is the full tunnel again: the default route",
              NM["kiwi-home"]["ipv4.never-default"] == "no"
              and NM["kiwi-home"]["connection.autoconnect"] == "yes", str(NM["kiwi-home"]))

        net_file(gateways=[dict(POLICY["gateways"][0], macs=[real, "02:00:00:00:00:01"])])
        ks.load_policy()
        ks.follow_policy()
        check("the real MAC first in the list works as well", ks.status["state"] == "trusted-node")

        # network mode on the gateway's LAN: the gateway carries the network
        peer.run("ip", "addr", "add", "10.99.0.1/32", "dev", "peer0")
        peer.run("ip", "addr", "add", "10.99.0.5/32", "dev", "peer0")
        FAKE["calls"].clear()
        ks.request_mode("network")
        st = ks.status
        check("network: on the gateway's LAN, the network and its DNS go through the gateway",
              st["network_mode"] == "network" and st["dns_path"] == "network"
              and "through home gateway" in st["detail"]
              and resolvectl("dns", "lan0", "10.99.0.1"), str(st))
        got = probe(peer, [("network-dns", socket.AF_INET, "10.99.0.1"),
                           ("other-dns", socket.AF_INET, "203.0.113.9")], port=53)
        check("...the network's resolver answers, any other resolver is dropped",
              got == {"network-dns"}, str(got))
        got = probe(peer, [("mesh", socket.AF_INET, "10.99.0.5"),
                           ("internet", socket.AF_INET, "203.0.113.9")])
        check("...the mesh reaches the gateway, the Internet goes direct",
              got == {"mesh", "internet"}, str(got))
        check("...and kiwi-home is brought up here too, for the mesh (never the default)",
              NM["kiwi-home"]["ipv4.never-default"] == "yes" and NM["kiwi-home"]["connection.autoconnect"] == "yes",
              str(NM["kiwi-home"]))

        tunnel_up()
        FAKE["wg"]["kiwi-home"] = [("PEER=", "0", "off")]
        FAKE["calls"].clear()
        ks.sync()
        st = ks.status
        check("network, kiwi-home up without a WireGuard session: names through the gateway",
              resolvectl("dns", "lan0", "10.99.0.1") and not resolvectl("dns", "kiwi-home", "10.99.0.1")
              and st["detail"].endswith("— no WireGuard session on kiwi-home, so names go "
                                        "through home gateway"), str(st))
        got = probe(peer, [("network-dns", socket.AF_INET, "10.99.0.1")], port=53, dev="lan0")
        check("...and resolved reaches the network's resolver that way: out of lan0 to the "
              "gateway, although kiwi-home holds the route to it", got == {"network-dns"}, str(got))
        FAKE["wg"]["kiwi-home"] = [("PEER=", str(int(time.time())), "off")]
        FAKE["calls"].clear()
        ks.sync()
        check("...with a session, names go into kiwi-home",
              resolvectl("dns", "kiwi-home", "10.99.0.1")
              and "no WireGuard session" not in ks.status["detail"], str(ks.status))
        del FAKE["wg"]["kiwi-home"]
        tunnel_down()
    finally:
        peer.close()


def t_netnetwork():
    peer = Peer()
    try:
        lan(peer)
        peer.run("ip", "addr", "add", "10.99.0.5/32", "dev", "peer0")   # a mesh host, if it leaked
        peer.run("ip", "addr", "add", "10.99.0.1/32", "dev", "peer0")   # the resolver, ditto
        net_world()
        cfg, ks = on_network(default="network")
        st = ks.status
        check("network: armed, not a kill switch, and never shown as one",
              cfg["armed"] and st["state"] == "dns-only" and st["network_mode"] == "network"
              and st["mode"] == "network" and "policy accept" in chain("output"), str(st))
        FAKE["active"] = ["other-vpn:wireguard:"]
        ks.sync()
        check("...another VPN is not called a conflict: with the Internet open it works",
              ks.status["conflicts"] == "", ks.status["conflicts"])
        FAKE["active"] = []
        ks.sync()
        got = probe(peer, [("internet", socket.AF_INET, "203.0.113.9"),
                           ("mesh", socket.AF_INET, "10.99.0.5")])
        check("...the Internet goes direct", "internet" in got, str(got))
        check("...but with kiwi-home down the mesh does not leak onto the LAN",
              "mesh" not in got and "waiting for kiwi-home" in st["detail"], str(got))
        got = probe(peer, [("other-dns", socket.AF_INET, "203.0.113.9"),
                           ("network-dns-on-lan", socket.AF_INET, "10.99.0.1")], port=53)
        check("...and no name is looked up anywhere else: not at another resolver, "
              "not at the network's over the LAN", not got, str(got))
        check("...the status says lookups are blocked until kiwi-home is up",
              ks.status["dns_path"] == "blocked" and "lookups blocked" in ks.status["detail"])
        p = NM["kiwi-home"]
        check("...kiwi-home: never the default route, ~home to it, the mesh route, asked up",
              p["ipv4.never-default"] == "yes" and p["ipv4.dns-search"] == "~home"
              and "10.99.0.0/16" in p["ipv4.routes"] and len(nm("up")) == 1, str(p))

        tunnel_up()
        FAKE["calls"].clear()
        ks.sync()
        out = chain("output")
        check("network: kiwi-home up — the mesh goes into it",
              Net.route_dev("10.99.0.5") == "kiwi-home"
              and 'ip daddr 10.99.0.0/16 oifname != "kiwi-home"' in out, out)
        check("...every name goes to the network's resolver, inside it",
              resolvectl("dns", "kiwi-home", "10.99.0.1")
              and resolvectl("domain", "kiwi-home", "~.", "~home")
              and resolvectl("default-route", "lan0", "no")
              and ks.status["dns_path"] == "network", str(FAKE["calls"]))
        check("...and the rules let lookups out that way only",
              'oifname "kiwi-home" ip daddr 10.99.0.1 udp dport 53 accept' in out
              and "udp dport 53 counter" in out, out)

        # a mesh that contains the LAN this computer is on
        net_file(default="network", mesh=["10.9.0.0/16", "10.99.0.0/16"])
        ks.load_policy()
        ks.follow_policy()
        out = chain("output")
        got = probe(peer, [("lan", socket.AF_INET, "10.9.0.2")])
        check("a mesh subnet this computer's LAN sits in stays closed off the tunnel: a LAN "
              "can pick that range on purpose",
              "ip daddr 10.9.0.0/16 " in out and "10.99.0.0/16" in out and "lan" not in got, out)

        # full -> network: the connection gives up the default route
        net_file()
        ks.load_policy()
        ks.follow_policy()
        FAKE["calls"].clear()
        ks.request_mode("network")
        check("full → network: kiwi-home is never the default route any more, re-activated",
              ks.status["network_mode"] == "network" and NM["kiwi-home"]["ipv4.never-default"] == "yes"
              and len(nm("up")) == 1, str(FAKE["calls"]))
    finally:
        peer.close()


def t_netoff():
    net_world()
    FAKE["active"] = ["kiwi-home:wireguard:kiwi-home"]      # kiwi-server left it up
    cfg, ks = on_network(default="off")
    st = ks.status
    check("off: nothing is loaded, nothing armed",
          "kiwi_ks" not in tables() and not cfg["armed"] and st["state"] == "off"
          and st["network_mode"] == "off" and st["network"] == "home", str(st))
    check("...kiwi-home is brought down and kept from coming back by itself",
          len(nm("down")) == 1 and NM["kiwi-home"]["connection.autoconnect"] == "no")
    check("...and nothing else about it is changed",
          NM["kiwi-home"]["ipv4.never-default"] == "yes" and named_only())
    cfg2 = ksd.Config()
    ks2 = ksd.KillSwitch(cfg2, None)
    ks2._notify = lambda: None
    ks2.load_policy()
    ks2.follow_policy()
    check("...once: after a restart it is not brought down again "
          "(a person who brings it up by hand while off is left alone)", len(nm("down")) == 1)
    check("...and the boot unit does not block", ksd.restore_only() == 0 and "kiwi_ks" not in tables())

    sh("ip", "link", "add", "nic0", "type", "dummy")
    sh("ip", "link", "set", "nic0", "up")
    net_world()
    tunnel_up(default=True)
    cfg, ks = on_network()
    check("full first", ks.status["state"] == "protected", str(ks.status))
    FAKE["calls"].clear()
    ks.request_mode("off")
    check("full → off: the rules go and DNS is NetworkManager's again",
          "kiwi_ks" not in tables() and resolvectl("revert", "kiwi-home")
          and ks.status["state"] == "off" and not cfg["armed"], str(FAKE["calls"]))
    check("...kiwi-home is brought down", len(nm("down")) == 1)
    ks.request_mode("full")
    check("off → full: armed again", cfg["armed"] and "kiwi_ks" in tables()
          and NM["kiwi-home"]["connection.autoconnect"] == "yes")


def t_gate6():
    """A gateway by its IPv6 address, which 0.8.1 took and which could never
    match (gateways are found by ARP and the IPv4 default route): left out,
    with the rest of the file in force. Refusing the file instead would hold a
    computer that works, also through the copy 0.8.1 stored (read_network)."""
    net_world()
    six = [dict(POLICY["gateways"][0], ip="fd00:9::2")]
    for locked in (False, True):
        how = "locked" if locked else "not locked"
        # a new file
        LOG.clear()
        cfg, ks = on_network(gateways=six, locked=locked)
        st = ks.status
        check(f"{how}, a new file with an IPv6 gateway: in force, not refused, not held",
              ks.policy is not None and not ks.policy_error and ks.held is None
              and st["network_refused"] == "" and st["network"] == "home", st["network_error"])
        check("...the gateway left out, and the status says so and why",
              ks.policy.gateways == [] and "fd00:9::2 is IPv6, so it is left out" in st["network_error"],
              st["network_error"])
        check("...and the journal, once", sum("left out" in line for line in LOG) == 1, LOG[-4:])
        check("...the file works as it says: full, armed, locked as it says",
              cfg["armed"] and st["network_mode"] == "full" and st["network_locked"] is locked
              and "kiwi_ks" in tables())
        check("...its stored copy has no gateway either", cfg["network"]["policy"]["gateways"] == [])
        net_file(raw=b"{ torn")
        ks.load_policy()
        ks.follow_policy()
        check("...a torn file after it: refused, the good one stays, nothing held",
              ks.policy is not None and ks.held is None and ks.status["network_refused"]
              and "JSON" in ks.status["network_error"] and cfg["armed"]
              and ks.status["network_locked"] is locked, ks.status["network_error"])

        # a computer updated from 0.8.1: it took the same file and stored it
        # whole, the IPv6 gateway in it
        raw = json.dumps(dict(POLICY, gateways=six, locked=locked)).encode()
        stored = {"policy": dict(POLICY, gateways=six, locked=locked),
                  "sha256": hashlib.sha256(raw).hexdigest()}
        cfg, ks = fresh(network=stored, armed=True)
        net_file(raw=raw)
        ks.load_policy()
        ks.follow_policy()
        st = ks.status
        check(f"{how}, updated from 0.8.1 with that file: in force, not refused, not held",
              ks.policy is not None and not ks.policy_error and ks.held is None
              and st["network_refused"] == "" and cfg["armed"] and st["network_mode"] == "full"
              and st["network_locked"] is locked and ks.policy.gateways == []
              and "is IPv6, so it is left out" in st["network_error"], st["network_error"])
        net_file(raw=b"{ torn")
        ks.load_policy()
        ks.follow_policy()
        check("...and a torn file then: 0.8.1's stored copy is read, so nothing is held",
              ks.policy is not None and ks.held is None and not ks._held_locked()
              and ks.policy.gateways == [] and ks.status["network_refused"] and cfg["armed"]
              and ks.status["network_locked"] is locked and ks.status["network"] == "home",
              ks.status["network_error"])
    net_gone()


def t_netbad():
    net_world()
    cfg, ks = on_network()
    before = chain("output")
    check("a good file first: full, blocking", ks.status["state"] == "blocking" and cfg["armed"])
    evil = [{"name": "evil", "ip": "10.9.0.2;\n accept", "macs": ["aa:bb:cc:dd:ee:ff"]}]
    net_file(gateways=evil)
    check("a bad file is noticed", ks.load_policy())
    ks.follow_policy()
    check("...and refused, with the reason in the status",
          "gateways" in ks.policy_error and ks.status["network_error"] == ks.policy_error,
          ks.policy_error)
    check("...and in the journal", any("refused" in line and "gateways" in line for line in LOG))
    check("...the last good settings stay in force",
          ks.policy.network == "home" and ks.status["network_mode"] == "full" and cfg["armed"]
          and chain("output") == before)
    text = open(ksd.RUNTIME_RULESET).read()
    check("...nothing from it reaches a ruleset", "10.9.0.2;" not in text and "evil" not in text)

    net_file(modes=["off"], default="off", dns=["not an address"])
    ks.load_policy()
    ks.follow_policy()
    check("a bad file that says off opens nothing", cfg["armed"] and "kiwi_ks" in tables()
          and ks.status["network_mode"] == "full")
    net_file(modes=["split", "off"], default="split")
    ks.load_policy()
    ks.follow_policy()
    check("a file in the draft's words is a bad file too", "'split'" in ks.policy_error
          and cfg["armed"] and ks.status["network_mode"] == "full", ks.policy_error)
    cfg2 = ksd.Config()
    ks2 = ksd.KillSwitch(cfg2, None)
    ks2._notify = lambda: None
    ks2.load_policy()
    ks2.follow_policy()
    check("a restart with the bad file still there keeps the last good copy",
          ks2.policy is not None and ks2.policy.network == "home" and ks2.policy_error
          and cfg2["armed"] and ks2.status["network_mode"] == "full")
    ksd.nft_drop_tables()
    check("...and so does the boot unit", ksd.restore_only() == 0 and "kiwi_ks" in tables())
    net_file(mode=0o666)
    ks2.load_policy()
    check("a file others could have written is a bad file", "other than root" in ks2.policy_error
          and ks2.policy.network == "home")
    net_file()
    ks2.load_policy()
    check("a good file again clears the error", ks2.policy_error == ""
          and ks2.status["network_error"] == "")

    ksd.nft_drop_tables()
    cfg, ks = fresh()
    net_file(version=3)
    ks.load_policy()
    ks.follow_policy()
    check("a bad file with nothing good before it: closed, and says why (see t_refused)",
          ks.policy is None and "version" in ks.status["network_error"]
          and not cfg["armed"] and "policy drop" in chain("output"))


def t_netlocked():
    net_world()
    cfg, ks = on_network(locked=True, modes=["full", "network", "off"])
    svc = ksd.Service.__new__(ksd.Service)
    svc.cfg, svc.ks, svc.conn = cfg, ks, None
    V = ksd.GLib.Variant
    check("locked: armed in its default", cfg["armed"] and ks.status["network_locked"] is True
          and ks.status["network_mode"] == "full")
    why = raised(ks.request_mode, "network")
    check("locked: another mode is refused, with the reason",
          "set by your network home" in why and ks.network_mode() == "full", why)
    check("...over D-Bus: SetMode", "set by your network" in raised(svc._dispatch, "SetMode", V("(s)", ("network",))))
    check("...Disarm", "set by your network" in raised(svc._dispatch, "Disarm", None)
          and cfg["armed"] and "kiwi_ks" in tables())
    check("...Arm with another connection", "not other-vpn" in raised(svc._dispatch, "Arm", V("(s)", ("other-vpn",))))
    check("...SetPending mgmt_subnets=0.0.0.0/1: private networks only", "not a private network" in
          raised(svc._dispatch, "SetPending", V("(ss)", ("mgmt_subnets", "0.0.0.0/1")))
          and "mgmt_subnets" not in cfg["pending"])
    for key, val in (("bypass_subnets", "0.0.0.0/0"), ("allow_lan", "1"),
                     ("hardening", "standard"), ("developer_mode", "1"), ("deadman_sec", "60"),
                     ("vpn", "other-vpn"), ("dns_mode", "custom"),
                     ("doh_servers", "203.0.113.77"), ("doh_path", "/q")):
        said = "the default is used" if key in ("doh_servers", "doh_path") else "set by your network"
        check(f"...SetPending {key}={val}", said in
              raised(svc._dispatch, "SetPending", V("(ss)", (key, val))) and key not in cfg["pending"])
    check("...but not what keeps it closed: hardening paranoid, inbound ports",
          not raised(svc._dispatch, "SetPending", V("(ss)", ("hardening", "paranoid")))
          and not raised(svc._dispatch, "SetPending", V("(ss)", ("allow_in_ports", "22"))))
    cfg["pending"] = {"bypass_subnets": "0.0.0.0/0"}       # staged before the lock came
    svc._dispatch("Apply", None)
    check("...a hole staged before the lock is dropped at Apply, not applied",
          cfg["bypass_subnets"] == "" and "bypass_subnets" not in cfg["pending"]
          and "0.0.0.0/0" not in chain("output"))
    check("...the mode it is in may be asked for again, and Arm('') changes nothing",
          not raised(ks.request_mode, "full") and not raised(svc._dispatch, "Arm", V("(s)", ("",)))
          and ks.network_mode() == "full")
    before = {"bypass_subnets": "0.0.0.0/0 ::/0", "mgmt_subnets": "172.31.0.0/16 128.0.0.0/1",
              "allow_lan": True, "hardening": "standard", "developer_mode": True,
              "deadman_sec": "60", "doh_servers": "203.0.113.77#doh.example", "doh_path": "/q"}
    was = {k: cfg[k] for k in before}
    cfg.data.update(before)                                 # set before the lock came
    cfg.save()
    ks.sync()
    out = chain("output")
    check("...a hole set before the lock is closed by it: always-allowed, LAN, management",
          "bypass" not in out and "mgmt" not in out and "0.0.0.0/0" not in out, out)
    check("...of the management networks only the way in is left: the inbound ports' answers",
          'ip daddr 172.31.0.0/16 tcp sport 22 ct state established ct direction reply accept' in out
          and out.count("172.31.0.0/16") == 1 and "172.31.0.0/16" in sh("ip", "rule"), out)
    check("...forwarded traffic is covered although hardening was standard",
          "ks-drop-fwd" in chain("forward"), chain("forward"))
    now = svc._dispatch("GetConfig", None).unpack()[0]
    check("...what is shown is what is in effect", now["bypass_subnets"] == "" and now["mgmt_subnets"] == "172.31.0.0/16"
          and now["allow_lan"] == "0" and now["hardening"] == "strict"
          and now["doh_servers"] == ksd.DEFAULTS["doh_servers"], str(now))
    # the answers of a resolver become the VPN's endpoints, which every process
    # may reach: one of the caller's choosing was a way out at an address of theirs
    check("...hostname lookups use the default resolvers, not ones set before the lock",
          ks.resolver.servers() == [(ip, "") for ip in ksd.DEFAULTS["doh_servers"].split()]
          and ks.resolver.path() == ksd.DEFAULTS["doh_path"], str(ks.resolver.servers()))
    ksd.nft_drop_tables()
    ks._loaded = None
    ks._load_fallback()
    check("...the fallback block has no management hole either", "mgmt" not in chain("output")
          and "ks-drop-out" in chain("output"), chain("output"))
    ksd.nft_drop_tables()
    check("...nor has the block at boot", ksd.restore_only() == 0 and "kiwi_ks" in tables()
          and '"mgmt"' not in sh("nft", "list", "ruleset"), sh("nft", "list", "ruleset"))
    ksd.nft_drop_tables()
    ks._loaded = None
    net_file(locked=False, modes=["full", "network", "off"])
    ks.load_policy()
    ks.follow_policy()
    check("...and they are the person's again when the lock ends",
          'ip daddr 172.31.0.0/16 accept comment "mgmt"' in chain("output")
          and svc._dispatch("GetConfig", None).unpack()[0]["mgmt_subnets"]
          == "172.31.0.0/16 128.0.0.0/1"
          and ks.resolver.servers() == [("203.0.113.77", "doh.example")] and ks.resolver.path() == "/q")
    cfg.data.update(was)
    cfg.save()
    net_file(locked=True, modes=["full", "network", "off"])
    ks.load_policy()
    ks.follow_policy()
    cfg["developer_mode"], cfg["deadman_sec"] = True, 30
    ks._deadman_expired()
    check("...and the person's own VPN is not on offer", "set by your network" in
          raised(ks.request_mode, "own") and ks.network_mode() == "full")
    check("...the deadman does not disarm it", cfg["armed"] and "kiwi_ks" in tables()
          and any("not disarming" in line for line in LOG))

    ksd.panic()
    cfg3 = ksd.Config()
    ks3 = ksd.KillSwitch(cfg3, None)
    ks3._notify = lambda: None
    ks3.load_policy()
    ks3.follow_policy()
    check("panic: a locked computer comes out, and stays out after the restart",
          not cfg3["armed"] and "kiwi_ks" not in tables() and ks3.status["network_aside"] is True
          and "set aside" in ks3.status["detail"], str(ks3.status))
    net_file(locked=True, modes=["full", "network", "off"], dns=["10.99.0.53"])
    ks3.load_policy()
    ks3.follow_policy()
    check("...until the network sends new settings", cfg3["armed"] and "kiwi_ks" in tables()
          and ks3.status["network_aside"] is False)
    net_file(locked=False, modes=["full", "network", "off"])
    ks3.load_policy()
    ks3.follow_policy()
    check("unlocked: the same pick is allowed", not raised(ks3.request_mode, "network")
          and ks3.network_mode() == "network")
    # the default is where a computer starts; a pick is the person's
    net_file(locked=False, modes=["full", "network"], default="full", dns=["10.99.0.54"])
    ks3.load_policy()
    ks3.follow_policy()
    ks4 = ksd.KillSwitch(ksd.Config(), None)
    ks4.load_policy()
    check("...and stays through new settings from the network and a restart",
          ks3.network_mode() == "network" and ks4.network_mode() == "network"
          and ks3.status["network_default"] == "full", str(ks3.status))

    # locked to split: the network through the VPN, the Internet direct
    ksd.nft_drop_tables()
    net_world()
    cfg, ks = on_network(locked=True, modes=["network"], default="network")
    svc.cfg, svc.ks = cfg, ks
    st, out = ks.status, chain("output")
    check("locked to network: in it, and not shown as a kill switch", cfg["armed"] and st["network_locked"] is True
          and st["network_mode"] == "network" and st["state"] == "dns-only" and "policy accept" in out, str(st))
    check("...the network's addresses go nowhere but into it", 'ip daddr 10.99.0.0/16' in out
          and "mesh off the network" in out, out)
    check("...no other mode: full, own, off", all("set by your network" in raised(ks.request_mode, m)
          for m in ("full", "own", "off")) and ks.network_mode() == "network")
    check("...Disarm and another connection are refused", "set by your network" in raised(svc._dispatch, "Disarm", None)
          and raised(svc._dispatch, "Arm", V("(s)", ("other-vpn",))) and "kiwi_ks" in tables())
    for key, val in (("bypass_subnets", "10.99.0.0/16"), ("allow_lan", "1"), ("vpn", "other-vpn"),
                     ("dns_mode", "custom"), ("trusted_node", "m1")):
        check(f"...{key} is refused", "set by your network" in
              raised(svc._dispatch, "SetPending", V("(ss)", (key, val))) and key not in cfg["pending"])
    net_file(locked=True, modes=["full"], default="full")
    ks.load_policy()
    ks.follow_policy()
    check("...and the network can lock it to full from there", ks.network_mode() == "full"
          and "policy drop" in chain("output"), str(ks.status))


def t_netchoice():
    """A managed computer whose person may pick between full and network."""
    net_world()
    v2_world()
    both = ["full", "network"]
    base = dict(POLICY2, locked=True, choice=True, modes=both)
    P = ksd.NetworkPolicy
    check("choice: read, and kept in the copy of the last good file", P.from_dict(base).choice is True
          and P.from_dict(P.from_dict(base).to_dict()).choice is True and "choice" not in P.from_dict(POLICY2).to_dict())
    for what, bad in (("not true or false", dict(base, choice="yes")), ("1 is not true", dict(base, choice=1)),
                      ("without a lock", dict(base, locked=False)), ("off as a choice", dict(base, modes=[*both, "off"]))):
        check(f"choice: {what} refuses the file", raised(P.from_dict, bad).startswith("choice:"), raised(P.from_dict, bad))
    check("...choice false is a plain lock", P.from_dict(dict(base, choice=False, modes=["full", "off"])).choice is False)

    cfg, ks = on_network(d=base)
    svc = ksd.Service.__new__(ksd.Service)
    svc.cfg, svc.ks, svc.conn = cfg, ks, None
    V = ksd.GLib.Variant

    def ask(mode):
        ks._chosen_at = -ksd.CHOOSE_SEC
        return raised(svc._dispatch, "ChooseMode", V("(s)", (mode,)))

    check("starts in the default, locked, with a choice", ks.network_mode() == "full" and ks.status["network_locked"] is True
          and ks.status["network_choice"] is True and "policy drop" in chain("output"), str(ks.status))
    check("anyone picks network: the Internet direct, the masters' ranges only through them", not ask("network")
          and ks.network_mode() == "network" and ks.status["state"] == "dns-only" and "policy accept" in chain("output")
          and "mesh off the network" in chain("output"), str(ks.status))
    check("...and full again: closed", not ask("full") and ks.network_mode() == "full" and "policy drop" in chain("output"))
    for m in ("off", "own", "split", ""):
        check(f"...{m or 'nothing'} is refused, for an admin as well", ask(m) and raised(ks.request_mode, m)
              and ks.network_mode() == "full" and "policy drop" in chain("output"), ask(m))
    check("...so are Disarm, an own VPN and the settings that open it", all(
          "set by your network" in raised(svc._dispatch, *a) for a in (
              ("Disarm", None), ("SetPending", V("(ss)", ("bypass_subnets", "0.0.0.0/0"))),
              ("SetPending", V("(ss)", ("vpn", "other-vpn"))), ("WriteSplit", V("(a{ss})", ({"vpn": "x", "split": "1"},)))))
          and raised(svc._dispatch, "Arm", V("(s)", ("other-vpn",))) and cfg["armed"])
    ks._chosen_at = -ksd.CHOOSE_SEC
    svc._dispatch("ChooseMode", V("(s)", ("network",)))
    n = len(FAKE["calls"])
    why = raised(svc._dispatch, "ChooseMode", V("(s)", ("full",)))
    check("two switches in a row: the second has to wait, and does no work", "a moment ago" in why
          and ks.network_mode() == "network" and len(FAKE["calls"]) == n, why)
    check("...asking for what is in force is not a switch", not raised(svc._dispatch, "ChooseMode", V("(s)", ("network",))))

    now = svc._dispatch("GetNetworkStatus", None).unpack()[0]
    check("what everyone may read: how it is protected and the choice", now["network_mode"] == "network"
          and now["network_choice"] is True and now["state"] == "dns-only" and now["enforcing"] is True, str(now))
    check("...no gateway, resolver, range or setting", set(now) <= set(ksd.EVERYONE_READS)
          and not any(x in str(now) for x in ("10.9.0.2", "10.99.0.1", "10.99.0.0", "home gateway")), str(now))
    real, asked = ksd.nft_present, []
    ksd.nft_present = lambda *a, **k: asked.append(1) or real(*a, **k)
    svc._everyone = None
    for _ in range(50):
        svc._dispatch("GetNetworkStatus", None)
    ksd.nft_present = real
    check("...fifty questions at once ask the kernel once", len(asked) == 1, str(len(asked)))
    ksd.nft_drop_tables()
    svc._everyone = None
    now = svc._dispatch("GetNetworkStatus", None).unpack()[0]
    check("...missing rules are said to everyone too", now["state"] == "unprotected" and now["enforcing"] is False, str(now))
    ks._loaded = None
    ks.sync()

    net_file(d=dict(base, default="network", prefer="b"))
    ks.load_policy()
    ks.follow_policy()
    ks2 = ksd.KillSwitch(ksd.Config(), None)
    ks2.load_policy()
    check("the pick stays through a new file and a restart", ks.network_mode() == ks2.network_mode() == "network")
    ask("full")
    check("...also when it is not the new default", ks.network_mode() == "full" and ks.status["network_default"] == "network")
    net_file(d=dict(base, choice=False, default="network"))
    ks.load_policy()
    ks.follow_policy()
    check("the network takes the choice back: its default at once, and no more picking", ks.network_mode() == "network"
          and "set by your network" in ask("full") and ks.status["network_choice"] is False, ask("full"))
    net_file(d=dict(base, default="network"))
    ks.load_policy()
    ks.follow_policy()
    check("the choice is allowed again: the person's last pick is back, not the default", ks.network_mode() == "full")
    net_file(d=dict(base, modes=["full"]))
    ks.load_policy()
    ks.follow_policy()
    check("one mode left: that one", ks.network_mode() == "full" and "set by your network" in ask("network"))

    net_file(d=base)
    ks.load_policy()
    ks.follow_policy()
    ksd.panic()
    ks3 = ksd.KillSwitch(ksd.Config(), None)
    ks3._notify = lambda: None
    ks3.load_policy()
    ks3.follow_policy()
    svc.cfg, svc.ks, ks = ks3.cfg, ks3, ks3
    check("after root's panic it stays off: only an admin brings it back", "an administrator" in ask("full")
          and ks3.network_mode() == "off" and "kiwi_ks" not in tables()
          and not raised(ks3.request_mode, "full") and "kiwi_ks" in tables(), ask("full"))
    for what, d in (("a network that does not lock it", dict(POLICY2)), ("no network", None)):
        net_file(d=d) if d else net_gone()
        ks3.load_policy()
        ks3.follow_policy()
        check(f"{what}: both calls are for administrators", "only administrators" in ask("network")
              and "only administrators" in raised(svc._dispatch, "GetNetworkStatus", None))


def t_netauto():
    """Auto-connect: the network's agent does it, the kill switch keeps the
    person's pick and says it in the status (docs/network-masters.md)."""
    net_world()
    v2_world()
    P, V = ksd.NetworkPolicy, ksd.GLib.Variant
    check("auto_connect: read, true and false, and kept in the copy of the last good file", all(
          P.from_dict(P.from_dict(dict(POLICY2, auto_connect=x)).to_dict()).auto_connect is x for x in (True, False))
          and P.from_dict(POLICY2).auto_connect is None and "auto_connect" not in P.from_dict(POLICY2).to_dict())
    for x in ("yes", 1, 0, "true", [], {}):
        check(f"auto_connect: {x!r} refuses the file",
              raised(P.from_dict, dict(POLICY2, auto_connect=x)).startswith("auto_connect: true or false"))

    def field(k="network_auto_connect"):
        return ks.status[k], svc._as_variant(svc._status()).unpack()[0][k]

    def says(pick, default):
        return field() == (pick, pick) and field("network_auto_default") == (default, default)

    def pick(on, who="Set"):
        ks._chosen_at = -ksd.CHOOSE_SEC
        return raised(svc._dispatch, f"{who}AutoConnect", V("(b)", (on,)))

    def send(d):
        net_file(d=d)
        ks.load_policy()
        ks.follow_policy()

    cfg, ks = on_network(d=POLICY2)
    svc = ksd.Service.__new__(ksd.Service)
    svc.cfg, svc.ks, svc.conn = cfg, ks, None
    check("a file without it (an agent that does not follow a pick): not offered, not taken",
          says("", "") and "does not offer" in pick(False) and cfg["network_auto"] == "", pick(False))

    theirs = dict(POLICY2, auto_connect=True)
    send(theirs)
    check("a person's own computer: offered, what the network set, no pick yet", says("", "on"), str(field()))
    rules, told, n = chain("output"), ks.notified, len(FAKE["calls"])
    check("off: kept, and said for the agent", not pick(False) and says("off", "on")
          and ksd.Config()["network_auto"] == "off", str(field()))
    check("...with a signal, so that the agent looks at once", ks.notified == told + 1)
    check("...no rule, resolver or connection is touched", chain("output") == rules
          and not [c for c in FAKE["calls"][n:] if c[0] in ("nmcli", "resolvectl") and
                   ("modify" in c or "up" in c or "down" in c or "dns" in c or "domain" in c)], str(FAKE["calls"][n:]))
    check("...the same pick again is nothing new", not pick(False) and ks.notified == told + 1)
    check("...someone without admin rights may not, on a computer that is not managed",
          "only administrators" in pick(True, "Choose") and says("off", "on"))
    send(dict(theirs, auto_connect=False, prefer="b"))
    check("the network's own setting changes: the pick stands", says("off", "off") and not pick(True) and says("on", "off"))
    pick(False)
    ks2 = ksd.KillSwitch(ksd.Config(), None)
    ks2.load_policy()
    check("...also after a restart", ks2.status["network_auto_connect"] == "off", str(ks2.status))

    managed = dict(POLICY2, auto_connect=True, locked=True, modes=["full"])
    send(managed)
    check("a managed computer: the network decides. No pick is said, whatever was picked before",
          says("", ""), f"{field()} {field('network_auto_default')}")
    check("...and none is taken, from an admin either", all(
          "set by your network home2" in pick(x, who) for x in (True, False) for who in ("Set", "Choose"))
          and cfg["network_auto"] == "off", pick(True))
    leaves = dict(managed, choice=True, modes=["full", "network"])
    send(leaves)
    check("...where the network leaves the tunnel to its person: offered, and the pick is back", says("off", "on"))
    now = svc._dispatch("GetNetworkStatus", None).unpack()[0]
    check("...anyone on it may read it", now["network_auto_connect"] == "off" and now["network_auto_default"] == "on", str(now))
    check("...and pick", not pick(True, "Choose") and says("on", "on"))
    check("...not again within two seconds", "a moment ago" in raised(
          svc._dispatch, "ChooseAutoConnect", V("(b)", (False,))) and says("on", "on"))
    cfg["network_aside"] = ks.policy_digest
    check("...nor after an administrator's panic", "turned the kill switch off" in pick(False, "Choose"))
    cfg["network_aside"] = ""

    real = cfg.save
    cfg.save = lambda: setattr(cfg, "last_save", False) or setattr(cfg, "unsaved", "settings could not be saved (disk full)")
    check("a pick that cannot be saved is refused and undone", "nothing was changed" in pick(False)
          and cfg["network_auto"] == "on" and says("on", "on"), str(cfg["network_auto"]))
    cfg.save, cfg.unsaved = real, ""
    net_gone()
    ks.load_policy()
    check("the network goes: the pick goes with it", cfg["network_auto"] == "" and says("", "")
          and not pick(True) and cfg["auto_connect"] is True and cfg["network_auto"] == "")
    with open(ksd.CONFIG_JSON) as fh:
        d = json.load(fh)
    with open(ksd.CONFIG_JSON, "w") as fh:
        json.dump(dict(d, network_auto="maybe"), fh)
    check("a hand-edited value that is neither on nor off counts as no pick", ksd.Config()["network_auto"] == "")


def t_rights():
    """The shipped bus policy on a real bus, seen by a person who is neither
    root nor in the admin group: what gets through, and what the command, the
    app's client and the Quick Settings toggle make of it."""
    if subprocess.run(["sh", "-c", "command -v dbus-daemon"], capture_output=True).returncode:
        print("  skip  (dbus-daemon not installed)")
        return
    import xml.etree.ElementTree as ET
    with open(os.path.join(HERE, "..", "data", "dbus", "eu.kiwinetwork.KillSwitch.conf")) as fh:
        shipped = fh.read()
    root = ET.fromstring(shipped)
    everyone = [r for p in root.iter("policy") if p.get("context") == "default" for r in p]
    check("the policy lets everyone make three calls, by name, and nothing else",
          sorted(r.get("send_member") or "ANY" for r in everyone)
          == ["ChooseAutoConnect", "ChooseMode", "GetNetworkStatus"]
          and all(r.tag == "allow" and r.get("send_interface") == ksd.BUS_NAME
                  and r.get("send_type") == "method_call" for r in everyone),
          str([r.attrib for r in everyone]))
    # In this namespace everybody is root, so root's right to call (not its
    # right to own the name) and the admin group's block are taken out.
    for p in list(root):
        if p.get("group"):
            root.remove(p)
        elif p.get("user") == "root":
            for r in [r for r in p if not r.get("own")]:
                p.remove(r)
    rules = "".join(ET.tostring(p, encoding="unicode") for p in root)
    conf = os.path.join(SCR, "bus.conf")
    with open(conf, "w") as fh:          # the system bus's own defaults, then ours
        fh.write('<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN" '
                 '"http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd"><busconfig>'
                 f'<type>session</type><listen>unix:path={SCR}/bus</listen><auth>EXTERNAL</auth>'
                 '<policy context="default"><allow user="*"/><deny own="*"/><deny send_type="method_call"/>'
                 '<allow send_type="signal"/><allow send_requested_reply="true" send_type="method_return"/>'
                 '<allow send_requested_reply="true" send_type="error"/><allow receive_type="method_call"/>'
                 '<allow receive_type="method_return"/><allow receive_type="error"/><allow receive_type="signal"/>'
                 '<allow send_destination="org.freedesktop.DBus" send_interface="org.freedesktop.DBus"/>'
                 f'</policy>{rules}</busconfig>')
    addr = f"unix:path={SCR}/bus"
    env = dict(os.environ, DBUS_SESSION_BUS_ADDRESS=addr, DBUS_SYSTEM_BUS_ADDRESS=addr, GIO_USE_VFS="local",
               KIWI_KILLSWITCH_BUS="--session", LAB_NETWORK_JSON=ksd.NETWORK_JSON, LAB_VPNS="own-wg:wireguard")
    bus = subprocess.Popen(["dbus-daemon", f"--config-file={conf}", "--nofork"], stderr=subprocess.DEVNULL)
    net_world()
    net_file(d=POLICY2, locked=True, choice=True, modes=["full", "network"])
    child = None

    def call(method, *args):
        r = subprocess.run(["gdbus", "call", "--session", "-d", ksd.BUS_NAME, "-o", ksd.OBJ_PATH,
                            "-m", f"{ksd.BUS_NAME}.{method}", *args], capture_output=True, text=True, env=env)
        return (r.stdout + r.stderr).strip()

    def until(cond, secs=8):
        end = time.time() + secs
        while time.time() < end and not cond(call("GetNetworkStatus")):
            time.sleep(0.2)
        return call("GetNetworkStatus")

    def cli(*args):
        r = subprocess.run(["bash", os.path.join(HERE, "..", "bin", "kiwi-killswitch"), *args],
                           capture_output=True, text=True, env=env)
        return r.returncode, r.stdout.strip(), r.stderr.strip()

    try:
        for _ in range(50):
            if os.path.exists(f"{SCR}/bus"):
                break
            time.sleep(0.1)
        child = subprocess.Popen([sys.executable, "-B", __file__, "_serve", "fast"], env=env)
        out = until(lambda o: "'network': <'home2'>" in o)
        check("a person without admin rights reads the network's status", "'network_choice': <true>" in out, out)
        methods = {m.name: m for m in ksd.Gio.DBusNodeInfo.new_for_xml(ksd.INTROSPECTION).interfaces[0].methods}
        sample = {"b": "true", "s": "''", "a{ss}": "{'name': 'x', 'vpn': 'x'}"}
        through = [n for n, m in methods.items()
                   if "AccessDenied" not in call(n, *[sample[a.signature] for a in m.in_args])]
        check(f"...of all {len(methods)} methods only those three get through",
              sorted(through) == ["ChooseAutoConnect", "ChooseMode", "GetNetworkStatus"], str(through))
        rc, out, err = cli("status")
        check("CLI status works, with less in it", rc == 0 and "network_mode = full" in out
              and "network_dns" not in out and "network_gateways" not in out, out + err)
        rc, out, err = cli("mode")
        check("CLI mode offers the two modes, no own VPN and no off", rc == 0 and "mode full" in out
              and "mode network" in out and "arm <name>" not in out and "mode off" not in out, out + err)
        rc, out, err = cli("mode", "network")
        check("CLI mode network switches", rc == 0 and "only the network" in out.splitlines()[0]
              and "'network_mode': <'network'>" in call("GetNetworkStatus"), out + err)
        time.sleep(ksd.CHOOSE_SEC)
        for args, want in ((("mode", "off"), "set by your network"), (("disarm",), "only administrators"),
                           (("set", "allow_lan", "1"), "only administrators"), (("config",), "only administrators")):
            rc, out, err = cli(*args)
            check(f"CLI {' '.join(args)}: refused, in words, exit 1", rc == 1 and want in err and "GDBus" not in err, f"{rc} {out} {err}")
        r = subprocess.run([sys.executable, "-B", "-P", "-c", """
import sys, time
from gi.repository import Gio, GLib
from kiwi_killswitch.core.daemon import AdminsOnly, Daemon
d = Daemon(Gio.bus_get_sync(Gio.BusType.SESSION, None))
st = d.status(); print(d.limited, st["network_mode"], "network_dns" in st)
d.set_mode("full"); print(d.status()["network_mode"])
"""], capture_output=True, text=True, env=dict(env, PYTHONPATH=os.path.join(HERE, "..", "src")))
        check("the app's client finds out by itself, and switches", r.stdout.split() == ["True", "network", "False", "full"],
              r.stdout + r.stderr)
        if subprocess.run(["sh", "-c", "command -v gjs"], capture_output=True).returncode == 0:
            time.sleep(ksd.CHOOSE_SEC)
            r = subprocess.run(["gjs", "-m", os.path.join(HERE, "extension_smoke.js"), ext_dir(), "limited"],
                               env=env, capture_output=True, text=True, timeout=90)
            for ln in r.stdout.splitlines():
                if ln.startswith(("  ok", "  FAIL")):
                    print(ln)
                    RESULTS["ok" if ln.startswith("  ok") else "fail"] += 1
            check("the extension ran to the end without admin rights", "END" in r.stdout.splitlines(),
                  (r.stderr or r.stdout)[-800:])
        net_gone()
        out = until(lambda o: "only administrators" in o)
        rc, _out, err = cli("status")
        check("no network: nothing for everyone, and the command says why", "only administrators" in out
              and rc == 1 and "only administrators can see" in err, f"{out} | {rc} {err}")
    finally:
        for p in (child, bus):
            if p:
                p.kill()
                p.wait()


def t_forall():
    """One copy of the app and the extension for everybody on the computer:
    the root half of install.sh with a stand-in /usr/local and /etc."""
    repo = os.path.realpath(os.path.join(HERE, ".."))
    stub = os.path.join(SCR, "stubs")
    os.makedirs(stub, exist_ok=True)
    for c in ("busctl", "systemctl", "gnome-extensions", "gtk-update-icon-cache", "update-desktop-database", "nft"):
        with open(os.path.join(stub, c), "w") as fh:
            fh.write(f'#!/bin/sh\necho "{c} $*" >> "{SCR}/stub-calls"\nexit 0\n')
        os.chmod(os.path.join(stub, c), 0o755)
    keep = {f: open(f).read() for f in ("/etc/group", "/etc/passwd")}
    sh("mount", "-t", "tmpfs", "t", os.path.realpath("/usr/local"))
    sh("mount", "-t", "tmpfs", "t", "/etc")
    sh("mount", "-t", "tmpfs", "t", "/run")   # the installer keeps the previous version there
    for f, text in keep.items():
        with open(f, "w") as fh:
            fh.write(text)
    if not (os.access("/usr/local", os.W_OK) and not os.path.exists("/etc/systemd")):
        check("a stand-in /usr/local and /etc", False)
        return
    home = os.path.join(SCR, "home")
    env = dict(os.environ, HOME=home, XDG_DATA_HOME=f"{home}/.local/share", XDG_CONFIG_HOME=f"{home}/.config",
               PATH=f"{stub}:/usr/sbin:/usr/bin", USER="root")
    flag, uuid, app = "/etc/kiwi-killswitch/gui-for-all", "kiwi-killswitch@kiwi-network.eu", "eu.kiwinetwork.KiwiKillSwitch"

    def files(lib, binary, data):
        return [f"{lib}/kiwi_killswitch/ui/app.py", f"{lib}/data/kiwi-killswitch.svg", binary,
                f"{data}/gnome-shell/extensions/{uuid}/extension.js", f"{data}/gnome-shell/extensions/{uuid}/metadata.json",
                f"{data}/applications/{app}.desktop", f"{data}/icons/hicolor/scalable/apps/{app}.svg"]
    everybody = files("/usr/local/lib/kiwi-killswitch", "/usr/local/bin/kiwi-killswitch-settings", "/usr/local/share")
    mine = files(f"{home}/.local/lib/kiwi-killswitch", f"{home}/.local/bin/kiwi-killswitch-settings", f"{home}/.local/share")

    def there(paths):
        return [os.path.exists(p) for p in paths]

    def inst(scope, *a, mask=0o022):
        r = subprocess.run(["bash", os.path.join(repo, "install.sh"), *a], capture_output=True, text=True, cwd="/",
                           env=dict(env, KIWI_SCOPE=scope, KIWI_GUI="1"), preexec_fn=lambda: os.umask(mask))
        return r.returncode, r.stdout + r.stderr

    rc, out = inst("system", "install")
    check("root half as always: no app in /usr/local", rc == 0 and not any(there(everybody))
          and os.path.exists("/usr/local/sbin/kiwi-killswitchd"), out[-500:])
    rc, out = inst("user", "install")
    check("a person's own copy, as always", rc == 0 and all(there(mine)), out[-500:])
    open(flag, "w").close()
    rc, out = inst("system", "update", mask=0o077)
    check("with gui-for-all: the app, its launcher, its icon and the extension for everybody",
          rc == 0 and all(there(everybody)), f"{there(everybody)} {out[-500:]}")
    closed = [os.path.join(d, n) for top in ("/usr/local/lib", "/usr/local/share", "/usr/local/bin")
              for d, ds, fs in os.walk(top) for n in ds + fs
              if os.stat(os.path.join(d, n)).st_mode & (0o055 if n in ds else 0o044) != (0o055 if n in ds else 0o044)
              or os.stat(os.path.join(d, n)).st_mode & 0o022]
    check("...everyone can read it, only root can write it, with a strict umask as well", not closed, str(closed[:6]))
    text = open("/usr/local/bin/kiwi-killswitch-settings").read()
    line = next((ln for ln in text.splitlines() if ln.startswith("export PYTHONPATH=")), "")
    got = subprocess.run(["bash", "-c", f"{line}; echo \"$PYTHONPATH\""], capture_output=True, text=True,
                         env=dict(os.environ, PYTHONPATH="/theirs")).stdout.strip()
    check("...the launcher runs that copy", got == "/usr/local/lib/kiwi-killswitch:/theirs"
          and "$HOME" not in text and home not in text and os.access("/usr/local/bin/kiwi-killswitch-settings", os.X_OK), text)
    r = subprocess.run([sys.executable, "-P", "-c", "from kiwi_killswitch import INFO; print(INFO.stock_icon)"], cwd="/",
                       env=dict(env, PYTHONPATH="/usr/local/lib/kiwi-killswitch"), capture_output=True, text=True)
    check("...and finds its icon there", r.stdout.strip() == os.path.realpath("/usr/local/lib/kiwi-killswitch/data/kiwi-killswitch.svg"), r.stdout + r.stderr)
    choice = f"{home}/.config/kiwi-killswitch/settings.json"
    os.makedirs(os.path.dirname(choice), exist_ok=True)
    with open(choice, "w") as fh:
        fh.write("{}")
    open(f"{SCR}/stub-calls", "w").close()
    rc, out = inst("user", "update")
    calls = open(f"{SCR}/stub-calls").read()
    check("the person's copy, which would hide it, goes at their next update", rc == 0 and not any(there(mine))
          and all(there(everybody)) and "removed your own copy" in out and os.path.exists(choice), out[-500:])
    check("...the extension is not switched off by that", "gnome-extensions disable" not in calls, calls)
    rc, out = inst("user", "install")
    check("...and none comes back", rc == 0 and not any(there(mine)) and "nothing to install" in out, out[-300:])
    rc, out = inst("user", "uninstall")
    check("...a person's uninstall leaves everybody's alone", rc == 0 and all(there(everybody))
          and "gnome-extensions disable" not in open(f"{SCR}/stub-calls").read(), out[-300:])
    old = "/usr/local/lib/kiwi-killswitch/kiwi_killswitch/gone.py"
    open(old, "w").close()
    inst("system", "update")
    check("an update replaces the whole package", not os.path.exists(old) and all(there(everybody)))
    os.remove(flag)
    rc, out = inst("system", "update")
    check("gui-for-all goes: so do its files, the rest of /usr/local stays", rc == 0 and not any(there(everybody))
          and os.path.exists("/usr/local/bin/kiwi-killswitch") and os.path.isdir("/usr/local/share"), out[-400:])
    open(flag, "w").close()
    inst("system", "install")
    rc, out = inst("system", "uninstall", "--purge")
    check("uninstall takes everybody's copy too, and keeps the managers' file", rc == 0 and not any(there(everybody))
          and os.path.exists(flag) and "Kept " + flag in out, out[-400:])

    # an update from before 0.8.2 while the old daemon still saves: a file it
    # renames under the sweep, and its last save (0644) at the restart
    inst("system", "install")
    conf = "/etc/kiwi-killswitch/config.json"
    stubs = {c: open(os.path.join(stub, c)).read() for c in ("chmod", "systemctl") if os.path.exists(os.path.join(stub, c))}

    def stand_in(c, text):
        with open(os.path.join(stub, c), "w") as fh:
            fh.write(text)
        os.chmod(os.path.join(stub, c), 0o755)
    stand_in("systemctl", f'#!/bin/sh\necho "systemctl $*" >> "{SCR}/stub-calls"\n'
                          f'[ "$1" = restart ] && {shutil.which("chmod")} 644 {conf}\nexit 0\n')
    rc, out = inst("system", "update")
    mode = oct(os.stat(conf).st_mode & 0o777)
    check("an update while the old daemon saves: its last save at the restart (0644) is root's alone too",
          rc == 0 and mode == "0o600" and "systemctl restart kiwi-killswitchd.service"
          in open(f"{SCR}/stub-calls").read(), f"{rc} {mode} {out[-300:]}")
    with open(conf + ".tmp", "w") as fh:
        fh.write("{}\n")
    stand_in("chmod", '#!/bin/sh\ncase "$2" in *.tmp) echo "chmod: cannot access $2" >&2; exit 1;; esac\n'
                      f'exec {shutil.which("chmod")} "$@"\n')
    restarts = open(f"{SCR}/stub-calls").read().count("systemctl restart kiwi-killswitchd.service")
    rc, out = inst("system", "update")
    check("...a file it renames between the test and chmod stops nothing: the update goes on to the restart",
          rc == 0 and open(f"{SCR}/stub-calls").read().count("systemctl restart kiwi-killswitchd.service")
          == restarts + 1, f"{rc} {out[-300:]}")
    os.remove(conf + ".tmp")
    for c in ("chmod", "systemctl"):
        if c in stubs:
            stand_in(c, stubs[c])
        else:
            os.remove(os.path.join(stub, c))

    # `kiwi-killswitch panic` as root, the daemon silent, no sudo, doas, run0
    # or pkexec: it runs the daemon's --panic itself (a stand-in here)
    os.makedirs("/usr/local/sbin", exist_ok=True)
    with open("/usr/local/sbin/kiwi-killswitchd", "w") as fh:
        fh.write(f'#!/bin/sh\necho "$*" > "{SCR}/panic-args"\n')
    os.chmod("/usr/local/sbin/kiwi-killswitchd", 0o755)
    bare = os.path.join(SCR, "bare")
    os.makedirs(bare, exist_ok=True)
    os.symlink(shutil.which("python3"), os.path.join(bare, "python3"))
    r = subprocess.run([shutil.which("bash"), os.path.join(repo, "bin", "kiwi-killswitch"), "panic"],
                       capture_output=True, text=True,
                       env={"PATH": bare, "HOME": home, "KIWI_KILLSWITCH_BUS": "--session",
                            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={SCR}/no-bus"})
    said = open(f"{SCR}/panic-args").read().strip() if os.path.exists(f"{SCR}/panic-args") else ""
    check("panic as root with the daemon silent and no way to root: --panic runs all the same",
          os.geteuid() == 0 and r.returncode == 0 and said == "--panic", f"{r.returncode} {said!r} {r.stderr[-300:]}")


def t_netown():
    """A network's file adds its modes; unless it locks the computer, the
    person's own VPN, nodes and DNS stay, as `own`."""
    peer = Peer()
    try:
        real = lan(peer)
        net_world()
        FAKE["all"].append("own-wg:wireguard")
        FAKE["show"][("wireguard.peers", "own-wg")] = \
            "wireguard.peers:KEY= allowed-ips=0.0.0.0/0 endpoint=198.51.100.7:51820"
        mine = {"name": "m1", "ip": "10.9.0.2", "mac": real, "dns": "10.9.0.2"}
        cfg, ks = fresh(vpn="own-wg", trusted_node="m1")
        cfg["nodes"] = [mine]
        cfg.save()
        net_file()                         # the file's gateway: same address, MACs it does not have
        ks.load_policy()
        ks.follow_policy()
        svc = ksd.Service.__new__(ksd.Service)
        svc.cfg, svc.ks, svc.conn = cfg, ks, None
        V = ksd.GLib.Variant
        check("full: the network's gateways, not the person's node "
              "(m1 answers on this LAN, the file lists other MACs)",
              ks.status["state"] == "blocking" and ks.status["node"] == "", str(ks.status))
        refused = [k for k, v in (("vpn", "own-wg"), ("mode", "full"), ("trusted_node", "m1"),
                                  ("auto_node", "0"), ("dns_mode", "tunnel"), ("dns_custom", "9.9.9.9"),
                                  ("dns_dot", "0"), ("dns_search", "~lan"))
                   if raised(svc._dispatch, "SetPending", V("(ss)", (k, v)))]
        check("unlocked: every one of the person's own settings can be staged", not refused, str(refused))
        svc._dispatch("Revert", None)

        FAKE["active"] = ["kiwi-home:wireguard:"]      # the network's connection is up
        FAKE["calls"].clear()
        ks.request_mode("own")
        st = ks.status
        check("own: the kill switch as without a network — the person's VPN and node",
              st["network_mode"] == "own" and st["mode"] == "full" and st["vpn"] == "own-wg"
              and st["state"] == "trusted-node" and st["node"] == "m1"
              and st["detail"].startswith("trusted node m1") and st["network"] == "home", str(st))
        check("...the network's connection is brought down once, and does not start by itself",
              len(nm("down")) == 1 and NM["kiwi-home"]["connection.autoconnect"] == "no"
              and named_only())
        got = probe(peer, [("internet", socket.AF_INET, "203.0.113.9")])
        check("...traffic goes to the person's node", "internet" in got, str(got))

        FAKE["active"] = []
        for k, v in (("trusted_node", ""), ("dns_mode", "custom"), ("dns_custom", "9.9.9.9")):
            svc._dispatch("SetPending", V("(ss)", (k, v)))
        FAKE["calls"].clear()
        svc._dispatch("Apply", None)
        out = chain("output")
        check("own: the person's own VPN's server is the one permitted, the network's is not",
              "198.51.100.7 udp dport 51820" in out and "10.9.0.2 udp dport 51820" not in out, out)
        check("...the person's own DNS choice is used (a resolver they chose)",
              'ip daddr 9.9.9.9 udp dport 53 accept comment "resolver"' in out
              and ks.status["dns_path"] == "custom" and resolvectl("dns", "lan0", "9.9.9.9"),
              f"{ks.status['dns_path']} {out}")
        got = probe(peer, [("network-endpoint", socket.AF_INET, "10.9.0.2")])
        check("...and nothing reaches the network's server in own", not got, str(got))
        check("...blocking until own-wg is up, as without a network",
              ks.status["state"] == "blocking" and ks.status["vpn"] == "own-wg", str(ks.status))

        FAKE["calls"].clear()
        ks.conn._asked_up = 0.0     # the first full, a second ago, asked already: rate limit
        ks.request_mode("full")
        out = chain("output")
        check("own → full: the network's server again, not the person's",
              "10.9.0.2 udp dport 51820" in out and "198.51.100.7" not in out
              and ks.status["vpn"] == "kiwi-home" and ks.status["network_mode"] == "full", out)
        check("...the network's connection may start by itself again and is asked up",
              NM["kiwi-home"]["connection.autoconnect"] == "yes" and len(nm("up")) == 1)
        check("...and the person's settings are still theirs, for the next own",
              cfg["dns_mode"] == "custom" and cfg["dns_custom"] == "9.9.9.9" and cfg["vpn"] == "own-wg")

        net_file(gateways=[dict(POLICY["gateways"][0], macs=[real])])
        ks.load_policy()
        ks.follow_policy()
        check("full with the file's gateway on this LAN: it stands in", ks.status["state"] == "trusted-node"
              and ks.status["node"] == "home gateway", str(ks.status))
        ks.request_mode("own")
        check("...but not in own: there only the person's nodes count (none now)",
              ks.status["state"] == "blocking" and ks.status["node"] == "", str(ks.status))
        ks.request_mode("network")
        check("own → network → own round trip: network is the network's",
              ks.status["network_mode"] == "network" and ks.status["state"] == "dns-only")
        svc._dispatch("Arm", V("(s)", ("other-vpn",)))
        check("Arm(<a connection of yours>) is what it always was: own, protecting it",
              ks.network_mode() == "own" and cfg["vpn"] == "other-vpn"
              and ks.status["vpn"] == "other-vpn", str(ks.status))

        net_file(modes=["full", "network"])           # the file offers no off
        ks.load_policy()
        ks.follow_policy()
        check("off stays the person's even when the file does not list it",
              not raised(ks.request_mode, "off") and ks.network_mode() == "off"
              and not cfg["armed"] and "kiwi_ks" not in tables())
        svc._dispatch("Arm", V("(s)", ("",)))
        check("...and Arm('') from off is the network's default", ks.network_mode() == "full")
        ks.request_mode("own")
        cfg2 = ksd.Config()
        ks2 = ksd.KillSwitch(cfg2, None)
        ks2._notify = lambda: None
        ks2.load_policy()
        ks2.follow_policy()
        check("own is kept across a restart", ks2.network_mode() == "own" and cfg2["armed"]
              and ks2.status["vpn"] == "other-vpn")

        # bug seen on the test box: disarmed, file removed, status kept the network's vpn
        ks.request_mode("off")
        check("off: the status names the network's connection", ks.status["vpn"] == "kiwi-home")
        net_gone()
        ks.load_policy()
        ks.follow_policy()
        check("the file goes while off: the status names the person's connection at once",
              ks.status["vpn"] == "other-vpn" and ks.status["network"] == ""
              and ks.status["mode"] == "full", str(ks.status))
        svc._dispatch("SetPending", V("(ss)", ("vpn", "own-wg")))
        svc._dispatch("Apply", None)
        check("...and so does a connection applied while disarmed (seen on the test box)",
              ks.status["vpn"] == "own-wg" and not cfg["armed"], str(ks.status))
    finally:
        peer.close()


def t_netsettings():
    """Every setting in SETTABLE, in each case: no file (as 0.2.5), own, full,
    network, locked (to full). Staged through the real D-Bus handler, applied,
    and checked where it acts: the loaded ruleset, resolved, policy rules, the
    daemon's timers. docs/network.md, "Which setting applies where", is this
    table in words."""
    peer = Peer()
    orig_doh = ksd.Resolver._doh_query
    try:
        real = lan(peer)
        sh("ip", "link", "add", "nic1", "type", "dummy")
        sh("ip", "link", "set", "nic1", "up")
        fake_physical("lan0", "nic1")
        mine = {"name": "m1", "ip": "10.9.0.2", "mac": real, "dns": "10.9.0.2"}
        # both VPNs name their servers by hostname, so the DoH settings show
        answers = {"own.example": ["198.51.100.7"], "vpn.home.example": ["198.51.100.9"]}
        ksd.Resolver._doh_query = lambda self, server, verify, name, qtype: \
            answers.get(name, []) if qtype == 1 else []
        V = ksd.GLib.Variant
        CASES = ("none", "own", "full", "network", "locked")

        def world():
            net_world()
            FAKE["all"].append("own-wg:wireguard")
            FAKE["show"][("wireguard.peers", "own-wg")] = \
                "wireguard.peers:KEY= allowed-ips=0.0.0.0/0 endpoint=own.example:51820"
            FAKE["show"][("wireguard.peers", "kiwi-home")] = \
                "wireguard.peers:KEY= allowed-ips=0.0.0.0/0 endpoint=vpn.home.example:51820"

        def setup(case, exit, pre):
            world()
            cfg, ks = fresh(**dict(dict(vpn="own-wg", nodes=[mine], trusted_node=""), **pre))
            if case == "none":
                ks.arm()
            else:
                net_file(default="network" if case == "network" else "full",
                         locked=case == "locked",
                         gateways=[dict(POLICY["gateways"][0],
                                        macs=[real] if exit else ["02:00:00:00:00:01"])])
                ks.load_policy()
                if case == "own":
                    ks.request_mode("own")
                else:
                    ks.follow_policy()
            svc = ksd.Service.__new__(ksd.Service)
            svc.cfg, svc.ks, svc.conn = cfg, ks, None
            return cfg, ks, svc

        def teardown(ks):
            ks._cancel_watchdog()
            ks._cancel_deadman()
            if ks.conn._retry:
                ksd.GLib.source_remove(ks.conn._retry)
                ks.conn._retry = 0
            ks._del_mgmt_routes()
            ksd.nft_drop_tables()

        def has(*s):
            return lambda c: all(x in c["rs"] for x in s)

        def lacks(*s):
            return lambda c: not any(x in c["rs"] for x in s)

        def both(*f):
            return lambda c: all(g(c) for g in f)

        def node_is(name):
            return lambda c: c["ks"].status["node"] == name

        def called(*cmd):
            return lambda c: list(cmd) in c["calls"]

        def never(word):
            return lambda c: not any(word in " ".join(x) for x in c["calls"] if x[0] == "resolvectl")

        def armed_deadman(c):
            c["svc"]._dispatch("Arm", V("(s)", ("",)))
            return c["ks"]._deadman_timer != 0

        def instant(c):
            c["svc"]._dispatch("SetPending", V("(ss)", ("allow_in_ports", "2223")))
            return c["cfg"]["allow_in_ports"] == "2223" and not c["cfg"]["pending"]

        def fwd_net(c):
            fwd = c["rs"].partition("chain forward")[2]
            return "mesh off the network" in fwd and "the network's resolvers only" in fwd

        A, I, M, R = "applies", "the network decides it", "has nothing to act on here", "refused"
        ROWS = [  # key, value, setup settings, a gateway on the LAN?, {case: (kind, check)}
            ("vpn", "own-wg", {"vpn": ""}, False,
             {"none": (A, has("198.51.100.7")), "own": (A, has("198.51.100.7")),
              "full": (I, both(lacks("198.51.100.7"), has("198.51.100.9"))),
              "network": (I, lacks("198.51.100.7")), "locked": R}),
            ("mode", "node", {}, False,
             {"none": (A, has("force dns to the node")), "own": (A, has("force dns to the node")),
              "full": (I, both(has("ks-drop-out"), lacks("force dns"))),
              "network": (I, both(has("mesh off the network"), lacks("force dns"))), "locked": R}),
            ("trusted_node", "m1", {}, True,
             {"none": (A, node_is("m1")), "own": (A, node_is("m1")),
              "full": (I, node_is("home gateway")), "network": (I, node_is("home gateway")),
              "locked": R}),
            ("auto_node", "1", {}, True,
             {"none": (A, node_is("m1")), "own": (A, node_is("m1")),
              "full": (I, node_is("home gateway")), "network": (I, node_is("home gateway")),
              "locked": R}),
            ("auto_connect", "1", {"vpn": "own-wg"}, False,
             dict({c: (A, called("nmcli", "-w", "0", "connection", "up", "id", "own-wg")) for c in ("none", "own")},
                  **{c: (I, lambda c: not any("own-wg" in x and "up" in x for x in c["calls"]))
                     for c in ("full", "network")}, locked=R)),
            ("dns_mode", "custom", {"dns_custom": "9.9.9.9"}, False,
             {"none": (A, has('9.9.9.9 udp dport 53 accept comment "resolver"')),
              "own": (A, has('9.9.9.9 udp dport 53 accept comment "resolver"')),
              # (9.9.9.9 is a default DoH server too: only a DNS rule counts)
              "full": (I, lacks("9.9.9.9 udp dport 53")),
              "network": (I, lacks("9.9.9.9 udp dport 53")), "locked": R}),
            ("dns_custom", "9.9.9.9", {"dns_mode": "custom"}, False,
             {"none": (A, has('9.9.9.9 udp dport 53 accept comment "resolver"')),
              "own": (A, has('9.9.9.9 udp dport 53 accept comment "resolver"')),
              # (9.9.9.9 is a default DoH server too: only a DNS rule counts)
              "full": (I, lacks("9.9.9.9 udp dport 53")),
              "network": (I, lacks("9.9.9.9 udp dport 53")), "locked": R}),
            ("dns_dot", "1", {"dns_mode": "custom", "dns_custom": "9.9.9.9"}, False,
             {"none": (A, called("resolvectl", "dnsovertls", "lan0", "yes")),
              "own": (A, called("resolvectl", "dnsovertls", "lan0", "yes")),
              "full": (I, never("dnsovertls lan0 yes")), "network": (I, never("dnsovertls lan0 yes")),
              "locked": R}),
            ("dns_search", "~lan", {"dns_mode": "custom", "dns_custom": "9.9.9.9"}, False,
             {"none": (A, called("resolvectl", "domain", "lan0", "~.", "~lan")),
              "own": (A, called("resolvectl", "domain", "lan0", "~.", "~lan")),
              "full": (I, never("~lan")), "network": (I, never("~lan")), "locked": R}),
            ("bypass_subnets", "172.30.0.0/16", {}, False,
             dict({c: (A, has('ip daddr 172.30.0.0/16 accept comment "bypass"'))
                   for c in CASES[:4]}, locked=R)),
            ("allow_lan", "1", {}, False,
             dict({c: (A, has('ip daddr 10.9.0.0/24 accept comment "bypass"'))
                   for c in CASES[:4]}, locked=R)),
            ("allow_in_ports", "2222", {}, False,
             dict({c: (A, has("tcp dport 2222 accept")) for c in CASES},
                  network=(M, lacks("chain input")))),
            ("mgmt_subnets", "172.31.0.0/16", {}, False,
             dict({c: (A, both(has('ip daddr 172.31.0.0/16 accept comment "mgmt"'),
                               lambda c: "to 172.31.0.0/16 lookup main" in c["rules"]))
                   for c in CASES[:4]},
                  locked=(A, both(has("ip daddr 172.31.0.0/16 tcp sport 22 ct state established "
                                      "ct direction reply accept"), lacks('comment "mgmt"'))))),
            ("strict_input", "1", {"trusted_node": "m1"}, True,
             dict({c: (A, has("ct state established,related iifname")) for c in CASES},
                  network=(M, lacks("chain input")))),
            ("hardening", "standard", {}, False,
             dict({c: (A, lacks("chain forward")) for c in CASES[:4]}, locked=R)),
            ("hardening", "paranoid", {}, False,
             dict({c: (A, has("table netdev")) for c in CASES},
                  network=(M, both(lacks("table netdev"), has("chain forward"))))),
            ("hardening", "strict", {"hardening": "standard"}, False,
             dict({c: (A, has("chain forward")) for c in CASES}, network=(A, fwd_net))),
            ("hardening_confirmed", "1", {"hardening": "paranoid"}, False,
             dict({c: (A, lambda c: c["timer_before"] != 0 and c["ks"]._hard_timer == 0)
                   for c in CASES},
                  network=(M, lambda c: c["timer_before"] == 0 and c["ks"]._hard_timer == 0))),
            ("hardening_confirm_sec", "20", {"hardening": "paranoid"}, False,
             dict({c: (A, lambda c: c["cfg"]["hardening_confirm_sec"] == "20"
                       and c["ks"]._hard_timer != 0) for c in CASES},
                  network=(M, lambda c: c["ks"]._hard_timer == 0))),
            ("instant_apply", "1", {}, False, {c: (A, instant) for c in CASES}),
            ("developer_mode", "1", {"deadman_sec": 60}, False,
             dict({c: (A, armed_deadman) for c in CASES[:4]}, locked=R)),
            ("deadman_sec", "60", {"developer_mode": True}, False,
             dict({c: (A, armed_deadman) for c in CASES[:4]}, locked=R)),
            ("doh_servers", "203.0.113.53", {}, False,
             dict({c: (A, has("ip daddr 203.0.113.53 tcp dport 443")) for c in CASES[:4]},
                  network=(M, lacks("203.0.113.53")), locked=R)),
            ("doh_path", "/q", {}, False,
             dict({c: (A, lambda c: c["cfg"]["doh_path"] == "/q") for c in CASES[:4]},
                  network=(M, lambda c: c["cfg"]["doh_path"] == "/q"), locked=R)),
        ]
        done = set()
        for key, value, pre, exit, expect in ROWS:
            done.add(key)
            for case in CASES:
                e = expect[case]
                cfg, ks, svc = setup(case, exit, pre)
                timer_before = ks._hard_timer
                FAKE["calls"].clear()
                why = raised(svc._dispatch, "SetPending", V("(ss)", (key, value)))
                if e == R:
                    # the network's file has no DoH setting: the default is
                    # used there, and the reason says so, not "set by"
                    said = ("the default is used" if key in ("doh_servers", "doh_path")
                            else "set by your network")
                    check(f"{key}={value} — {case}: refused, with the reason",
                          said in why and key not in cfg["pending"], why)
                else:
                    kind, pred = e
                    if not why:
                        svc._dispatch("Apply", None)
                    c = {"rs": sh("nft", "list", "ruleset"), "calls": list(FAKE["calls"]),
                         "rules": sh("ip", "rule"), "ks": ks, "cfg": cfg, "svc": svc,
                         "timer_before": timer_before}
                    good = not why and pred(c)
                    check(f"{key}={value} — {case}: {kind}", good,
                          why or f"{ks.status.get('state')} {ks.status.get('detail')}")
                teardown(ks)
        check("every setting in SETTABLE is in the table", done == set(ksd.SETTABLE),
              str(set(ksd.SETTABLE) - done))
        cfg, ks, svc = setup("full", False, {"developer_mode": True, "deadman_sec": 60})
        svc._dispatch("SetMode", V("(s)", ("off",)))
        off = ks._deadman_timer
        svc._dispatch("SetMode", V("(s)", ("network",)))
        check("deadman: picking a mode from off is arming, and starts it as Arm does",
              off == 0 and ks._deadman_timer != 0)
        teardown(ks)
    finally:
        ksd.Resolver._doh_query = orig_doh
        peer.close()


def t_ownsplit():
    """The person's own VPN with "Only its networks": its networks through it,
    the Internet direct, its domains to its resolver — the connection itself
    never changed. Without a network, in `own`, and refused when locked."""
    peer = Peer()
    V = ksd.GLib.Variant

    def corp_world():
        FAKE["active"] = ["corp:wireguard:corp"]
        for name in ("corp:wireguard", "privacy:wireguard"):
            if name not in FAKE["all"]:
                FAKE["all"].append(name)
        FAKE["show"].update({
            ("IP4.ADDRESS,IP6.ADDRESS,IP4.GATEWAY", "corp"): "IP4.ADDRESS[1]:10.50.0.2/16",
            ("wireguard.peers", "corp"):
                "wireguard.peers:K= allowed-ips=10.50.0.0/16;10.51.0.0/16 endpoint=10.9.0.2:51820",
            ("IP4.DNS,IP6.DNS", "corp"): "IP4.DNS[1]:10.50.0.53",
            ("ipv4.dns-search,ipv6.dns-search,IP4.DOMAIN,IP6.DOMAIN", "corp"):
                "ipv4.dns-search:~corp\nipv6.dns-search:\nIP4.DOMAIN[1]:corp.example"})

    def corp_up():
        sh("ip", "link", "set", "corp", "up")
        sh("ip", "route", "add", "10.51.0.0/16", "dev", "corp")
        FAKE["active"] = ["corp:wireguard:corp"]

    def corp_down():
        sh("ip", "link", "set", "corp", "down")
        FAKE["active"] = []

    try:
        lan(peer)
        peer.run("ip", "addr", "add", "10.51.0.9/32", "dev", "peer0")    # corp's, if it leaked
        sh("ip", "link", "add", "corp", "type", "wireguard")
        sh("ip", "addr", "add", "10.50.0.2/16", "dev", "corp")
        corp_up()
        FAKE["all"], FAKE["show"] = [], {}
        corp_world()
        cfg, ks = fresh(vpn="corp")
        svc = ksd.Service.__new__(ksd.Service)
        svc.cfg, svc.ks, svc.conn = cfg, ks, None
        ks.arm()
        st = ks.status
        check("the kill switch with a VPN that carries only its networks says so, not 'protected'",
              st["state"] == "blocking" and "carries only its own networks" in st["detail"]
              and "Only its networks" in st["detail"] and not st["split"], str(st))
        got = probe(peer, [("internet", socket.AF_INET, "203.0.113.9")])
        check("...and the Internet is blocked, as it says", not got, str(got))

        FAKE["calls"].clear()
        svc._dispatch("WriteSplit", V("(a{ss})", ({"vpn": "corp", "split": "1"},)))
        st = ks.status
        check("Only its networks: not a kill switch, and not shown as one",
              st["state"] == "dns-only" and st["mode"] == "split" and st["split"] is True
              and "only corp's networks through it" in st["detail"], str(st))
        check("...the card is let out where everything was blocked: NetworkManager is asked "
              "once to re-test the Internet", nm_rechecks(ks) == 1, str(FAKE["calls"]))
        ks.sync()
        check("...and not again while it stays that way", nm_rechecks(ks) == 1)
        check("...its networks from the connection: its peer's allowed-ips and its routes",
              st["split_subnets"].split() == ["10.50.0.0/16", "10.51.0.0/16"], st["split_subnets"])
        check("...its domains from the connection: saved and handed out",
              st["split_domains"].split() == ["corp", "corp.example"], st["split_domains"])
        got = probe(peer, [("internet", socket.AF_INET, "203.0.113.9")])
        check("...the Internet goes direct", "internet" in got, str(got))
        check("...only its domains to its resolver, on its link; the LAN's DNS untouched",
              resolvectl("dns", "corp", "10.50.0.53") and resolvectl("domain", "corp", "~corp", "~corp.example")
              and resolvectl("default-route", "corp", "no")
              and not any(c[:2] == ["resolvectl", "default-route"] and c[2] != "corp"
                          for c in FAKE["calls"]), str(FAKE["calls"]))
        out = chain("output")
        check("...its networks may leave only through it, and no lookup is held back",
              'ip daddr 10.51.0.0/16 oifname != "corp"' in out and "dport 53 counter drop" not in out, out)
        check("...the connection itself is never changed", not nm("modify") and not nm("up")
              and not nm("down"))
        # a tun device has a link-local address, and its fe80::/64 route is
        # one "of its networks" on the face of it: every card's link-local
        # traffic (neighbour answers to the router included) then had to go
        # through it, and the LAN's IPv6 died
        sh("ip", "-6", "route", "add", "fe80::/64", "dev", "corp")
        sh("ip", "-6", "route", "add", "ff05::/16", "dev", "corp")
        ks.sync()
        out = chain("output")
        check("...link-local and multicast are no network of its own", not any(
              n.startswith(("fe80", "ff")) for n in ks.status["split_subnets"].split())
              and "fe80" not in out and "ff05" not in out, f"{ks.status['split_subnets']} {out}")
        sh("ip", "-6", "route", "del", "fe80::/64", "dev", "corp")
        sh("ip", "-6", "route", "del", "ff05::/16", "dev", "corp")
        ks.sync()
        FAKE["wg"]["corp"] = [("K=", "0", "25")]
        ks.sync()
        check("corp without a WireGuard session: still only its networks, and the status says "
              "they cannot be reached", ks.status["state"] == "dns-only"
              and "no WireGuard session" in ks.status["detail"]
              and "cannot be reached" in ks.status["detail"], ks.status["detail"])
        del FAKE["wg"]["corp"]
        ks.sync()

        # networks the connection routes itself, as nmcli prints them: the
        # field's name in front of the first one, a next hop and a metric after
        FAKE["show"][("ipv4.routes", "corp")] = \
            "ipv4.routes:10.51.0.0/16, 10.53.0.0/16 10.50.0.1 50, 0.0.0.0/0"
        FAKE["show"][("ipv6.routes", "corp")] = "ipv6.routes:fd51::/48"
        peers = FAKE["show"].pop(("wireguard.peers", "corp"))
        corp_down()
        ks.sync()
        got = probe(peer, [("first", socket.AF_INET, "10.51.0.9")])
        check("the connection's own routes, all of them: the first one is not lost",
              Net.split_subnets("corp", "") == ["10.51.0.0/16", "10.53.0.0/16", "fd51::/48"]
              and not got, f"{Net.split_subnets('corp', '')} {got}")
        FAKE["show"][("wireguard.peers", "corp")] = peers
        del FAKE["show"][("ipv4.routes", "corp")], FAKE["show"][("ipv6.routes", "corp")]
        ks.sync()
        got = probe(peer, [("leak", socket.AF_INET, "10.51.0.9"), ("internet", socket.AF_INET, "203.0.113.9")])
        check("corp down: its networks are blocked, not sent onto the LAN; the Internet still direct",
              got == {"internet"} and "waiting for corp" in ks.status["detail"], str(got))
        check("...status says so in one word too: split_route waiting",
              ks.status["split_route"] == "waiting", ks.status["split_route"])
        check("...its networks are still known from the saved connection",
              ks.status["split_subnets"].split() == ["10.50.0.0/16", "10.51.0.0/16"])
        corp_up()
        ks.sync()

        svc._dispatch("WriteSplit", V("(a{ss})", ({"vpn": "corp", "subnets": "10.52.0.0/16",
                                                   "domains": "~Internal.Example."},)))
        st, out = ks.status, chain("output")
        check("networks and domains named by hand are used instead",
              st["split_subnets"] == "10.52.0.0/16" and st["split_domains"] == "internal.example"
              and "10.52.0.0/16" in out and "10.51.0.0/16" not in out, f"{st['split_subnets']} {out}")
        svc._dispatch("WriteSplit", V("(a{ss})", ({"vpn": "corp", "subnets": "", "domains": ""},)))
        check("...and emptied, the connection's own again",
              ks.status["split_subnets"].split() == ["10.50.0.0/16", "10.51.0.0/16"])
        check("...split_route networks: its networks through it, the Internet direct",
              ks.status["split_route"] == "networks", ks.status["split_route"])
        rows = svc._dispatch("ListSplit", None).unpack()[0]
        check("ListSplit names what is remembered",
              rows == [{"vpn": "corp", "split": "1", "subnets": "", "domains": ""}], str(rows))

        svc._dispatch("SetPending", V("(ss)", ("vpn", "privacy")))
        svc._dispatch("Apply", None)
        check("per connection: another of your connections is still a full kill switch",
              ks.status["mode"] == "full" and ks.status["split"] is False
              and ks.status["split_subnets"] == "" and ks.status["split_route"] == "",
              str(ks.status))
        svc._dispatch("SetPending", V("(ss)", ("vpn", "corp")))
        svc._dispatch("Apply", None)
        check("...and back to corp, its choice is remembered", ks.status["mode"] == "split")

        sh("ip", "route", "add", "0.0.0.0/1", "dev", "corp")
        sh("ip", "route", "add", "128.0.0.0/1", "dev", "corp")
        ks.sync()
        check("a VPN that carries everything with “Only its networks” on: said plainly",
              ks.status["state"] == "dns-only" and "carries everything" in ks.status["detail"]
              and ks.status["split_route"] == "everything", ks.status["detail"])
        sh("ip", "route", "del", "0.0.0.0/1", "dev", "corp")
        sh("ip", "route", "del", "128.0.0.0/1", "dev", "corp")

        for bad in ({"vpn": "corp", "subnets": "0.0.0.0/0"}, {"vpn": "corp", "domains": "bad domain;"},
                    {"vpn": "--help", "split": "1"}, {"split": "1"}, {"vpn": "corp", "split": "maybe"}):
            check(f"WriteSplit refuses {bad}", bool(raised(svc._dispatch, "WriteSplit", V("(a{ss})", (bad,)))))

        # beside a Kiwi network: `own` is the person's setup, split included
        net_world()
        corp_world()
        net_file()
        ks.load_policy()
        ks.request_mode("own")
        check("own on a network: corp with only its networks, as without the network",
              ks.status["network_mode"] == "own" and ks.status["mode"] == "split"
              and ks.status["vpn"] == "corp", str(ks.status))
        ks.request_mode("full")
        check("...the network's full mode is the network's: corp's choice is kept, not used",
              ks.status["mode"] == "full" and ks.status["split"] is True
              and ks.status["split_subnets"] == "")
        net_file(locked=True)
        ks.load_policy()
        ks.follow_policy()
        why = raised(svc._dispatch, "WriteSplit", V("(a{ss})", ({"vpn": "corp", "split": "0"},)))
        check("locked: refused — no own VPN on a managed computer", "set by your network" in why, why)
        net_gone()
        ks.load_policy()
        ks.follow_policy()
        ks.disarm()
        check("disarmed: the choice is still shown for your connection, nothing in effect",
              ks.status["split"] is True and ks.status["split_subnets"] == "",
              f"{ks.status['split']} {ks.status['split_subnets']!r} vpn={cfg['vpn']} {cfg['split']}")
    finally:
        peer.close()


def t_netfallback():
    net_world()
    cfg, ks = on_network()
    ks.request_mode("network")
    cfg2 = ksd.Config()
    ks2 = ksd.KillSwitch(cfg2, None)
    ks2._notify = lambda: None
    ks2.load_policy()
    ks2.follow_policy()
    check("the person's pick is kept across a restart",
          cfg2["network_mode"] == "network" and ks2.network_mode() == "network"
          and ks2.status["state"] == "dns-only")
    net_file(modes=["full", "off"])
    ks2.load_policy()
    ks2.follow_policy()
    check("a file that drops the pick moves the computer to the default",
          ks2.network_mode() == "full" and cfg2["network_mode"] == ""
          and ks2.status["state"] == "blocking" and ks2.status["mode"] == "full", str(ks2.status))
    check("...and the journal says why", any("no longer allows network" in line for line in LOG))
    net_file()
    ks2.load_policy()
    ks2.follow_policy()
    check("...it does not jump back when the mode returns", ks2.network_mode() == "full")
    net_file(default="network")
    ks2.load_policy()
    ks2.follow_policy()
    check("a computer that never picked follows a new default", ks2.network_mode() == "network")
    net_file(modes=["full", "off"])
    ks2.load_policy()
    why = raised(ks2.request_mode, "network")
    check("a mode the file does not list cannot be picked", "does not allow network" in why
          and "allowed: full, off" in why, why)
    check("...and neither can a draft's word", "must be one of full, network, own, off"
          in raised(ks2.request_mode, "split"))
    net_file(modes=["off"], default="off")
    ks2.load_policy()
    ks2.follow_policy()
    ks2.arm_network("")
    check("Arm on a network that offers no mode of its own: your own VPN, as without one",
          ks2.network_mode() == "own" and cfg2["armed"])


def t_netdbus():
    """The real Service on a private bus, with a network that locks it."""
    net_world()
    net_file(locked=True, modes=["full", "network", "off"])
    # names that the CLI's old sed parsing mangled; nmcli -t escapes : and \\
    child = subprocess.Popen([sys.executable, "-B", __file__, "_serve", "fast"],
                             env=dict(os.environ, LAB_VPNS="it's corp:vpn,My VPN (home):wireguard,"
                                                           "back\\\\slash:wireguard"))
    dest, obj = ksd.BUS_NAME, ksd.OBJ_PATH

    def call(method, *args):
        r = subprocess.run(["gdbus", "call", "--session", "-d", dest, "-o", obj,
                            "-m", f"{dest}.{method}", *args], capture_output=True, text=True)
        return r.returncode, (r.stdout + r.stderr).strip()

    def until(cond, secs=6):
        end = time.time() + secs
        while time.time() < end:
            out = call("GetStatus")[1]
            if cond(out):
                return out
            time.sleep(0.2)
        return call("GetStatus")[1]

    def cli(*args):
        r = subprocess.run(["bash", os.path.join(HERE, "..", "bin", "kiwi-killswitch"), *args],
                           capture_output=True, text=True,
                           env=dict(os.environ, KIWI_KILLSWITCH_BUS="--session"))
        return r.returncode, r.stdout.strip(), r.stderr.strip()

    try:
        out = until(lambda o: "'network': <'home'>" in o)
        check("GetStatus carries the network's policy",
              "'network_mode': <'full'>" in out and "'network_locked': <true>" in out
              and "'network_modes': <'full network off'>" in out and "'armed': <true>" in out, out)
        rc, out = call("SetMode", "network")
        check("locked: SetMode comes back as an error with the reason",
              rc != 0 and "set by your network home" in out, out)
        rc, out = call("Disarm")
        check("locked: so does Disarm", rc != 0 and "set by your network" in out, out)
        rc, out, err = cli("status")
        check("CLI status shows the network's policy",
              rc == 0 and "network = home" in out and "network_mode = full" in out
              and "network_locked = true" in out and "network_gateways = home gateway 10.9.0.2" in out,
              out + err)
        rc, out, err = cli("mode")
        check("CLI mode, locked: the network as one choice, set by your network",
              rc == 0 and "now:     home (Kiwi network), everything through it  (set by your network)"
              in out and "choices: none — set by your network" in out, out + err)
        rc, out, err = cli("mode", "network")
        check("CLI mode network on a locked computer: refused, the reason alone, exit 1",
              rc == 1 and err.startswith("set by your network home") and "GDBus" not in err,
              f"{rc} {out} {err}")
        rc, out, err = cli("disarm")
        check("CLI disarm on a locked computer: refused", rc == 1 and "set by your network" in err,
              f"{rc} {err}")
        rc, out, err = cli("split", "on", "corp")
        check("CLI split on a locked computer: refused (no own VPN there)",
              rc == 1 and "set by your network" in err, f"{rc} {err}")
        net_file(locked=False, modes=["full", "network", "off"])
        out = until(lambda o: "'network_locked': <false>" in o)
        check("a new network.json reaches the running daemon by itself",
              "'network_locked': <false>" in out, out)
        rc, out = call("SetMode", "network")
        out = call("GetStatus")[1]
        check("unlocked: SetMode works", rc == 0 and "'network_mode': <'network'>" in out
              and "'state': <'dns-only'>" in out, out)
        rc, out = call("SetMode", "split")
        check("a draft's word is refused", rc != 0 and "must be one of full, network, own, off" in out, out)
        check("Disarm is off", call("Disarm")[0] == 0
              and "'network_mode': <'off'>" in call("GetStatus")[1] and "kiwi_ks" not in tables())
        check("Arm('') is the network's default again", call("Arm", "")[0] == 0
              and "'network_mode': <'full'>" in call("GetStatus")[1] and "kiwi_ks" in tables())
        rc, out, err = cli("mode")
        check("CLI mode, unlocked: the same one list as the menu — the network, "
              "your own connections, off",
              rc == 0 and "kiwi-killswitch mode full      home (Kiwi network), everything" in out
              and "kiwi-killswitch mode network   home (Kiwi network), only the network" in out
              and "kiwi-killswitch arm <name>" in out and "kiwi-killswitch mode off" in out, out + err)
        rc, out, err = cli("mode", "off")
        check("CLI mode off works", rc == 0 and "now:     off" in out, f"{rc} {out} {err}")
        rc, out, err = cli("split", "on", "it's corp")
        check("CLI split on <connection>: stored, a name with a quote included",
              rc == 0 and "it's corp: only its networks on" in out, f"{rc} {out} {err}")
        cli("split", "domains", "~corp.example", "it's corp")
        rc, out, err = cli("split")
        check("CLI split lists it",
              rc == 0 and "vpn=it's corp  only its networks" in out and "domains=corp.example" in out,
              out + err)
        rc, out, err = cli("split", "subnets", "0.0.0.0/0", "it's corp")
        check("CLI split refuses the whole Internet as its networks", rc == 1 and "whole Internet" in err,
              err)
        cli("split", "forget", "it's corp")
        rc, out, err = cli("split")
        check("CLI split forget: nothing left", "none of your connections" in out, out)
        net_gone()
        out = until(lambda o: "'network': <''>" in o)
        check("the file goes: the daemon is on its own settings again", "'network': <''>" in out
              and "not on a Kiwi network" in call("SetMode", "full")[1], out)
        rc, out, err = cli("status")
        check("...and CLI status looks as it did before networks existed",
              rc == 0 and "network" not in out and "state = " in out, out)
        rc, out, err = cli("mode")
        check("...CLI mode says so", rc == 1 and "not on a Kiwi network" in err, err)

        # names travel exactly, both ways (they used to be parsed out of
        # gdbus's printed GVariant text with sed)
        rc, out, err = cli("list")
        check("CLI list: names exactly as NetworkManager has them",
              rc == 0 and "it's corp, vpn, no" in out and "My VPN (home), wireguard, no" in out
              and "back\\slash, wireguard, no" in out, out + err)
        rc, out, err = cli("pending")
        check("CLI pending with nothing staged says so plainly",
              rc == 0 and out == "nothing staged", out + err)
        for name in ("it's corp", "My VPN (home)", "back\\slash", "'quoted'", "a, b"):
            rc, out, err = cli("vpn", name)
            pend = call("GetPending")[1]
            cli("apply")
            got = subprocess.run(["bash", os.path.join(HERE, "..", "bin", "kiwi-killswitch"), "config"],
                                 capture_output=True, text=True,
                                 env=dict(os.environ, KIWI_KILLSWITCH_BUS="--session")).stdout
            check(f"CLI vpn {name!r}: staged, applied and shown exactly",
                  rc == 0 and f"staged vpn={name}" in out and f"vpn = {name}\n" in got,
                  f"{rc} {out} {err} | {pend} | {got[:200]}")
        cli("vpn", "it's corp")
        cli("apply")
        rc, out, err = cli("split", "on")
        rows = call("ListSplit")[1]
        check("CLI split on, no name: the protected connection's own entry, not a quoted copy",
              rc == 0 and "it's corp: only its networks on" in out
              and rows.count("'vpn'") == 1 and '"it\'s corp"' in rows and "\\\"it" not in rows,
              f"{out} {err} | {rows}")
        rc, out, err = cli("split", "on", "it's corp")
        check("...the explicit name addresses the same single entry",
              rc == 0 and call("ListSplit")[1].count("'vpn'") == 1, call("ListSplit")[1])
        cli("split", "domains", "~corp.example")
        cli("split", "off")
        rc, out, err = cli("split")
        check("CLI split off, no name: the same one entry, now full (its domains kept)",
              "vpn=it's corp  full" in out and out.count("vpn=") == 1, out)
        cli("split", "forget")
        check("CLI split forget, no name: gone", "@aa{ss} []" in call("ListSplit")[1],
              call("ListSplit")[1])
        cli("set", "instant_apply", "1")
        cli("apply")
        rc, out, err = cli("set", "dns_search", "~lab")
        check("CLI set with instant_apply on says applied, not staged",
              rc == 0 and out.startswith("applied dns_search=~lab")
              and "'dns_search': '~lab'" in call("GetConfig")[1], out + err)
        rc, out, err = cli("set", "instant_apply", "0")
        check("...and turning it off is applied at once too (it was on)",
              rc == 0 and out.startswith("applied instant_apply=0"), out + err)
        rc, out, err = cli("set", "dns_search", "")
        check("...after which the next edit is staged again",
              rc == 0 and out.startswith("staged dns_search=") and "dns_search" in call("GetPending")[1],
              out + err)
        cli("revert")
        rc, out, err = cli("set", "allow_in_ports", "22 99999")
        check("CLI set refused: the daemon's reason on stderr, no D-Bus error name, exit 1",
              rc == 1 and "not a port" in err and "GDBus" not in err and out == "", f"{rc} {out} {err}")
        rc, out = subprocess.getstatusoutput(
            f"gdbus introspect --session -d {dest} -o {obj} | grep -cE '(SetMode|WriteSplit|ListSplit)\\('")
        check("introspection lists SetMode, WriteSplit, ListSplit", out.strip() == "3", out)
    finally:
        child.kill()


def ext_dir():
    """The extension with stand-ins for the Shell's modules."""
    ext = os.path.join(SCR, "ext")
    os.makedirs(ext, exist_ok=True)
    with open(os.path.join(HERE, "..", "extension", "extension.js")) as fh:
        src = fh.read()
    src, n = re.subn(r"'resource:///org/gnome/shell/[^']+'", "'./ext_stubs.js'", src)
    with open(os.path.join(ext, "extension.js"), "w") as fh:
        fh.write(src)
    with open(os.path.join(HERE, "ext_stubs.js")) as src_fh, \
            open(os.path.join(ext, "ext_stubs.js"), "w") as fh:
        fh.write(src_fh.read())
    check("the extension's four Shell imports are stood in for", n == 4, str(n))
    return ext


def t_ext():
    """The real Quick Settings extension under gjs, against the real daemon.
    See tests/extension_smoke.js; the Shell modules are tests/ext_stubs.js."""
    if subprocess.run(["sh", "-c", "command -v gjs"], capture_output=True).returncode:
        print("  skip  (gjs not installed)")
        return
    net_world()
    net_file(locked=True, modes=["full", "network", "off"])
    child = subprocess.Popen([sys.executable, "-B", __file__, "_serve", "fast"],
                             env=dict(os.environ, LAB_VPNS="own-wg:wireguard,kiwi-home:wireguard"))
    try:
        for _ in range(50):
            if subprocess.run(["gdbus", "call", "--session", "-d", ksd.BUS_NAME, "-o", ksd.OBJ_PATH,
                               "-m", f"{ksd.BUS_NAME}.GetStatus"], capture_output=True).returncode == 0:
                break
            time.sleep(0.2)
        ext = ext_dir()
        env = dict(os.environ, DBUS_SYSTEM_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"],
                   GIO_USE_VFS="local", LAB_NETWORK_JSON=ksd.NETWORK_JSON)
        r = subprocess.run(["gjs", "-m", os.path.join(HERE, "extension_smoke.js"), ext],
                           env=env, capture_output=True, text=True, timeout=120)
        lines = [ln for ln in r.stdout.splitlines() if ln.startswith(("  ok", "  FAIL"))]
        for ln in lines:
            print(ln)
            RESULTS["ok" if ln.startswith("  ok") else "fail"] += 1
        check("the extension ran to the end under gjs", "END" in r.stdout.splitlines(),
              (r.stderr or r.stdout)[-800:])
        child.kill()
        child.wait()

        # the service gone, then back: started only once the toggle has said so
        net_file(locked=False, modes=["full", "network", "off"])
        g = subprocess.Popen(["gjs", "-m", os.path.join(HERE, "extension_smoke.js"), ext, "gone"],
                             env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out = []
        for ln in g.stdout:
            out.append(ln.rstrip("\n"))
            if ln.startswith("WAITING"):
                child = subprocess.Popen([sys.executable, "-B", __file__, "_serve", "fast"],
                                         env=dict(os.environ, LAB_VPNS="own-wg:wireguard,kiwi-home:wireguard"))
        g.wait(timeout=60)
        for ln in out:
            if ln.startswith(("  ok", "  FAIL")):
                print(ln)
                RESULTS["ok" if ln.startswith("  ok") else "fail"] += 1
        check("...and the service-gone run ran to the end", "END" in out,
              (g.stderr.read() or "\n".join(out))[-800:])
        child.kill()
        child.wait()

        # a new computer whose first file is refused: held
        fresh()
        net_file(raw=b"{ torn")
        child = subprocess.Popen([sys.executable, "-B", __file__, "_serve", "fast"],
                                 env=dict(os.environ, LAB_VPNS="own-wg:wireguard,kiwi-home:wireguard"))
        for _ in range(50):
            if subprocess.run(["gdbus", "call", "--session", "-d", ksd.BUS_NAME, "-o", ksd.OBJ_PATH,
                               "-m", f"{ksd.BUS_NAME}.GetStatus"], capture_output=True).returncode == 0:
                break
            time.sleep(0.2)
        r = subprocess.run(["gjs", "-m", os.path.join(HERE, "extension_smoke.js"), ext, "held"],
                           env=env, capture_output=True, text=True, timeout=120)
        for ln in r.stdout.splitlines():
            if ln.startswith(("  ok", "  FAIL")):
                print(ln)
                RESULTS["ok" if ln.startswith("  ok") else "fail"] += 1
        check("...and the held run ran to the end", "END" in r.stdout.splitlines(),
              (r.stderr or r.stdout)[-800:])
    finally:
        child.kill()
        net_gone()


# ---------------------------------------------------------------------------
def t_validate():
    c = ksd.clean_setting
    for key, bad in (("allow_in_ports", "22 99999"), ("allow_in_ports", "0"),
                     ("allow_in_ports", "²"), ("allow_in_ports", "ssh"),
                     ("mgmt_subnets", "192.168.0.0/33"), ("bypass_subnets", "lan"),
                     ("bypass_subnets", "fe80::/64%eth0"),
                     ("dns_custom", "fe80::1%x; accept #"), ("dns_custom", "9.9.9.9\naccept"),
                     ("doh_servers", "dns.example"), ("doh_servers", "1.1.1.1#bad name"),
                     ("doh_path", "/x y"), ("doh_path", "dns-query"),
                     ("mode", "open"), ("dns_mode", "any"), ("hardening", "max"),
                     ("auto_node", "maybe"), ("hardening_confirm_sec", "abc"),
                     ("hardening_confirm_sec", "1"), ("deadman_sec", "-5"),
                     ("vpn", "--help"), ("vpn", "a\nb"), ("dns_search", "~bad domain;")):
        check(f"rejects {key}={bad!r}", raises(c, key, bad))
    for key, val, want in (
            ("allow_in_ports", "22, 8022 22", "22 8022"),
            ("mgmt_subnets", "192.168.0.0/255.255.0.0", "192.168.0.0/16"),
            ("mgmt_subnets", "192.168.7.104/16 fd00::1/8", "192.168.0.0/16 fd00::/8"),
            ("dns_custom", "2620:FE::FE", "2620:fe::fe"),
            ("auto_node", "Yes", "1"), ("allow_lan", "", "0"),
            ("doh_servers", "1.1.1.1 203.0.113.5#doh.example", "1.1.1.1 203.0.113.5#doh.example"),
            ("doh_path", "", "/dns-query"), ("dns_search", "~kiwi ~.", "~kiwi ~."),
            ("vpn", "My VPN (home)", "My VPN (home)"), ("deadman_sec", "0", "0")):
        got = c(key, val)
        check(f"normalises {key}={val!r}", got == want, got)
    n = ksd.clean_node
    good = {"name": "m1", "ip": "192.168.50.1", "mac": "AA-BB-CC-00-11-22", "dns": "192.168.50.1"}
    check("node: MAC is normalised", n(good)["mac"] == "aa:bb:cc:00:11:22")
    for field, bad in (("dns", "9.9.9.9 accept\naccept"), ("dns", "fe80::1%eth0"),
                       ("ip", ""), ("ip", "gateway"), ("mac", "aa:bb"), ("name", "")):
        check(f"node: rejects {field}={bad!r}", raises(n, dict(good, **{field: bad})))
    check("ports_of drops what nft would reject",
          ksd.ports_of("22 99999 ² x 0 8022") == ["22", "8022"])
    check("subnets_of drops junk, canonicalises the rest",
          ksd.subnets_of("10.0.0.5/8 nope 10.0.0.0/255.0.0.0") == ["10.0.0.0/8"])
    check("valid_iface refuses quotes and wildcards",
          not ksd.valid_iface('x"};accept#') and not ksd.valid_iface("tun*")
          and ksd.valid_iface("id-bluefin-dev") and ksd.valid_iface("enp3s0.10"))


def t_limits():
    """Entries that are each fine must not add up without end: every change
    copies and writes the whole configuration (scan of 2026-12-20)."""
    cfg, ks = fresh()
    svc = ksd.Service.__new__(ksd.Service)
    svc.cfg, svc.ks, svc.conn = cfg, ks, None
    V = ksd.GLib.Variant

    def stage(key, val):
        return raised(svc._dispatch, "SetPending", V("(ss)", (key, val)))

    nets = [f"10.{i // 256}.{i % 256}.0/24" for i in range(257)]
    check("256 networks can be listed", stage("bypass_subnets", " ".join(nets[:256])) == "")
    for key, val in (("bypass_subnets", " ".join(nets)), ("mgmt_subnets", " ".join(nets)),
                     ("allow_in_ports", " ".join(map(str, range(1, 130)))),
                     ("doh_servers", " ".join(f"192.0.2.{i}" for i in range(17))),
                     ("dns_search", " ".join(f"d{i}.example" for i in range(257)))):
        check(f"...{key}: more is refused, with the limit", "too many entries" in stage(key, val),
              stage(key, val))
    check("a single value has a limit too", "too long" in stage("doh_path", "/" + "a" * 20000)
          and "too long" in stage("vpn", "x" * 20000))
    check("...and what was staged before is untouched",
          len(cfg["pending"]["bypass_subnets"].split()) == 256)

    def node(name):
        return raised(svc._dispatch, "WriteNode",
                      V("(a{ss})", ({"name": name, "ip": "192.0.2.1", "mac": "", "dns": ""},)))
    first = [node(f"n{i}") for i in range(ksd.MAX_NODES)]
    check(f"{ksd.MAX_NODES} trusted nodes can be saved", not any(first), str(first[-1]))
    check("...one more is refused", "no more than" in node("one-more")
          and len(cfg["nodes"]) == ksd.MAX_NODES)
    check("...changing one of them is not", node("n3") == "" and len(cfg["nodes"]) == ksd.MAX_NODES)
    check("a connection's domains have a limit", "too many" in raised(
        ksd.clean_split, {"vpn": "x", "domains": " ".join(f"d{i}.example" for i in range(257))}))
    check("the configuration stays small", os.path.getsize(ksd.CONFIG_JSON) < 200000,
          str(os.path.getsize(ksd.CONFIG_JSON)))


def t_rulesets():
    """Every shape of ruleset must actually load — one bad line loses them all."""
    sh("ip", "link", "add", "nic0", "type", "dummy")
    sh("ip", "link", "add", "nic1", "type", "dummy")
    fake_physical("nic0", "nic1")
    Net.lan_subnets = staticmethod(lambda dev="", keep_out=(): ["192.168.50.0/24"])
    node = {"name": "m1", "ip": "192.168.50.1", "mac": "", "dns": "192.168.50.1"}
    exits = (("none", {}), ("tunnel", {"exit": "wg9"}),
             ("node", {"exit": "nic0", "tunnel": False, "node": node}))
    endpoints = ([], [("198.51.100.7", "udp", "51820")],
                 [("198.51.100.7", "tcp", "443"), ("198.51.100.8", "tcp", "80"),
                  ("2001:db8::7", "udp", "51820"), ("203.0.113.1", "", "")])
    dns = (("", ""), ("10.8.0.1", "EXIT"), ("9.9.9.9", "nic0"), ("2620:fe::fe", "nic0"))
    extras = ({}, {"allow_lan": True, "strict_input": True, "allow_in_ports": "22 8022",
                   "bypass_subnets": "10.20.0.0/16 fd00:20::/64",
                   "mgmt_subnets": "192.168.0.0/16 fd00:99::/64"})
    n = bad = 0
    for hard, (ename, ekw), eps, (res, rlink), extra in itertools.product(
            ksd.HARDENING_LEVELS, exits, endpoints, dns, extras):
        cfg, ks = fresh(hardening=hard, **extra)
        ev = mkev(eps=eps, hostnames=bool(extra), resolver=res,
                  dns_link=(ekw.get("exit", "") if rlink == "EXIT" else rlink), **ekw)
        n += 1
        if not ksd.nft_apply(ks.fw.full(ev, cfg.settings(), ["1.1.1.1", "2606:4700:4700::1111"])):
            bad += 1
            print("    rejected:", hard, ename, eps, res, extra, LOG[-1][:200])
    check(f"all {n} full rulesets load", bad == 0, f"{bad} rejected")
    # a Kiwi network's gateway as the exit with the network's tunnel beside it
    sh("ip", "link", "add", "kiwi-home", "type", "dummy")
    bad = 0
    for hard in ksd.HARDENING_LEVELS:
        for extra in ({}, {"strict_input": True, "allow_lan": True, "mgmt_subnets": "192.168.0.0/16"}):
            cfg, ks = fresh(hardening=hard, **extra)
            ev = mkev(exit="nic0", tunnel=False, node={"name": "gw", "ip": "192.168.50.1"},
                      resolver="10.99.0.1", dns_link="kiwi-home")
            ev.mesh_tun, ev.mesh = "kiwi-home", ["10.99.0.0/16", "fd00:99::/64"]
            text = ks.fw.full(ev, cfg.settings(), [])
            if not ksd.nft_apply(text) or 'oifname "kiwi-home" ip6 daddr fd00:99::/64 accept' not in text:
                bad += 1
                print("    rejected:", hard, extra, LOG[-1][:200])
    check("with a gateway exit and the network's tunnel beside it, every level loads", bad == 0)
    ev.mesh = ["junk", ""]
    check("...and a mesh with nothing usable in it gives the tunnel nothing",
          "kiwi-home" not in ks.fw.full(ev, cfg.settings(), []))
    sh("ip", "link", "del", "kiwi-home")
    # a version 2 network: another master's tunnel beside the exit, and the
    # agent's check of a gateway it has not verified yet (IPv4 and IPv6)
    sh("ip", "link", "add", "kiwi-a", "type", "dummy")
    sh("ip", "link", "add", "kiwi-b", "type", "dummy")
    bad = 0
    holes = [("nic0", "192.168.50.1", 443), ("nic0", "fd00:50::1", 8443)]
    for hard in ksd.HARDENING_LEVELS:
        for extra in ({}, {"strict_input": True, "mgmt_subnets": "192.168.0.0/16"}):
            for ekw in ({"exit": "kiwi-a"}, {}):
                cfg, ks = fresh(hardening=hard, **extra)
                ev = mkev(eps=[("198.51.100.7", "udp", "51820"), ("198.51.100.8", "udp", "51821")],
                          resolver="10.99.0.1", dns_link=ekw.get("exit", ""), **ekw)
                ev.extra_exits, ev.check_holes = ["kiwi-b", "kiwi-a", 'x"y'], holes
                text = ks.fw.full(ev, cfg.settings(), [])
                want = ['meta skuid 0 oifname "nic0" ip daddr 192.168.50.1 tcp dport 443 accept',
                        'meta skuid 0 oifname "nic0" ip6 daddr fd00:50::1 tcp dport 8443 accept']
                if ekw:
                    want.append('oifname { "kiwi-a", "kiwi-b" } accept comment "exit"')
                if (not ksd.nft_apply(text) or not all(w in text for w in want)
                        or 'x"y' in text or (not ekw and '"kiwi-b"' in text)):
                    bad += 1
                    print("    rejected:", hard, extra, ekw, LOG[-1][:200])
    check("version 2: the other master's tunnel beside the exit, and the agent's check, "
          "load at every level (and no other master opens anything while there is no exit)",
          bad == 0)
    sh("ip", "link", "del", "kiwi-a")
    sh("ip", "link", "del", "kiwi-b")
    cfg, ks = fresh()
    for name, text in (("node mode, with a resolver", ks.fw.node(mkev(resolver="192.168.50.1"), {})),
                       ("node mode, no resolver", ks.fw.node(mkev(), {})),
                       ("hard block", ks.fw.hard_block({"mgmt_subnets": "192.168.0.0/16 fd00::/8",
                                                         "allow_in_ports": "22"})),
                       ("hard block from nothing", ks.fw.hard_block(None)),
                       ("bare lockdown", ks.fw.lockdown())):
        check(f"{name} loads", ksd.nft_apply(text))

    # ---- what the rules say ----
    p = fresh()[0].settings()
    fw = ksd.Firewall(None)
    wg = [("198.51.100.7", "udp", "51820")]
    down = fw.full(mkev(eps=wg), p, ["1.1.1.1"])
    check("endpoint rule is limited to the tunnel's own protocol and port",
          'ip daddr 198.51.100.7 udp dport 51820 accept comment "vpn endpoint"' in down)
    check("an endpoint with no known port still gets through (address only)",
          'ip daddr 203.0.113.1 accept comment "vpn endpoint"'
          in fw.full(mkev(eps=[("203.0.113.1", "", "")]), p, []))
    check("no DoH hole when every endpoint is a literal address", "doh bootstrap" not in down)
    named = fw.full(mkev(eps=wg, hostnames=True), p, ["1.1.1.1"])
    check("DoH hole is root-only when a hostname endpoint needs it",
          'meta skuid 0 ip daddr 1.1.1.1 tcp dport 443 accept comment "doh bootstrap"' in named)
    check("...and closes again once the tunnel carries traffic",
          "doh bootstrap" not in fw.full(mkev(exit="wg9", eps=wg, hostnames=True), p, ["1.1.1.1"]))
    up = fw.full(mkev(exit="wg9", eps=wg, resolver="10.8.0.1", dns_link="wg9"), p, [])
    check("a resolver reached through the tunnel gets no address rule of its own",
          '"resolver"' not in up)
    check("a resolver reached outside the tunnel does",
          'ip daddr 9.9.9.9 udp dport 53 accept comment "resolver"'
          in fw.full(mkev(resolver="9.9.9.9", dns_link="nic0"), p, []))
    check("neighbour discovery is allowed out (IPv6 has no ARP)",
          "nd-neighbor-solicit" in down.split("chain input")[0])
    check("an unusable interface name never becomes an exit",
          'oifname' not in fw.full(mkev(exit='x"};accept#'), p, []).replace('oifname "lo"', "")
          .replace('oifname { "lo" }', ""))
    old = dict(p, allow_in_ports="22 99999 ²", mgmt_subnets="192.168.0.0/255.255.0.0 junk",
               bypass_subnets="10.0.0.9/8", hardening="max")
    legacy = fw.full(mkev(), old, [])
    check("a config written before validation existed is sanitised on the way out",
          "99999" not in legacy and "255.255.0.0" not in legacy
          and "ip daddr 192.168.0.0/16 accept" in legacy and "ip daddr 10.0.0.0/8 accept" in legacy
          and "chain forward" in legacy and ksd.nft_apply(legacy))


def t_failclosed():
    cfg, ks = fresh(allow_in_ports="22 99999", mgmt_subnets="192.168.0.0/255.255.0.0")
    ks.arm()
    check("a bad port / netmask already in the config no longer costs the table",
          "kiwi_ks" in tables() and ks.status["state"] == "blocking", ks.status["detail"])

    cfg, ks = fresh()
    ks.fw.full = lambda *a: "table inet kiwi_ks { this is not nft }\n"
    ks.arm()
    check("ruleset rejected -> hard block is loaded, status says blocking",
          "policy drop" in chain("output") and ks.status["enforcing"]
          and ks.status["state"] == "blocking")
    ksd.nft_drop_tables()
    ks._loaded = None
    ks.fw.hard_block = lambda *a: "garbage\n"
    ks.arm()
    check("hard block rejected too -> the bare lockdown still blocks",
          "policy drop" in chain("output") and "mgmt" not in chain("output")
          and ks.status["enforcing"])
    ksd.nft_drop_tables()
    ks._loaded = None
    ks.fw.lockdown = lambda: "garbage\n"
    ks.arm()
    check("nothing loads at all -> status is NOT PROTECTED, never 'armed and fine'",
          not ks.status["enforcing"] and ks.status["state"] == "unprotected")

    cfg, ks = fresh()
    orig = ksd.Situation.evaluate
    ksd.Situation.evaluate = lambda self: 1 / 0
    try:
        ks.arm()
    except Exception as e:  # noqa: BLE001
        check("an exception inside apply() does not escape", False, repr(e))
    ksd.Situation.evaluate = orig
    check("...it ends in a loaded block and an honest status",
          "policy drop" in chain("output") and ks.status["armed"]
          and ks.status["state"] == "blocking", str(ks.status))

    ksd.nft_drop_tables()
    FAKE["all"] = ["wg-home:wireguard"]
    FAKE["show"][("wireguard.peers", "wg-home")] = \
        "wireguard.peers:AbC= allowed-ips=0.0.0.0/0 endpoint=vpn..example.com:51820"
    cfg, ks = fresh(vpn="wg-home", doh_servers="")
    ks.arm()
    check("a malformed endpoint hostname is survived (it used to raise out of arm)",
          ks.status["armed"] and "kiwi_ks" in tables(), str(ks.status))
    FAKE["all"], FAKE["show"] = [], {}

    def boom(*a):
        raise RuntimeError("resolved is on fire")
    cfg, ks = fresh()
    ks.dns.apply = boom
    ks.arm()
    check("a failing DNS step does not tear down a good ruleset",
          ks.status["enforcing"] and "ks-drop-out" in chain("output")
          and any("dns step failed" in line for line in LOG))

    # ---- the config file ----
    # save() writes every key: the old DoH default is in every file as if chosen
    for saved, want in (("1.1.1.1 9.9.9.9", "1.1.1.1 8.8.8.8"), ("9.9.9.9", "9.9.9.9"),
                        ("1.1.1.1 9.9.9.9#dns.quad9.net", "1.1.1.1 9.9.9.9#dns.quad9.net")):
        fresh()
        with open(ksd.CONFIG_JSON, "w") as fh:
            json.dump({"doh_servers": saved}, fh)
        got = ksd.Config()["doh_servers"]
        check(f"doh_servers {saved!r} in the file: {want!r} in effect", got == want, got)
    ksd.nft_drop_tables()
    cfg, ks = fresh(armed=True, mgmt_subnets="192.168.0.0/16")
    with open(ksd.CONFIG_JSON, "w") as fh:
        fh.write('{"armed": true, "vpn": "x", "mgmt_sub')          # torn write
    c2 = ksd.Config()
    check("unreadable config, no good copy -> treated as ARMED",
          c2.unreadable and c2["armed"] is True)
    check("...and the boot unit blocks", ksd.restore_only() == 0 and "kiwi_ks" in tables())
    ks2 = ksd.KillSwitch(c2, None)
    ks2.restore()
    check("...and the daemon explains why",
          "could not be read" in ks2.status["detail"], ks2.status["detail"])

    cfg, ks = fresh(armed=True, mgmt_subnets="192.168.0.0/16")
    cfg["vpn"] = "second-save"
    cfg.save()                                 # now a .bak of the first save exists
    with open(ksd.CONFIG_JSON, "w") as fh:
        fh.write("")
    c3 = ksd.Config()
    check("unreadable config WITH a good copy -> the copy is used",
          not c3.unreadable and c3["armed"] is True and c3["mgmt_subnets"] == "192.168.0.0/16")
    for suffix in ("", ".bak"):
        os.remove(ksd.CONFIG_JSON + suffix)
    check("no config at all is a fresh install: disarmed",
          ksd.Config()["armed"] is False and not ksd.Config().unreadable)

    # who may read them: the gateways, resolvers and ranges are in there
    cfg, ks = fresh(armed=True)
    os.chmod(ksd.CONFIG_JSON, 0o644)                 # as versions before 0.8.2 left it
    cfg["vpn"] = "second-save"
    cfg.save()
    ksd.restore_only()
    check("the boot's block lets the answers of DHCP in, or a renewal can fail before the daemon runs",
          'udp sport 67 udp dport 68 accept' in chain("input"), chain("input"))
    ks.arm()
    modes = {os.path.basename(f): oct(os.stat(f).st_mode & 0o777) for f in
             (ksd.CONFIG_JSON, ksd.CONFIG_JSON + ".bak", ksd.RUNTIME_RULESET, ksd.BOOT_RULESET)}
    check("the configuration, its copy and both rulesets are for root alone to read",
          set(modes.values()) == {"0o600"}, str(modes))
    ks.disarm()

    # a configuration from before a runtime key existed (lan_since: 0.7.0)
    for what, rt in (("without lan_since", {"dns_links": [], "mgmt_routes": []}),
                     ("with a value of the wrong kind", {"lan_since": None, "network_conn": [], "auto_down": 5}),
                     ("with no runtime at all", None)):
        with open(ksd.CONFIG_JSON, "w") as fh:
            json.dump({"armed": False, **({"runtime": rt} if rt is not None else {})}, fh)
        r = ksd.Config()["runtime"]
        check(f"a configuration {what}: every runtime key, of its kind",
              all(type(r.get(k)) is type(v) for k, v in ksd.DEFAULTS["runtime"].items()), str(r))

    # started disarmed over a ruleset of ours
    ksd.nft_drop_tables()
    cfg, ks = fresh(armed=True)
    ksd.restore_only()
    had = "kiwi_ks" in tables()
    cfg["armed"] = False
    cfg.save()
    ksd.KillSwitch(ksd.Config(), None).cleanup_orphans()
    check("started disarmed over a ruleset of ours: it goes, or it blocks under a status that says off",
          had and "kiwi_ks" not in tables() and ksd.NETDEV_TABLE not in tables(), tables())

    ksd.nft_drop_tables()
    cfg, ks = fresh(armed=True)
    orig_hb = ksd.Firewall.hard_block
    ksd.Firewall.hard_block = lambda self, p: "garbage\n"
    rc = ksd.restore_only()
    ksd.Firewall.hard_block = orig_hb
    check("boot: hard block rejected -> lockdown, not an open network",
          rc == 0 and "policy drop" in chain("output"))
    check("saving never raises, even with nowhere to write",
          _save_to_nowhere() is False)
    _t_save_failures()
    _t_panic_unsaved()

    ksd.nft_drop_tables()
    cfg, ks = fresh()
    keep = ksd.nft_apply.__defaults__
    ksd.nft_apply.__defaults__ = ("/proc/nope/run.nft",)
    try:
        ks.arm()
    finally:
        ksd.nft_apply.__defaults__ = keep
    check("a /run that cannot be written still gets a ruleset loaded (it used to be none)",
          ks.status["enforcing"] and "policy drop" in chain("output"), str(ks.status))
    ks.disarm()


def _t_panic_unsaved():
    """--panic while the configuration cannot be saved: it used to start the
    daemon again anyway, which read the old file and blocked everything within
    a second — after "done — this machine is NOT protected" and exit 0."""
    start = ["systemctl", "start", "kiwi-killswitchd.service"]
    real_replace, real_run = os.replace, ksd.run

    def broken(src, dst, *a, **kw):
        if dst == ksd.CONFIG_JSON:
            raise OSError(30, "Read-only file system")
        return real_replace(src, dst, *a, **kw)

    def restarted():
        """What a daemon started now does: read the disk and follow it."""
        cfg = ksd.Config()
        ks = ksd.KillSwitch(cfg, None)
        ks._notify = lambda: None
        ks.load_policy()
        if ks.policy is not None:
            ks.follow_policy()
        else:
            ks.restore()
        return cfg["armed"] or "kiwi_ks" in tables()

    for name in ("a locked network", "your own VPN, no network"):
        ksd.nft_drop_tables()
        net_world()
        cfg, ks = fresh(vpn="other-vpn")
        if "locked" in name:
            net_file(locked=True)
            ks.load_policy()
            ks.follow_policy()
        else:
            ks.arm()
        blocked = cfg["armed"] and "kiwi_ks" in tables()
        FAKE["calls"].clear()
        LOG.clear()
        os.replace = broken
        try:
            rc = ksd.panic()
        finally:
            os.replace = real_replace
        check(f"panic, {name}, nothing can be saved: the rules are gone and stay gone",
              blocked and "kiwi_ks" not in tables() and start not in FAKE["calls"],
              str(FAKE["calls"]))
        check("...it does not say it is done: an error, the reason, and what a reboot will do",
              rc == 1 and not any("PANIC: done" in ln for ln in LOG)
              and any("Read-only" in ln and "reboot" in ln and "--panic again" in ln for ln in LOG),
              f"rc={rc} {LOG[-2:]}")
        FAKE["calls"].clear()
        LOG.clear()
        rc = ksd.panic()
        check("...with writes back, the same command finishes, and a restart stays disarmed",
              rc == 0 and start in FAKE["calls"] and any("PANIC: done" in ln for ln in LOG)
              and not restarted(), f"rc={rc} {LOG[-2:]}")
        net_gone()

    # saved, but the disk still says block: whatever the reason, ask the disk
    ksd.nft_drop_tables()
    net_world()
    cfg, ks = fresh()
    net_file(locked=True)
    ks.load_policy()
    ks.follow_policy()
    real_read, seen = ksd.read_network, []

    def flaky(c):
        seen.append(1)
        if len(seen) == 1:
            raise RuntimeError("unreadable just now")
        return real_read(c)

    FAKE["calls"].clear()
    ksd.read_network = flaky
    try:
        rc = ksd.panic()
    finally:
        ksd.read_network = real_read
    check("panic that could not set the network's policy aside: not started into it either",
          rc == 1 and start not in FAKE["calls"] and "kiwi_ks" not in tables(), f"rc={rc}")
    net_gone()

    cfg, ks = fresh(vpn="other-vpn")
    ks.arm()
    LOG.clear()
    ksd.run = lambda cmd, **kw: (subprocess.CompletedProcess(cmd, 1, "", "unit failed")
                                 if cmd == start else real_run(cmd, **kw))
    try:
        rc = ksd.panic()
    finally:
        ksd.run = real_run
    check("panic whose daemon does not start again says that, not 'done'",
          rc == 1 and "kiwi_ks" not in tables() and not any("PANIC: done" in ln for ln in LOG)
          and any("unit failed" in ln for ln in LOG), f"rc={rc} {LOG[-2:]}")


def _t_save_failures():
    """A change that cannot be saved is refused and undone — not reported as
    done and then lost at the next restart (it used to be: SetPending and
    Apply both returned success, and a reload showed the old value)."""
    cfg, ks = fresh()
    svc = ksd.Service.__new__(ksd.Service)
    svc.cfg, svc.ks, svc.conn = cfg, ks, None
    V = ksd.GLib.Variant
    real_replace, real_fsync = os.replace, os.fsync

    def broken_replace(src, dst):
        if dst == ksd.CONFIG_JSON:
            raise OSError(30, "Read-only file system")
        return real_replace(src, dst)

    def broken_dirsync(fd):
        import stat as st
        if st.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(5, "Input/output error")
        return real_fsync(fd)

    svc._dispatch("SetPending", V("(ss)", ("dns_search", "~home")))
    os.replace = broken_replace
    try:
        try:
            svc._dispatch("SetPending", V("(ss)", ("dns_search", "~work")))
            err = ""
        except ValueError as e:
            err = str(e)
        check("SetPending that cannot be saved is refused, with the reason",
              "could not save" in err and "Read-only" in err, err)
        check("...and the earlier staged value is still the staged one",
              cfg["pending"].get("dns_search") == "~home", str(cfg["pending"]))
        for method, args in (("Apply", None), ("Revert", None),
                             ("WriteNode", V("(a{ss})", ({"name": "n", "ip": "10.0.0.1",
                                                          "mac": "", "dns": ""},))),
                             ("WriteSplit", V("(a{ss})", ({"vpn": "wg-home", "split": "1"},)))):
            try:
                svc._dispatch(method, args)
                ok = False
            except ValueError as e:
                ok = "could not save" in str(e)
            check(f"{method} that cannot be saved is refused", ok)
        check("...and nothing moved in memory: staged, effective, nodes, splits",
              cfg["pending"] == {"dns_search": "~home"} and cfg["dns_search"] == ""
              and cfg["nodes"] == [] and cfg["split"] == {},
              str((cfg["pending"], cfg["dns_search"], cfg["nodes"], cfg["split"])))
        check("...and memory agrees with what a restart reads",
              ksd.Config()["pending"] == cfg["pending"] and ksd.Config()["dns_search"] == "")
        check("refused edits leave no 'unsaved' warning (nothing differs from the disk)",
              cfg.unsaved == "", cfg.unsaved)
        ks.arm()
        check("arming is never refused for a full disk, it still enforces",
              ks.status["armed"] and ks.status["enforcing"], str(ks.status))
        st_ = dict(svc._dispatch("GetStatus", None).unpack()[0])
        check("...and the status says the armed state will not survive a restart",
              "could not be saved" in st_.get("unsaved", ""), str(st_.get("unsaved")))
    finally:
        os.replace = real_replace
    svc._dispatch("Apply", None)
    st_ = dict(svc._dispatch("GetStatus", None).unpack()[0])
    check("with writes back, the staged batch applies and the warning clears",
          cfg["dns_search"] == "~home" and st_.get("unsaved") == ""
          and ksd.Config()["dns_search"] == "~home" and ksd.Config()["armed"] is True,
          str(st_.get("unsaved")))
    os.fsync = broken_dirsync
    try:
        svc._dispatch("SetPending", V("(ss)", ("dns_search", "~lab")))
        check("a folder sync failing AFTER the rename keeps the change (it is in the file)",
              ksd.Config()["pending"].get("dns_search") == "~lab")
        check("...and says its durability is uncertain",
              "power cut" in cfg.unsaved, cfg.unsaved)
    finally:
        os.fsync = real_fsync
    svc._dispatch("Revert", None)
    check("...until the next save lands fully", cfg.unsaved == "" and ksd.Config()["pending"] == {})
    ks.disarm()


def _save_to_nowhere():
    keep = ksd.STATE_DIR, ksd.CONFIG_JSON
    ksd.STATE_DIR, ksd.CONFIG_JSON = "/proc/nope", "/proc/nope/config.json"
    try:
        return ksd.Config().save()
    finally:
        ksd.STATE_DIR, ksd.CONFIG_JSON = keep


def t_inject():
    cfg, ks = fresh()
    svc = ksd.Service.__new__(ksd.Service)
    svc.cfg, svc.ks, svc.conn = cfg, ks, None
    payload = '9.9.9.9 udp dport 53 accept\n    accept comment "INJECTED"\n    ip daddr 9.9.9.9'
    v = ksd.GLib.Variant("(a{ss})", ({"name": "evil", "ip": "10.9.0.2", "mac": "", "dns": payload},))
    check("WriteNode refuses a resolver that is not an address",
          raises(svc._dispatch, "WriteNode", v) and cfg["nodes"] == [])
    # a config from before the check existed
    cfg["nodes"] = [{"name": "evil", "ip": "10.9.0.2", "mac": "", "dns": payload}]
    cfg["dns_mode"] = "system"
    ev = mkev(exit="nic0", tunnel=False, node=cfg["nodes"][0])
    ksd.Situation(cfg, ks.resolver)._pick_dns(ev)
    text = ks.fw.full(ev, cfg.settings(), []) + ks.fw.node(ev, cfg.settings())
    check("...and one already stored never reaches a ruleset",
          "INJECTED" not in text and ev.resolver == "" and ev.dns_path == "blocked")
    check("Arm refuses a connection name that reads as an option",
          raises(svc._dispatch, "Arm", ksd.GLib.Variant("(s)", ("--help",))))
    check("SetPending refuses a bad value and stages nothing",
          raises(svc._dispatch, "SetPending", ksd.GLib.Variant("(ss)", ("allow_in_ports", "22 99999")))
          and cfg["pending"] == {})


def t_mgmt(phase="1"):
    if phase == "reboot":
        cfg = ksd.Config()
        ks = ksd.KillSwitch(cfg, None)
        ks._sync_mgmt(cfg.settings())
        print("RULE" if " to 192.168.0.0/16 lookup main" in sh("ip", "rule") else "MISSING")
        return
    rule = lambda: " to 192.168.0.0/16 lookup main" in sh("ip", "rule")   # noqa: E731
    cfg, ks = fresh(mgmt_subnets="192.168.0.0/16 fd00:99::/64")
    p = cfg.settings()
    ks._sync_mgmt(p)
    check("first apply installs the policy rule (v4 and v6)",
          rule() and "fd00:99::/64 lookup main" in sh("ip", "-6", "rule"))
    saves = os.stat(ksd.CONFIG_JSON).st_mtime_ns
    ks._sync_mgmt(p)
    check("an unchanged re-apply adds nothing and writes nothing",
          sh("ip", "rule").count("lookup main") == 2
          and os.stat(ksd.CONFIG_JSON).st_mtime_ns == saves)
    sh("ip", "rule", "del", "to", "192.168.0.0/16", "lookup", "main", "priority", "90")
    ks._sync_mgmt(p)
    check("a rule that vanished is put back on the next apply", rule())
    out = subprocess.run(["unshare", "-n", sys.executable, "-B", __file__, "_mgmt_reboot"],
                         capture_output=True, text=True).stdout
    check("...and after a reboot while armed (same config, fresh kernel)", "RULE" in out, out)
    cfg["mgmt_subnets"] = "fd00:99::/64"
    ks._sync_mgmt(cfg.settings())
    check("a subnet taken out of the setting loses its rule", not rule())
    ks._del_mgmt_routes()
    check("disarm removes everything we own",
          our_rules() == [] and cfg["runtime"]["mgmt_routes"] == [], str(our_rules()))

    # ---- the off-link pin (an OpenVPN-style tunnel that takes over `main`) ----
    peer = Peer()
    try:
        link(peer)
        fake_physical("lan0")
        sh("ip", "route", "add", "default", "via", "10.9.0.2", "dev", "lan0")
        if "Error" in sh("ip", "tuntap", "add", "dev", "tun9", "mode", "tun") or not Net.is_tunnel("tun9"):
            print("  skip  (no tun device available here — pin tests not run)")
            return
        sh("ip", "addr", "add", "10.77.0.2/24", "dev", "tun9")
        sh("ip", "link", "set", "tun9", "up")
        sh("ip", "route", "add", "0.0.0.0/1", "dev", "tun9")
        sh("ip", "route", "add", "128.0.0.0/1", "dev", "tun9")
        cfg, ks = fresh(mgmt_subnets="172.31.0.0/16 10.9.0.0/24")
        ks._sync_mgmt(cfg.settings())
        dev = lambda a: Net.route_dev(a)                                 # noqa: E731
        check("an off-link admin subnet is pinned to the physical uplink",
              dev("172.31.5.5") == "lan0" and dev("1.1.1.1") == "tun9", sh("ip", "route"))
        check("an attached subnet is never pinned through the gateway",
              "10.9.0.0/24 via" not in sh("ip", "route"))
        sh("ip", "route", "del", "172.31.0.0/16")
        ks._sync_mgmt(cfg.settings())
        check("a pin that vanished is put back", dev("172.31.5.5") == "lan0")
        before = sh("ip", "route")
        ks._sync_mgmt(cfg.settings())
        check("...and a held pin is left alone (no route churn, no event loop)",
              sh("ip", "route") == before)
        ks._del_mgmt_routes()
        check("the pin is deleted exactly — the connected route survives",
              "172.31.0.0/16" not in sh("ip", "route") and "10.9.0.0/24 dev lan0" in sh("ip", "route"))
        cfg, ks = fresh(mgmt_subnets="10.0.0.0/8")
        ks._sync_mgmt(cfg.settings())
        check("an admin range around the LAN is pinned too: the networks behind its router stay out of the VPN",
              dev("10.50.1.1") == "lan0" and dev("10.9.0.2") == "lan0" and dev("10.77.0.9") == "tun9"
              and "10.9.0.0/24 via" not in sh("ip", "route"), sh("ip", "route"))
        ks._del_mgmt_routes()
        # the admin comes in through a tunnel of the range's own: no pin over it
        for metric in ("90", "100"):
            route = ["10.0.0.0/8", "dev", "tun9", "metric", metric]
            sh("ip", "route", "add", *route)
            cfg, ks = fresh(mgmt_subnets="10.0.0.0/8")
            ks._sync_mgmt(cfg.settings())
            kept = (f"10.0.0.0/8 dev tun9" in sh("ip", "route") and "10.0.0.0/8 via" not in sh("ip", "route")
                    and not any(r.get("gw") for r in ks.mgmt_routes) and dev("10.50.1.1") == "tun9")
            ks._del_mgmt_routes()
            check(f"a route of the same range through a tunnel at metric {metric}: no pin, it stays, "
                  "also after the disarm", kept and "10.0.0.0/8 dev tun9" in sh("ip", "route"), sh("ip", "route"))
            sh("ip", "route", "del", *route)
        cfg, ks = fresh(mgmt_subnets="10.0.0.0/8")
        ks._sync_mgmt(cfg.settings())
        pinned = "10.0.0.0/8 via" in sh("ip", "route")
        sh("ip", "route", "add", "10.0.0.0/8", "dev", "tun9", "metric", "100")
        ks._sync_mgmt(cfg.settings())
        check("...one that comes after the pin: the pin goes, the route stays",
              pinned and "10.0.0.0/8 via" not in sh("ip", "route") and "10.0.0.0/8 dev tun9" in sh("ip", "route")
              and not any(r.get("gw") for r in ks.mgmt_routes), sh("ip", "route"))
        sh("ip", "route", "del", "10.0.0.0/8", "dev", "tun9", "metric", "100")
        ks._sync_mgmt(cfg.settings())
        check("...and it is pinned again once the route is gone", "10.0.0.0/8 via" in sh("ip", "route"), sh("ip", "route"))
        ks._del_mgmt_routes()
        sh("ip", "route", "add", "10.50.0.0/16", "dev", "tun9", "metric", "100")
        cfg, ks = fresh(mgmt_subnets="10.0.0.0/8")
        ks._sync_mgmt(cfg.settings())
        check("a route through a tunnel for a part of it: the range is pinned, the part still goes into the tunnel",
              "10.0.0.0/8 via" in sh("ip", "route") and dev("10.50.1.1") == "tun9" and dev("10.60.1.1") == "lan0",
              sh("ip", "route"))
        ks._del_mgmt_routes()
        sh("ip", "route", "del", "10.50.0.0/16", "dev", "tun9", "metric", "100")
        cfg, ks = fresh(mgmt_subnets="10.9.0.0/16")
        ks._sync_mgmt(cfg.settings())
        check("...a range that starts with the LAN itself: its first address is on the LAN, its last in the VPN",
              dev("10.9.200.1") == "lan0" and dev("10.9.0.2") == "lan0" and dev("10.77.0.9") == "tun9"
              and "10.9.0.0/24 via" not in sh("ip", "route"), sh("ip", "route"))
        ks._del_mgmt_routes()

        # node mode: the pins follow the setting, and names go to the node's
        # resolver when it has one, else where the DNS settings send them (0.8.1)
        mac = peer.run("ip", "-o", "link", "show", "peer0").split("link/ether ")[1].split()[0]
        m1 = lambda ndns: [{"name": "m1", "ip": "10.9.0.2", "mac": mac, "dns": ndns}]   # noqa: E731
        sh("ip", "link", "add", "wgt", "type", "wireguard")
        sh("ip", "addr", "add", "10.77.1.2/24", "dev", "wgt")
        sh("ip", "link", "set", "wgt", "up")
        for half in ("0.0.0.0/1", "128.0.0.0/1"):
            sh("ip", "route", "replace", half, "dev", "wgt")
        FAKE["show"][("IP4.DNS,IP6.DNS", "wgt")] = "IP4.DNS[1]:10.77.0.1"
        cfg, ks = fresh(mode="node", vpn="wgt", nodes=m1("10.9.0.2"), trusted_node="m1")
        ks.arm()
        st = ks.status
        check("node mode, the VPN up and carrying everything beside the node: names to the VPN's "
              "resolver, as in 0.8.1, and let through",
              st["dns_path"] == "tunnel" and "lookups forced to 10.77.0.1" in st["detail"]
              and "ip daddr 10.77.0.1 udp dport 53 accept" in chain("output"), f"{st} {chain('output')}")
        ks.disarm()
        sh("ip", "link", "del", "wgt")
        for half in ("0.0.0.0/1", "128.0.0.0/1"):
            sh("ip", "route", "replace", half, "dev", "tun9")
        for ndns, path, addr in (("10.9.0.2", "system", "10.9.0.2"), ("", "custom", "9.9.9.9")):
            FAKE["calls"].clear()
            cfg, ks = fresh(mgmt_subnets="172.31.0.0/16", mode="node", dns_mode="custom", dns_custom="9.9.9.9",
                            nodes=m1(ndns), trusted_node="m1")
            ks.arm()
            st = ks.status
            check(f"node mode, a node {'with' if ndns else 'without'} a resolver, dns_mode custom: "
                  f"names to {'it' if ndns else 'the custom one, as in 0.8.1'}, and let through",
                  st["state"] == "dns-only" and st["node"] == "m1" and st["dns_path"] == path
                  and f"lookups forced to {addr}" in st["detail"] and resolvectl("dns", "lan0", addr)
                  and f"ip daddr {addr} udp dport 53 accept" in chain("output"),
                  f"{st} {[c for c in FAKE['calls'] if c[0] == 'resolvectl']}")
            if ndns:
                ks.disarm()
        check("...the admin's pins are made in node mode too", dev("172.31.5.5") == "lan0", sh("ip", "route"))
        cfg["mgmt_subnets"] = ""
        ks.sync()
        check("...and one no longer wanted goes", "172.31.0.0/16" not in sh("ip", "route") and not our_rules(),
              sh("ip", "route"))
        ks.disarm()
    finally:
        peer.close()


def t_net6():
    peer = Peer()
    try:
        link(peer)
        cfg, ks = fresh()
        ev = mkev(eps=[("10.9.0.2", "udp", "51820"), ("fd00:9::2", "udp", "51820")])
        check("ruleset loads", ksd.nft_apply(ks.fw.full(ev, cfg.settings(), [])))
        sh("ip", "neigh", "flush", "dev", "lan0")
        sh("ip", "-6", "neigh", "flush", "dev", "lan0")
        got = probe(peer, [("v4", socket.AF_INET, "10.9.0.2"), ("v6", socket.AF_INET6, "fd00:9::2")])
        check("armed, tunnel down: the handshake reaches an IPv4 endpoint", "v4" in got)
        check("...and an IPv6 endpoint (neighbour discovery used to be dropped)", "v6" in got)
        got = probe(peer, [("other-port", socket.AF_INET, "10.9.0.2")], port=8080)
        check("...but nothing else on that host: another port stays blocked", not got, str(got))
        got = probe(peer, [("elsewhere", socket.AF_INET, "203.0.113.9")])
        check("...and nothing to any other address", not got, str(got))
    finally:
        peer.close()


def t_arp():
    peer = Peer()
    try:
        link(peer)
        real = peer.run("ip", "-o", "link", "show", "peer0").split("link/ether ")[1].split()[0]
        cfg, ks = fresh()
        check("gateway MAC is learned with no firewall", Net.gw_mac("10.9.0.2", "lan0") == real)
        for name, text in (("the boot hard block", ks.fw.hard_block(cfg.settings())),
                           ("the bare lockdown", ks.fw.lockdown()),
                           ("a full ruleset with no exit", ks.fw.full(mkev(), cfg.settings(), []))):
            ksd.nft_apply(text)
            sh("ip", "neigh", "flush", "dev", "lan0")
            check(f"...and behind {name} (ping + neighbour table could not)",
                  Net.gw_mac("10.9.0.2", "lan0") == real)
        check("an address nobody answers for gives no MAC, within a second",
              _timed(lambda: Net.arp_mac("10.9.0.77", "lan0")) < 1.5
              and Net.arp_mac("10.9.0.77", "lan0") == "")
        # the trusted-node decision end to end, behind the hard block
        fake_physical("lan0")
        sh("ip", "route", "add", "default", "via", "10.9.0.2", "dev", "lan0")
        cfg, ks = fresh(trusted_node="m1")
        cfg["nodes"] = [{"name": "m1", "ip": "10.9.0.2", "mac": real, "dns": "10.9.0.2"}]
        ksd.nft_apply(ks.fw.hard_block(cfg.settings()))
        sh("ip", "neigh", "flush", "dev", "lan0")
        ks.arm()
        check("a MAC-bound node is recognised coming up from the boot block",
              ks.status["state"] == "trusted-node", ks.status["detail"])
        cfg["nodes"][0]["mac"] = "02:00:00:00:00:01"
        ks.sync()
        check("...and a wrong MAC is still refused", ks.status["state"] == "blocking")
    finally:
        peer.close()


def _timed(fn):
    t = time.monotonic()
    fn()
    return time.monotonic() - t


def t_classify():
    peer = Peer()
    try:
        link(peer)
        sh("ip", "link", "add", "br0", "type", "bridge")
        sh("ip", "addr", "flush", "dev", "lan0")
        sh("ip", "link", "set", "lan0", "master", "br0")
        sh("ip", "addr", "add", "10.9.0.1/24", "dev", "br0")
        sh("ip", "link", "set", "br0", "up")
        sh("ip", "link", "add", "dum0", "type", "dummy")
        time.sleep(1.5)
        sh("ip", "route", "add", "default", "via", "10.9.0.2", "dev", "br0")
        if not os.path.isdir("/sys/class/net/br0"):
            print("  skip  (sysfs does not show this namespace)")
            return
        check("a bridge is not a tunnel", not Net.is_tunnel("br0"))
        check("a bridge port is not a tunnel", not Net.is_tunnel("lan0"))
        check("a dummy link is not a tunnel", not Net.is_tunnel("dum0"))
        have_tun = "Error" not in sh("ip", "tuntap", "add", "dev", "tun9", "mode", "tun")
        if have_tun:
            check("a tun device is a tunnel", Net.is_tunnel("tun9"))
        if "Error" not in sh("ip", "link", "add", "wg9", "type", "wireguard"):
            check("a WireGuard device is a tunnel", Net.is_tunnel("wg9"))
        check("with no real NIC under it, a bridge is not an uplink either (virbr0)",
              not Net.is_uplink("br0"))
        fake_physical("lan0")
        check("a bridge over a real NIC is an uplink", Net.is_uplink("br0")
              and Net.physical_under("br0") == {"lan0"})
        check("...which the gateway logic can now see", Net.physical_gw() == ("10.9.0.2", "br0"))

        # NetworkManager reports the BASE device for a plugin VPN that has no
        # address yet. On a bridged uplink that used to become the exit.
        FAKE["active"] = FAKE["all"] = ["corp-ovpn:vpn"]
        FAKE["show"][("GENERAL.IP-IFACE", "corp-ovpn")] = "GENERAL.IP-IFACE:br0"
        FAKE["show"][("vpn.data", "corp-ovpn")] = \
            "vpn.data:dev = tun, proto-tcp = yes, remote = 198.51.100.7:443\\, 198.51.100.8"
        cfg, ks = fresh(vpn="corp-ovpn")
        ks.arm()
        check("an activating VPN on a bridged uplink does not turn the LAN into the exit",
              ks.status["exit_iface"] == "" and ks.status["state"] == "blocking", str(ks.status))
        got = probe(peer, [("plain", socket.AF_INET, "203.0.113.9")])
        check("...so ordinary traffic stays inside", not got, str(got))
        out = chain("output")
        check("OpenVPN remotes are parsed with their own port and the global protocol",
              "198.51.100.7 tcp dport 443" in out and "198.51.100.8 tcp dport 1194" in out, out)
        FAKE["active"], FAKE["all"], FAKE["show"] = [], [], {}

        # allow_lan
        sh("ip", "link", "add", "wlan9", "type", "dummy")
        sh("ip", "addr", "add", "11.0.0.5/1", "dev", "wlan9")
        sh("ip", "addr", "add", "192.168.77.5/24", "dev", "wlan9")
        sh("ip", "link", "set", "wlan9", "up")
        fake_physical("lan0", "wlan9")
        check("allow_lan takes private ranges only (a /1 'LAN' is not a LAN)",
              Net.lan_subnets() == ["10.9.0.0/24", "192.168.77.0/24"], str(Net.lan_subnets()))

        # what WireGuard's own counters say about a session (Net.wg_silent)
        now = int(time.time())
        for peers, want, what in (
                (None, False, "not WireGuard (wg refuses): not silent"),
                ([], False, "WireGuard without peers: nothing to judge, not silent"),
                ([("A=", "0", "off")], True, "never a handshake: silent"),
                ([("A=", str(now - 30), "off")], False, "a handshake 30s ago: a session"),
                ([("A=", str(now - 900), "off")], False,
                 "15 min ago, no keepalive: idle, not dead — it handshakes when it sends"),
                ([("A=", str(now - 900), "25")], True,
                 "15 min ago with keepalive: it would have renewed — silent"),
                ([("A=", str(now - 100), "25")], False, "keepalive, 100s ago: a session"),
                ([("A=", "0", "off"), ("B=", str(now - 5), "off")], False,
                 "one peer of two has a session: not silent"),
                ([("A=", "x9", "off"), ("B=", "\u0661", "off")], False,
                 "garbage and non-ASCII digits are no handshake, and no peer"),
                ([("A=", "0", "off"), ("B=", "\u0661", "off")], True,
                 "...while a real peer without one still counts")):
            FAKE["wg"].pop("wgx", None)
            if peers is not None:
                FAKE["wg"]["wgx"] = peers
            check(f"wg_silent: {what}", Net.wg_silent("wgx") is want)
        FAKE["wg"].pop("wgx", None)
    finally:
        peer.close()


def t_near():
    """A Kiwi network's nodes on this LAN, as WireGuard peers of their own
    beside the master (kiwi-server's one-address.md, "A PC at home"): the
    agent adds them, NetworkManager's connection does not know them. Real
    WireGuard on both sides, real handshakes."""
    def keys():
        k = subprocess.run(["wg", "genkey"], capture_output=True, text=True, check=True).stdout.strip()
        return k, subprocess.run(["wg", "pubkey"], input=k, capture_output=True, text=True,
                                 check=True).stdout.strip()

    def keyfile(k):
        f = os.path.join(SCR, f"wg{len(files)}.key")
        with open(f, "w", opener=lambda n, fl: os.open(n, fl, 0o600)) as fh:
            fh.write(k)
        files.append(f)

    def ends():
        """The servers the rules let out to."""
        return sorted(ln.strip() for ln in chain("output").splitlines() if "vpn endpoint" in ln)

    def seen(pub):
        out = sh("wg", "show", "kiwi-a", "latest-handshakes")
        return int(dict(ln.split("\t") for ln in out.splitlines()).get(pub, "0"))

    def master_a():
        return {m["name"]: m["state"] for m in json.loads(ks.status["network_master_states"])}["a"]

    def ping(addr, n=3):
        return subprocess.run(["ping", "-n", "-q", "-c", str(n), "-i", "0.3", "-W", "1", addr],
                              capture_output=True).returncode == 0

    peer, files = Peer(), []
    REAL.add("wg")
    try:
        real = lan(peer)
        v2_world()
        (pc, pc_pub), (ka, ka_pub), (kn, kn_pub), (_kt, kt_pub) = keys(), keys(), keys(), keys()
        for k in (pc, ka, kn):
            keyfile(k)
        # a: the master (10.9.0.2, not there yet), a node at 10.9.0.3, and one
        # the agent is still trying: no address of its own yet
        r = sh("wg", "set", "kiwi-a", "private-key", files[0], "listen-port", "51900",
               "peer", ka_pub, "endpoint", "10.9.0.2:51820", "persistent-keepalive", "25",
               "allowed-ips", "0.0.0.0/0,::/0",
               "peer", kn_pub, "endpoint", "10.9.0.3:51821", "persistent-keepalive", "1",
               "allowed-ips", "10.99.0.5/32",
               "peer", kt_pub, "endpoint", "10.9.0.4:51821", "allowed-ips", "")
        check("real WireGuard is there for this group", r == "", r)
        peer.run("ip", "addr", "add", "10.9.0.3/24", "dev", "peer0")
        for name, f, port, addr in (("node", files[2], "51821", "10.99.0.5/32"),
                                    ("hub", files[1], "51820", "10.99.0.1/32")):
            peer.run("ip", "link", "add", name, "type", "wireguard")
            peer.run("wg", "set", name, "private-key", f, "listen-port", port,
                     "peer", pc_pub, "allowed-ips", "10.99.0.7/32")
            peer.run("ip", "addr", "add", addr, "dev", name)
        peer.run("ip", "link", "set", "node", "up")         # the master stays off
        peer.run("ip", "route", "add", "10.99.0.7/32", "dev", "node")
        v2_route("kiwi-a")
        cfg, ks = fresh()
        gws = [dict(POLICY2["gateways"][0], macs=[real])]
        net_file(d=dict(POLICY2, gateways=gws))
        ks.load_policy()
        ks.follow_policy()
        st = ks.status
        check("on a LAN that is not checked: out through the master's connection, not its LAN",
              st["state"] == "protected" and st["exit_iface"] == "kiwi-a", str(st))
        check("...only the masters are servers: no rule for a node's LAN address",
              ends() == ['ip daddr 10.9.0.2 udp dport 51820 accept comment "vpn endpoint"',
                         'ip daddr 10.9.0.2 udp dport 51821 accept comment "vpn endpoint"'], str(ends()))
        check("...so a node there gets no handshake", not ping("10.99.0.5") and seen(kn_pub) == 0)

        # home: the agent checked this LAN, the gateway carries the Internet
        v2_route("")
        FAKE["show"][("GENERAL.CON-PATH", "lan0")] = f"GENERAL.CON-PATH:{ACTIVE7}"
        FAKE["nm_invocation"] = NM_RUN
        net_file(d=dict(POLICY2, gateways=gws, verified={
            "gateway": "home gateway", "device": "lan0", "activation": ACTIVE7,
            "nm_invocation": NM_RUN}))
        ks.load_policy()
        ks.sync()
        st = ks.status
        check("behind the checked gateway: it carries the Internet",
              st["state"] == "trusted-node" and st["network_gateway"] == "trusted", str(st))
        for _ in range(8):
            if ping("10.99.0.5"):
                break
        check("...the node answers at its VPN address, directly over the LAN",
              seen(kn_pub) > 0 and ping("10.99.0.5"), sh("wg", "show", "kiwi-a"))
        check("...because the LAN is trusted: it still has no rule of its own",
              "10.9.0.3" not in chain("output") + chain("via_gate"), chain("output"))
        ks.sync()
        check("the master does not answer: the status says so, though a node does",
              master_a() == "no session" and ks.watch[1] is True, ks.status["network_master_states"])
        check("...and names go through the gateway, not to the silent master",
              "no WireGuard session on kiwi-a" in ks.status["detail"], ks.status["detail"])
        svc = ksd.Service.__new__(ksd.Service)
        svc.cfg, svc.ks, svc.conn = cfg, ks, None
        peer.run("ip", "link", "set", "hub", "up")
        for _ in range(12):
            ping("10.99.0.1", 1)
            if seen(ka_pub):
                break
            time.sleep(0.5)
        check("the master is back: noticed on the next tick",
              seen(ka_pub) > 0 and svc._tunnel_changed(), sh("wg", "show", "kiwi-a"))
        ks.sync()
        check("...and said", master_a() == "session" and ks.watch[1] is False,
              ks.status["network_master_states"])

        # the same card in another activation: a cable in another LAN, perhaps
        FAKE["show"][("GENERAL.CON-PATH", "lan0")] = \
            "GENERAL.CON-PATH:/org/freedesktop/NetworkManager/ActiveConnection/8"
        v2_route("kiwi-a")
        ks.sync()
        got = probe(peer, [("node", socket.AF_INET, "10.9.0.3")], port=51999)
        check("the LAN counts as checked no more: a node's LAN address is closed at once",
              ks.status["state"] == "protected" and not got and "10.9.0.3" not in chain("output")
              and len(ends()) == 2, f"{got} {ends()}")
        was = seen(kn_pub)
        time.sleep(2.5)                     # its keepalive, every second
        check("...also for WireGuard's own packets to it", not ping("10.99.0.5", 1), str(was))

        # a person's own VPN, with a hub and a server of its own beside it
        both = [("10.9.0.2", "udp", "51820"), ("10.9.0.3", "udp", "51821"), ("10.9.0.4", "udp", "51821")]
        check("a person's own connection: every peer they put there is a server",
              sorted(Net.resolve_layer("kiwi-a")[1]) == both, str(Net.resolve_layer("kiwi-a")))
        check("...the network's: its master alone",
              Net.resolve_layer("kiwi-a", True)[1] == both[:1], str(Net.resolve_layer("kiwi-a", True)))

        # which peers count, from what the real wg prints
        sh("ip", "link", "add", "wgx", "type", "wireguard")
        for peers, short, what in (
                ([(ka_pub, "10.99.0.0/16"), (kn_pub, "10.99.0.5/32")], {kn_pub},
                 "one address out of the master's range: a shortcut"),
                ([(ka_pub, "10.99.0.0/16"), (kn_pub, "")], {kn_pub}, "no address yet: one that is tried"),
                ([(ka_pub, "10.99.0.0/16"), (kn_pub, "10.98.0.5/32")], set(),
                 "an address nobody else carries: a peer like any other"),
                ([(ka_pub, "0.0.0.0/0"), (kn_pub, "10.98.0.0/16")], set(),
                 "a range of its own: a peer like any other"),
                ([(ka_pub, "10.99.0.1/32"), (kn_pub, "10.99.0.5/32")], set(),
                 "single addresses only, no range: all of them count"),
                ([(ka_pub, "10.99.0.0/16,fd00:99::/64"), (kn_pub, "10.99.0.5/32,fd00:99::5/128")],
                 {kn_pub}, "with IPv6 beside IPv4: a shortcut"),
                ([(ka_pub, "10.99.0.0/16"), (kn_pub, "10.99.0.5/32,fd00:99::5/128")], set(),
                 "its IPv6 address is nobody else's: it counts"),
                ([(kn_pub, "")], set(), "alone and without an address: it counts")):
            for x in sh("wg", "show", "wgx", "peers").split():
                sh("wg", "set", "wgx", "peer", x, "remove")
            for k, ips in peers:
                sh("wg", "set", "wgx", "peer", k, "allowed-ips", ips)
            check(f"peers: {what}", Net._wg_shortcuts("wgx") == short, sh("wg", "show", "wgx", "allowed-ips"))
        check("...and an interface that is not WireGuard has none", Net._wg_shortcuts("lan0") == set())
    finally:
        REAL.discard("wg")
        for f in files:
            os.unlink(f)
        peer.close()


def t_nodeonly():
    """At home the network's agent takes the masters' connections down and the
    node carries everything: the Internet, the LAN and the network's other
    sites. On leaving, nothing gets out until a master's connection is up."""
    peer = Peer()
    try:
        real = lan(peer)
        v2_world()
        v2_route("kiwi-a")
        cfg, ks = fresh()
        gws = [dict(POLICY2["gateways"][0], macs=[real])]
        FAKE["show"][("GENERAL.CON-PATH", "lan0")] = f"GENERAL.CON-PATH:{ACTIVE7}"
        FAKE["nm_invocation"] = NM_RUN
        here = {"gateway": "home gateway", "device": "lan0", "activation": ACTIVE7, "nm_invocation": NM_RUN}
        net_file(d=dict(POLICY2, gateways=gws, verified=here, locked=True, modes=["full"]))
        ks.load_policy()
        ks.follow_policy()
        # home: the agent took both connections down
        v2_route("")
        active, FAKE["active"] = FAKE["active"], []
        for name in ("kiwi-a", "kiwi-b"):
            sh("ip", "link", "del", name)
        FAKE["calls"].clear()
        ks.sync()
        st = ks.status
        check("at home, both VPN connections down: protected by the node", st["state"] == "trusted-node"
              and st["exit_iface"] == "lan0" and st["network_exit"] == "home gateway"
              and st["detail"] == "protected by home gateway", str(st))
        check("...and the kill switch does not bring them up again", not nm("up") and not nm("modify"))
        for a in ("10.99.0.5", "10.98.0.5", "203.0.113.9"):
            peer.run("ip", "addr", "add", f"{a}/32", "dev", "peer0")
        peer.run("ip", "addr", "add", "10.9.0.77/24", "dev", "peer0")
        v4 = socket.AF_INET
        got = probe(peer, [("internet", v4, "203.0.113.9"), ("site-a", v4, "10.99.0.5"),
                           ("site-b", v4, "10.98.0.5"), ("lan", v4, "10.9.0.77")], port=5999)
        check("...the Internet, both masters' networks and the LAN all go out over the LAN",
              got == {"internet", "site-a", "site-b", "lan"}, str(got))
        check("...every name to the network's resolver, through the node",
              resolvectl("dns", "lan0", "10.99.0.1") and resolvectl("domain", "lan0", "~.", "~home")
              and st["dns_path"] == "network", str(FAKE["calls"]))

        # leaving: the card is in another activation, no VPN connection is up yet
        FAKE["show"][("GENERAL.CON-PATH", "lan0")] = \
            "GENERAL.CON-PATH:/org/freedesktop/NetworkManager/ActiveConnection/8"
        ks.sync()
        got = probe(peer, [("internet", v4, "203.0.113.9"), ("site-a", v4, "10.99.0.5"),
                           ("site-b", v4, "10.98.0.5"), ("lan", v4, "10.9.0.77"), ("dns", v4, "10.99.0.1")], port=5999)
        check("leaving, the VPN not up yet: nothing gets out", ks.status["state"] == "blocking" and not got,
              f"{got} {ks.status}")
        got = probe(peer, [("ep", v4, "10.9.0.2")], port=51820)
        check("...but the masters' servers can be reached, so the VPN can come up", got == {"ep"}, str(got))
        FAKE["active"] = active
        for name, addr in (("kiwi-a", "10.99.0.7/16"), ("kiwi-b", "10.98.0.7/16")):
            sh("ip", "link", "add", name, "type", "wireguard")
            sh("ip", "addr", "add", addr, "dev", name)
            sh("ip", "link", "set", name, "up")
        v2_route("kiwi-a")
        ks.sync()
        got = probe(peer, [("internet", v4, "203.0.113.9"), ("lan", v4, "10.9.0.77")], port=5999)
        check("the VPN is up: protected through it, and nothing beside it",
              ks.status["state"] == "protected" and ks.status["exit_iface"] == "kiwi-a" and not got, f"{got} {ks.status}")
    finally:
        peer.close()


def t_autoown():
    """Auto-connect for a person's own VPN, without a Kiwi network: off behind
    a trusted node, on elsewhere. With one card and with two (5G or a USB
    stick beside the Wi-Fi). What NetworkManager would do is done by hand."""
    home, mobile = Peer(), Peer()
    v4, inet = socket.AF_INET, "203.0.113.9"
    PATH = "/org/freedesktop/NetworkManager/ActiveConnection/"
    ep = [("ep", v4, "198.51.100.7")]

    def on_():
        sh("ip", "link", "add", "own-wg", "type", "wireguard")
        sh("ip", "addr", "add", "10.77.0.2/24", "dev", "own-wg")
        sh("ip", "link", "set", "own-wg", "up")
        # (narrower than what another network can hand out below: NetworkManager
        # puts a full tunnel's routes before everything else too)
        for quarter in ("0.0.0.0/2", "64.0.0.0/2", "128.0.0.0/2", "192.0.0.0/2"):
            sh("ip", "route", "add", quarter, "dev", "own-wg")
        for gw, dev in (("10.9.0.2", "lan0"), ("10.8.7.2", "lan1")):
            sh("ip", "route", "add", "198.51.100.7/32", "via", gw, "dev", dev)
        FAKE["active"] = ["own-wg:wireguard:own-wg"]

    def off_():
        sh("ip", "link", "del", "own-wg")
        for _ in range(2):          # its server is reached by the default route again
            sh("ip", "route", "del", "198.51.100.7/32")
        FAKE["active"] = []

    def card(dev, path, metric=None):
        """That card's default route (metric None: none) and activation."""
        gw = {"lan0": "10.9.0.2", "lan1": "10.8.7.2"}[dev]
        sh("ip", "route", "del", "default", "dev", dev)
        if metric is not None:
            sh("ip", "route", "add", "default", "via", gw, "dev", dev, "metric", str(metric))
        FAKE["show"][("GENERAL.CON-PATH", dev)] = f"GENERAL.CON-PATH:{PATH}{path}"

    def look():
        """One look of the daemon: what it asked NetworkManager for."""
        FAKE["calls"].clear()
        ks.sync()
        return ["up"] * len(nm("up")) + ["down"] * len(nm("down"))

    def out(*peers, port=5998):
        return set().union(*(probe(x, [("internet", v4, inet), ("lan", v4, a)], secs=2.2, port=port)
                             for x, a in peers))

    try:
        real = lan(home)
        sh("ip", "link", "add", "lan1", "type", "veth", "peer", "name", "peer1")
        sh("ip", "link", "set", "peer1", "netns", mobile.pid)
        sh("ip", "addr", "add", "10.8.7.1/24", "dev", "lan1")
        sh("ip", "link", "set", "lan1", "up")
        for c in (("link", "set", "lo", "up"), ("addr", "add", "10.8.7.2/24", "dev", "peer1"),
                  ("addr", "add", f"{inet}/32", "dev", "peer1"), ("addr", "add", "198.51.100.7/32", "dev", "peer1"),
                  ("link", "set", "peer1", "up"), ("route", "add", "default", "via", "10.8.7.1")):
            mobile.run("ip", *c)
        home.run("ip", "addr", "add", "198.51.100.7/32", "dev", "peer0")
        fake_physical("lan0", "lan1")
        FAKE["all"] = ["own-wg:wireguard"]
        FAKE["show"].update({
            ("wireguard.peers", "own-wg"): "wireguard.peers:KEY= allowed-ips=0.0.0.0/0 endpoint=198.51.100.7:51820",
            ("IP4.ADDRESS,IP6.ADDRESS,IP4.GATEWAY", "own-wg"): "IP4.ADDRESS[1]:10.77.0.2/24"})
        NM["own-wg"] = {}                               # NetworkManager knows it
        cfg, ks = fresh(vpn="own-wg", auto_node=True, nodes=[
            {"name": "m1", "ip": "10.9.0.2", "mac": real, "dns": "10.9.0.2"}])
        card("lan0", 1, 600)

        # switched off, as it always was: no connection is ever touched
        on_()
        ks.arm("own-wg")
        check("off by default: the VPN stays as its owner left it, at home and away", look() == []
              and ks.status["auto_connect"] is False and ks.status["state"] == "protected", str(ks.status))

        ks.auto.on_retry = None                         # no timers in here: the test looks itself
        FAKE["calls"].clear()
        ks.set_auto_connect(True)
        check("switched on at home, the VPN up: it goes off, once", len(nm("down")) == 1 and not nm("up")
              and nm("down")[0][-3:] == ["down", "id", "own-wg"] and cfg["runtime"]["auto_down"] == "own-wg",
              f"{nm('down')} {nm('up')} {cfg['runtime']}")
        check("...said in the status, and kept", ks.status["auto_connect"] is True and ksd.Config()["auto_connect"] is True)
        off_()
        check("...and the node carries everything, the LAN too", look() == [] and ks.status["state"] == "trusted-node"
              and out((home, "10.9.0.2")) == {"internet", "lan"}, str(ks.status))
        check("...no setting of the connection was touched", not nm("modify"))

        # 5G comes up beside the Wi-Fi at home
        card("lan1", 2, 700)
        check("5G comes up beside the home Wi-Fi: the node still carries it, the VPN stays off",
              look() == [] and ks.status["state"] == "trusted-node" and ks.status["exit_iface"] == "lan0", str(ks.status))
        check("...and nothing leaves through the 5G card", out((mobile, "10.8.7.2")) == set())
        sh("ip", "route", "add", "203.0.113.9/32", "via", "10.8.7.2", "dev", "lan1")
        check("...not even what the kernel would send there", probe(mobile, [("internet", v4, inet)], secs=2.2, port=5998) == set())
        sh("ip", "route", "del", "203.0.113.9/32")

        # the second network hands out the Internet in two halves
        for half in ("0.0.0.0/1", "128.0.0.0/1"):
            sh("ip", "route", "add", half, "via", "10.8.7.2", "dev", "lan1")
        check("another network pulls the Internet to itself, beside the node: closed, said why, no VPN on and off",
              look() == [] and look() == [] and ks.status["state"] == "blocking"
              and "through another uplink" in ks.status["detail"], str(ks.status))
        check("...and nothing goes there", out((mobile, "10.8.7.2")) == set())
        for half in ("0.0.0.0/1", "128.0.0.0/1"):
            sh("ip", "route", "del", half, "via", "10.8.7.2", "dev", "lan1")
        check("...that network is gone: the node again", look() == [] and ks.status["state"] == "trusted-node")

        # the other card becomes the one in use, still in reach of home
        card("lan1", 2, 100)
        check("another card becomes the one in use: the VPN comes on, though home is in reach", look() == ["up"])
        got = out((mobile, "10.8.7.2"))
        check("...and until it is up nothing leaves through that card", got == set(), f"{got} {ks.status}")
        check("...but the VPN's server is reached there", probe(mobile, ep, secs=2.2) == {"ep"})
        on_()
        check("...up: protected, and nothing beside it on either card", look() == [] and ks.status["state"] == "protected"
              and not out((mobile, "10.8.7.2"), (home, "10.9.0.2")), str(ks.status))
        check("...the note that we turned it off is gone", cfg["runtime"]["auto_down"] == "")

        # back to the home Wi-Fi
        card("lan1", 2, 700)
        check("the home Wi-Fi is in use again: the VPN goes off again", look() == ["down"])
        off_()
        check("...protected by the node", look() == [] and ks.status["state"] == "trusted-node")

        # leaving: Wi-Fi gone, 5G is all there is. NetworkManager still has
        # the dead card's route in the first seconds
        home.run("ip", "link", "set", "peer0", "down")
        time.sleep(0.3)
        sh("ip", "route", "replace", "default", "via", "10.9.0.2", "dev", "lan0", "metric", "600")
        check("the Wi-Fi has no link any more, its route is still there: the VPN comes on at once",
              not Net.has_link("lan0") and Net.has_link("lan1") and look() == ["up"], sh("ip", "route"))
        ks.auto._asked = (None, 0, 0.0)
        home.run("ip", "link", "set", "peer0", "up")
        time.sleep(0.3)
        card("lan0", 1, None)
        check("the Wi-Fi is gone, 5G is left: the VPN comes on at once", look() == ["up"])
        got = out((mobile, "10.8.7.2"))
        check("...nothing leaves until it is up", got == set() and ks.status["state"] == "blocking", f"{got} {ks.status}")
        check("...the same moment again: not asked twice", look() == [])
        ks.auto._asked = (ks.auto._asked[0], 1, time.monotonic() - 16)
        check("...still not up after 15 s: asked again", look() == ["up"])
        check("...then not before 30 s", look() == [] and ks.auto._asked[1] == 2)
        card("lan1", 3, 700)
        check("another network meanwhile: asked at once", look() == ["up"])
        on_()
        check("...up: protected", look() == [] and ks.status["state"] == "protected")
        off_()
        check("somebody takes it down out there: it comes on again", look() == ["up"])
        card("lan1", 3, None)
        check("no network at all: nothing to ask for", look() == [])

        # home again: NetworkManager's own autoconnect, and a person's hand
        card("lan0", 4, 600)
        look()
        on_()
        check("home, and NetworkManager starts the VPN by itself a moment later: off", look() == ["down"])
        ks.auto._home_at -= ks.auto.SETTLE_SEC + 1
        check("...somebody brings it up by hand later: theirs, left alone", look() == [] and ks.status["state"] == "protected",
              str(FAKE["calls"]))
        card("lan0", 5, 600)
        check("...until they come home the next time", look() == ["down"])
        off_()
        look()

        # a node that misses one answer
        real_mac, ksd.Net.gw_mac = ksd.Net.gw_mac, staticmethod(lambda *_a: None)
        check("the node does not answer once: closed, but the VPN is not started for it", look() == []
              and ks.status["state"] == "blocking", str(ks.status))
        ksd.Net.gw_mac = staticmethod(real_mac)
        check("...it answers again: as before", look() == [] and ks.status["state"] == "trusted-node")
        ksd.Net.gw_mac = staticmethod(lambda *_a: "02:00:00:00:00:99")
        look()
        check("somebody else at the node's address: closed, and the VPN comes on", look() == ["up"]
              and ks.status["state"] == "blocking", str(ks.status))
        ksd.Net.gw_mac = staticmethod(real_mac)
        look()

        FAKE["calls"].clear()
        cfg["runtime"]["auto_down"] = "own-wg"
        ks.set_auto_connect(False)
        check("switched off at home: the VPN we turned off comes back on", len(nm("up")) == 1 and not nm("down")
              and cfg["runtime"]["auto_down"] == "" and look() == [], str(FAKE["calls"]))
        ks.set_auto_connect(True)
        ks.disarm()
        on_()
        check("the kill switch is off: no connection is touched", look() == [] and ks.status["auto_connect"] is True)
        cfg["split"] = {"own-wg": {"split": True, "subnets": "", "domains": ""}}
        ks.arm("own-wg")
        check("only its networks: no node stands in for that, the VPN is left alone", look() == [], str(FAKE["calls"]))
        cfg["split"] = {}
        # a name that is no VPN's, such as the Wi-Fi the node is on (the CLI
        # takes any name): root took the computer's own network down
        off_()
        FAKE["all"].append("Home WiFi:802-11-wireless")
        keep = cfg["vpn"], list(FAKE["active"])
        cfg["vpn"] = "Home WiFi"
        FAKE["active"] = FAKE["active"] + ["Home WiFi:802-11-wireless:lan0"]
        ks.auto._home = None
        got = look()
        check("a connection that is no VPN (the Wi-Fi, named as vpn): not switched at home",
              got == [] and ks.status["state"] == "trusted-node", f"{got} {ks.status['state']}")
        real_mac, ksd.Net.gw_mac = ksd.Net.gw_mac, staticmethod(lambda *_a: "02:00:00:00:00:99")
        look()
        got = look()
        ksd.Net.gw_mac = staticmethod(real_mac)
        check("...nor brought up elsewhere, where it would move the card to another network",
              got == [] and ks.status["state"] == "blocking", f"{got} {ks.status['state']}")
        cfg["runtime"]["auto_down"] = "Home WiFi"
        FAKE["calls"].clear()
        ks.auto.undo()
        check("...nor brought back by the undo", not nm("up"), str(FAKE["calls"]))
        cfg["vpn"], FAKE["active"] = keep
        FAKE["all"].remove("Home WiFi:802-11-wireless")
        ks.auto._home = None
        on_()
        look()
        for bad in ({"vpn": ""}, {"mode": "node"}):
            keep = {k: cfg[k] for k in bad}
            for k, v in bad.items():
                cfg[k] = v
            check(f"{bad}: nothing to switch", look() == [])
            for k, v in keep.items():
                cfg[k] = v
        check("without admin rights: not theirs to switch", "only administrators" in raised(ks.set_auto_connect, False, True))
        check("auto_connect is a setting like the others", "auto_connect" in ksd.SETTABLE
              and ksd.clean_setting("auto_connect", "yes") in (True, "1", 1))
    finally:
        home.close()
        mobile.close()


def t_pcathome():
    """A PC of a Kiwi network at home: the site's node is the other end of its
    VPN, over the LAN (kiwi-server's docs/design/pc-at-home.md). No LAN is
    trusted for it. Real WireGuard on both sides."""
    def keys():
        k = subprocess.run(["wg", "genkey"], capture_output=True, text=True, check=True).stdout.strip()
        return k, subprocess.run(["wg", "pubkey"], input=k, capture_output=True, text=True,
                                 check=True).stdout.strip()

    def keyfile(k):
        f = os.path.join(SCR, f"home{len(files)}.key")
        with open(f, "w", opener=lambda n, fl: os.open(n, fl, 0o600)) as fh:
            fh.write(k)
        files.append(f)

    def ping(addr, n=3):
        return subprocess.run(["ping", "-n", "-q", "-c", str(n), "-i", "0.3", "-W", "1", addr],
                              capture_output=True).returncode == 0

    def ranges(**who):
        """What the agent does: move the ranges between the peers."""
        for pub, ips in who.items():
            sh("wg", "set", "kiwi-a", "peer", {"master": ka_pub, "node": kn_pub}[pub], "allowed-ips", ips)

    def file(**kw):
        net_file(d=dict(POLICY2, **dict({"gateways": [], "locked": True, "modes": ["full"], "nodes": nodes}, **kw)))
        ks.load_policy()
        ks.follow_policy()
        ks.sync()
        return ks.status

    def activation(n):
        FAKE["show"][("GENERAL.CON-PATH", "lan0")] = \
            f"GENERAL.CON-PATH:/org/freedesktop/NetworkManager/ActiveConnection/{n}"

    P, v4 = ksd.NetworkPolicy, socket.AF_INET
    K1, K2 = "A" * 43 + "=", "B" * 43 + "="
    good = {"nodes": [{"name": "m1", "key": K1, "endpoint": "10.9.0.3:51821"},
                      {"name": "m2", "key": K2, "endpoint": "[fd00:9::3]:51821"}],
            "lan_allow": [{"name": "Printer", "address": "192.168.7.50"},
                          {"name": "NAS", "address": "192.168.8.0/24", "anywhere": True}]}
    pol = P.from_dict(dict(POLICY2, **good))
    check("the file's nodes and allowed devices: read, and kept in the last good copy",
          [n["name"] for n in pol.nodes] == ["m1", "m2"] and [(a["address"], a["anywhere"]) for a in pol.lan_allow]
          == [("192.168.7.50/32", False), ("192.168.8.0/24", True)]
          and P.from_dict(pol.to_dict()).to_dict() == pol.to_dict())
    old = P.from_dict(POLICY2)
    check("...a file without them is as before", old.nodes is None and old.lan_allow is None
          and not {"nodes", "lan_allow"} & set(old.to_dict()))
    n1, a1 = good["nodes"][0], good["lan_allow"][0]
    for what, bad in (
            ("a public address", {"nodes": [dict(n1, endpoint="203.0.113.5:51821")]}),
            ("an address without a port", {"nodes": [dict(n1, endpoint="10.9.0.3")]}),
            ("a name for an address", {"nodes": [dict(n1, endpoint="node.home:51821")]}),
            ("a port that is none", {"nodes": [dict(n1, endpoint="10.9.0.3:0")]}),
            ("a key that is none", {"nodes": [dict(n1, key="x")]}),
            ("a key with a rule in it", {"nodes": [dict(n1, key="A" * 40 + '"; ')]}),
            ("a key twice", {"nodes": [n1, dict(n1, name="m3")]}),
            ("no list of nodes", {"nodes": {}}),
            ("a public printer", {"lan_allow": [dict(a1, address="203.0.113.5")]}),
            ("the whole Internet", {"lan_allow": [dict(a1, address="0.0.0.0/0")]}),
            ("a part of the network itself", {"lan_allow": [dict(a1, address="10.99.3.0/24")]}),
            ("a range around the network", {"lan_allow": [dict(a1, address="10.0.0.0/8")]}),
            ("anywhere that is not true or false", {"lan_allow": [dict(a1, anywhere="yes")]}),
            ("257 nodes", {"nodes": [dict(n1, key=f"{i:043d}=") for i in range(257)]})):
        why = raised(P.from_dict, dict(POLICY2, **bad))
        check(f"refused: {what}", why.startswith(tuple(bad)), why)

    peer, files = Peer(), []
    REAL.add("wg")
    try:
        lan(peer)
        v2_world()
        (pc, pc_pub), (ka, ka_pub), (kn, kn_pub) = keys(), keys(), keys()
        for k in (pc, ka, kn):
            keyfile(k)
        nodes = [{"name": "m1", "key": kn_pub, "endpoint": "10.9.0.3:51821"}]
        for a in ("10.9.0.3/24", "10.9.0.77/24"):
            peer.run("ip", "addr", "add", a, "dev", "peer0")
        for name, f, port, addr in (("node", files[2], "51821", "10.99.0.5/32"),
                                    ("hub", files[1], "51820", "10.99.0.1/32")):
            peer.run("ip", "link", "add", name, "type", "wireguard")
            peer.run("wg", "set", name, "private-key", f, "listen-port", port,
                     "peer", pc_pub, "allowed-ips", "10.99.0.7/32")
            peer.run("ip", "addr", "add", addr, "dev", name)
            peer.run("ip", "link", "set", name, "up")
        peer.run("ip", "route", "add", "10.99.0.7/32", "dev", "node")
        sh("wg", "set", "kiwi-a", "private-key", files[0], "listen-port", "51900", "fwmark", "0xcc4d",
           "peer", ka_pub, "endpoint", "10.9.0.2:51820", "allowed-ips", "0.0.0.0/0")
        saved = f"{ka_pub} allowed-ips=0.0.0.0/0 endpoint=10.9.0.2:51820"
        FAKE["show"][("wireguard.peers", "kiwi-a")] = f"wireguard.peers:{saved}"
        FAKE["show"][("wireguard.peers,wireguard.fwmark", "kiwi-a")] = \
            f"wireguard.peers:{saved}\nwireguard.fwmark:0xcc4d"
        FAKE["show"][("wireguard.peers,wireguard.fwmark", "kiwi-b")] = \
            f"wireguard.peers:{'C' * 43}= allowed-ips=0.0.0.0/0 endpoint=10.9.0.2:51821\nwireguard.fwmark:52302"
        # (as NetworkManager does it: what carries the mark goes past the tunnel)
        sh("ip", "route", "add", "default", "dev", "kiwi-a", "table", "52301")
        sh("ip", "rule", "add", "not", "fwmark", "0xcc4d", "table", "52301", "priority", "31665")
        sh("ip", "rule", "add", "table", "main", "suppress_prefixlength", "0", "priority", "31664")
        activation(1)
        FAKE["nm_invocation"] = NM_RUN
        cfg, ks = fresh()
        st = file()
        out = chain("output")
        check("away, on a LAN nobody checked: out through the master's connection", st["state"] == "protected"
              and st["exit_iface"] == "kiwi-a" and st["network_exit"] == "a" and "at home" not in st["detail"], str(st))
        ways = [ln.strip() for ln in out.splitlines() if "wireguard to a node" in ln]
        check("...WireGuard may go to the nodes, by the mark of each master's connection",
              ways == [f'meta mark {m} ip daddr 10.9.0.3 udp dport 51821 accept comment "wireguard to a node"'
                       for m in ("0x0000cc4d", "0x0000cc4e")] and st["network_nodes"] == "allowed", f"{ways} {out}")
        got = probe(peer, [("node", v4, "10.9.0.3")], port=51999) | \
            probe(peer, [("printer", v4, "10.9.0.77")], port=9100)
        check("...nothing else gets to that LAN", got == set(), str(got))
        sk = socket.socket(v4, socket.SOCK_DGRAM)
        why = 0
        try:
            sk.sendto(b"x", ("10.9.0.3", 51821))
        except OSError as e:
            why = e.errno
        sk.close()
        check("...no other program gets to the node's own address and port", why == errno.EPERM, str(why))

        # home: the agent tries the node, then moves the ranges to it
        sh("wg", "set", "kiwi-a", "peer", kn_pub, "endpoint", "10.9.0.3:51821", "persistent-keepalive", "1",
           "allowed-ips", "")
        for _ in range(20):
            if Net.wg_handshake("kiwi-a", kn_pub):
                break
            time.sleep(0.25)
        check("the node's handshake gets out and back on a LAN nobody checked",
              Net.wg_handshake("kiwi-a", kn_pub) > 0, sh("wg", "show", "kiwi-a"))
        ranges(master="", node="0.0.0.0/0")
        svc = ksd.Service.__new__(ksd.Service)
        svc.cfg, svc.ks, svc.conn = cfg, ks, None
        check("the ranges are the node's now: noticed on the next tick", svc._tunnel_changed())
        ks.sync()
        st = ks.status
        check("at home: protected, the status names the node", st["state"] == "protected"
              and st["network_exit"] == "m1" and st["detail"] == "protected via kiwi-a, at home through m1", str(st))
        check("...and an unchanged world re-syncs nothing", not svc._tunnel_changed())
        check("...its session is the one that counts", json.loads(st["network_master_states"])[0]["state"] == "session")
        check("...the Internet and the network go through the node, encrypted", ping("10.99.0.5") and ping("203.0.113.9"),
              sh("wg", "show", "kiwi-a") + sh("ip", "rule"))
        check("...the master's server stays allowed though the master carries nothing",
              "ip daddr 10.9.0.2 udp dport 51820 accept" in chain("output"), chain("output"))
        got = probe(peer, [("printer", v4, "10.9.0.77"), ("router", v4, "10.9.0.2")], port=9100)
        check("...other devices on the LAN are closed, at home too", got == set(), str(got))
        sh("wg", "set", "kiwi-a", "peer", ka_pub, "remove")
        ks.sync()
        check("...the master's server also when the agent took the peer out",
              "ip daddr 10.9.0.2 udp dport 51820 accept" in chain("output"), chain("output"))
        sh("wg", "set", "kiwi-a", "peer", ka_pub, "endpoint", "10.9.0.2:51820", "allowed-ips", "")

        # devices the network allows
        allow = [{"name": "Printer", "address": "10.9.0.77"}, {"name": "NAS", "address": "10.9.0.78", "anywhere": True}]
        peer.run("ip", "addr", "add", "10.9.0.78/24", "dev", "peer0")
        both = [("printer", v4, "10.9.0.77"), ("nas", v4, "10.9.0.78"), ("router", v4, "10.9.0.2")]
        file(lan_allow=allow)
        got = probe(peer, both, port=9100)
        check("an allowed printer is open at home, and one that is allowed anywhere; nothing else",
              got == {"printer", "nas"}, f"{got} {ks._v2_home} {cfg['runtime']['lan_since']}")
        ks.link_event("Deleted 2: lan0    inet 10.9.0.1/24 x")
        got = probe(peer, both, port=9100)
        check("...the card's connection ends: the printer closes at once, before anything looks again",
              got == {"nas"} and ks.present(), f"{got} {chain('output')}")
        ks.sync()
        check("...and opens on the next look, on the same LAN", probe(peer, both, port=9100) == {"printer", "nas"},
              str(ks._v2_home))
        nodes = ks.policy.nodes
        ks.policy.nodes = [dict(nodes[0], endpoint="10.50.0.3:51821")]
        ks._home_card = ""
        ks.node_now()
        ks.policy.nodes = nodes
        check("a node on a routed part of the home LAN: its way is asked with the connection's mark, as its packets go",
              Net.route_dev("10.50.0.3") == "kiwi-a" and ks._home_card == "lan0", sh("ip", "rule"))
        ks.sync()
        # the PC is carried to another LAN with the same addresses; the agent has not noticed yet
        activation(2)
        for a in ("10.9.0.1/24",):
            sh("ip", "addr", "del", a, "dev", "lan0")
            time.sleep(1.1)
            sh("ip", "addr", "add", a, "dev", "lan0")
        sh("ip", "route", "replace", "default", "via", "10.9.0.2", "dev", "lan0")
        sh("wg", "set", "kiwi-a", "peer", kn_pub, "persistent-keepalive", "0")
        ks.sync()
        got = probe(peer, both, port=9100)
        check("on another LAN with the same addresses the printer is closed at once, whatever the agent still thinks",
              got == {"nas"} and ks._v2_home == ("m1", False), f"{got} {ks._v2_home} {cfg['runtime']['lan_since']}")
        peer.run("ip", "link", "set", "node", "down")
        peer.run("ip", "link", "set", "node", "up")
        sh("wg", "set", "kiwi-a", "peer", kn_pub, "remove")
        sh("wg", "set", "kiwi-a", "peer", kn_pub, "endpoint", "10.9.0.3:51821", "allowed-ips", "0.0.0.0/0",
           "persistent-keepalive", "1")
        for _ in range(20):
            if Net.wg_handshake("kiwi-a", kn_pub):
                break
            time.sleep(0.25)
        check("...the node answers there: noticed, and open again", svc._tunnel_changed())
        ks.sync()
        check("...", probe(peer, both, port=9100) == {"printer", "nas"}, str(ks._v2_home))
        ks2 = ksd.KillSwitch(ksd.Config(), None)
        ks2.load_policy()
        ks2._v2_tun = "kiwi-a"
        check("...a restart of the daemon is no journey", ks2.node_now() == ("m1", True), str(ks2.node_now()))
        check("...the person's own LAN settings stay refused on a managed computer",
              "set by your network" in raised(svc._dispatch, "SetPending", ksd.GLib.Variant("(ss)", ("allow_lan", "1"))))

        # leaving: the masters again
        ranges(node="", master="0.0.0.0/0")
        ks.sync()
        check("away again: the status names the master, the printer is closed", ks.status["network_exit"] == "a"
              and "at home" not in ks.status["detail"] and probe(peer, both, port=9100) == {"nas"}, str(ks.status))

        cfg["hardening"] = "paranoid"
        ks.sync()
        rs = sh("nft", "list", "table", "netdev", ksd.NETDEV_TABLE)
        check("Paranoid: the same way out at the card", "meta mark 0x0000cc4d ip daddr 10.9.0.3 udp dport 51821 accept" in rs, rs)
        sh("nft", "delete", "table", "netdev", ksd.NETDEV_TABLE)
        st = svc._status()
        check("Paranoid: the card's table alone is gone: not said to be protected",
              st["enforcing"] is False and st["state"] == "unprotected" and ks.present() is False, str(st))
        svc._fp, svc._last_sync, svc._emit_changed = Net.fingerprint(), time.monotonic(), lambda: None
        svc._reconcile()
        check("...the next regular check loads it again", ksd.nft_present(netdev=True) and ks.present())
        cfg["hardening"] = "strict"

        FAKE["show"][("wireguard.peers,wireguard.fwmark", "kiwi-a")] = f"wireguard.peers:{saved}\nwireguard.fwmark:0x0"
        ks.sync()
        out = chain("output")
        check("a connection without a mark: no way to the nodes, and the status says why",
              "0x0000cc4d" not in out and "0x0000cc4e" in out
              and ks.status["network_nodes"] == "kiwi-a has no WireGuard mark: no way to the nodes", ks.status["network_nodes"])
        FAKE["show"][("wireguard.peers,wireguard.fwmark", "kiwi-a")] = f"wireguard.peers:{saved}\nwireguard.fwmark:0xcc4d"

        # split tunnel: the network through WireGuard, the Internet the LAN's
        # way, and every name still to the network's resolvers
        FAKE["show"][("ipv4.dns-search,ipv6.dns-search,IP4.DOMAIN,IP6.DOMAIN", "kiwi-a")] = "ipv4.dns-search:~home,~internal"
        sh("ip", "rule", "del", "table", "52301")
        ranges(master="", node="10.99.0.0/16")
        FAKE["calls"].clear()
        st = file(modes=["network"], default="network")
        check("split tunnel at home: the network through the node, said so", st["state"] == "dns-only"
              and "at home through m1" in st["detail"] and ping("10.99.0.5"), str(st))
        check("...every name to the network's resolvers, inside WireGuard", st["dns_path"] == "network"
              and resolvectl("domain", "kiwi-a", "~.", "~home", "~internal") and resolvectl("default-route", "lan0", "no"),
              str(FAKE["calls"]))
        got = probe(peer, [("dns", v4, "10.9.0.2"), ("dns-out", v4, "203.0.113.9")], port=53) | \
            probe(peer, [("internet", v4, "203.0.113.9"), ("lan", v4, "10.9.0.77")], port=5997)
        check("...the Internet and the LAN are open, no lookup goes to either", got == {"internet", "lan"}, str(got))
    finally:
        REAL.discard("wg")
        for f in files:
            os.unlink(f)
        peer.close()


def t_refused():
    """The network's file is refused and there never was a good one: a new
    computer. Closed but for WireGuard, unless the file says off."""
    v4 = socket.AF_INET
    good = dict(POLICY2, gateways=[], locked=True, modes=["full"], default="full")
    P = ksd.NetworkPolicy
    none = {k: v for k, v in POLICY2.items() if k != "gateways"}
    check("a version 2 file without gateways: as with an empty list", P.from_dict(none).gateways == []
          and P.from_dict(none).to_dict() == P.from_dict(dict(none, gateways=[])).to_dict())
    check("...a version 1 file still has to have them", "missing gateways" in
          raised(P.from_dict, {k: v for k, v in POLICY.items() if k != "gateways"}))
    peer, keys = Peer(), []
    REAL.add("wg")
    bad = {"full": dict(good, masters="x"), "network": dict(good, default="network", modes=["network"], masters="x")}
    try:
        lan(peer)
        v2_world()
        FAKE["all"].append("plain:wireguard")
        for n in ("pc", "hub"):
            k = subprocess.run(["wg", "genkey"], capture_output=True, text=True, check=True).stdout.strip()
            f = os.path.join(SCR, f"ref-{n}.key")
            with open(f, "w", opener=lambda x, fl: os.open(x, fl, 0o600)) as fh:
                fh.write(k)
            keys.append((f, subprocess.run(["wg", "pubkey"], input=k, capture_output=True, text=True).stdout.strip()))
        (pc, pc_pub), (hub, hub_pub) = keys
        peer.run("ip", "link", "add", "hub", "type", "wireguard")
        peer.run("wg", "set", "hub", "private-key", hub, "listen-port", "51820", "peer", pc_pub, "allowed-ips", "10.99.0.7/32")
        for c in (("addr", "add", "10.99.0.1/32", "dev", "hub"), ("link", "set", "hub", "up"),
                  ("route", "add", "10.99.0.7/32", "dev", "hub"), ("addr", "add", "10.9.0.77/24", "dev", "peer0")):
            peer.run("ip", *c)
        sh("wg", "set", "kiwi-a", "private-key", pc, "fwmark", "0xcc4d", "peer", hub_pub,
           "endpoint", "10.9.0.2:51820", "allowed-ips", "0.0.0.0/0")
        for c, mark in (("kiwi-a", "0xcc4d"), ("kiwi-b", "0xcc4e"), ("plain", "0x0")):
            FAKE["show"][("wireguard.peers,wireguard.fwmark", c)] = f"wireguard.peers:\nwireguard.fwmark:{mark}"
        sh("ip", "route", "add", "default", "dev", "kiwi-a", "table", "52301")
        sh("ip", "rule", "add", "not", "fwmark", "0xcc4d", "table", "52301", "priority", "31665")
        sh("ip", "rule", "add", "table", "main", "suppress_prefixlength", "0", "priority", "31664")

        def tunnel(up):
            sh("ip", "link", "set", "kiwi-a", "up" if up else "down")
            if up:
                sh("ip", "route", "replace", "default", "dev", "kiwi-a", "table", "52301")

        def fresh_with(d=None, raw=None, **kw):
            ksd.nft_drop_tables()       # another computer's life
            cfg, ks = fresh(**kw)
            net_file(d=d, raw=raw)
            return cfg, ks

        def look(ks):
            ks.load_policy()
            ks.follow_policy()
            return ks.status

        def out():
            """What another program gets out to the LAN and the Internet, IPv4, IPv6 and lookups."""
            lan_ = [("lan", v4, "10.9.0.77"), ("internet", v4, "203.0.113.9"), ("six", socket.AF_INET6, "fd00:9::2")]
            return probe(peer, lan_, secs=2.2, port=5996) | probe(peer, [("dns", v4, "10.9.0.2")], secs=2.2, port=53)

        def ping(addr):
            return subprocess.run(["ping", "-n", "-q", "-c", "4", "-i", "0.4", "-W", "1", addr], capture_output=True).returncode == 0

        cases = [(f"a refused file that says {m}", d, None) for m, d in bad.items()] + [
            ("a file that is no JSON", None, b"{ torn"), ("an empty file", None, b""), ("JSON that is no object", None, b"[1]"),
            ("a file that does not say its mode", {"version": 2}, None), ("a version of tomorrow", dict(good, version=3), None)]
        for i, (what, d, raw) in enumerate(cases):
            tunnel(False)
            cfg, ks = fresh_with(d, raw)
            st = look(ks)
            check(f"{what}, none before: closed", st["armed"] is True and st["state"] == "blocking" and st["enforcing"] is True
                  and st["network_refused"] == "closed" and st["network_error"] and cfg["armed"] is False, str(st))
            if i > 2:
                continue
            got = out()
            check("...nothing gets out: LAN, Internet, IPv6, lookups", got == set(), str(got))
            tunnel(True)
            ks.sync()
            check("...the VPN comes up in this state, and carries", ping("10.99.0.1") and ping("203.0.113.9"),
                  chain("output") + sh("wg", "show", "kiwi-a"))
            st = ks.status
            check("...said: protected through it, and why it is so", st["state"] == "protected" and st["exit_iface"] == "kiwi-a"
                  and "only WireGuard gets out" in st["detail"] and "refused" in st["detail"], str(st))
            got = out()
            sh("wg", "set", "kiwi-a", "peer", hub_pub, "allowed-ips", "10.99.0.0/16")
            check("...nothing beside it", got == {"internet"} and out() == set(), str(got))      # (that one inside it)
            sh("wg", "set", "kiwi-a", "peer", hub_pub, "allowed-ips", "0.0.0.0/0")
        rules = chain("output")
        check("...by the marks NetworkManager's connections have, no address, and none for one without a mark",
              rules.count("meta mark") == 2 and "0x0000cc4d meta l4proto udp accept" in rules and "0x0000cc4e" in rules
              and "daddr 10.9.0.2" not in rules, rules)

        # what may change while it holds
        V = ksd.GLib.Variant
        tunnel(False)
        cfg, ks = fresh_with(bad["full"], hardening="paranoid")
        st = look(ks)
        svc = ksd.Service.__new__(ksd.Service)
        svc.cfg, svc.ks, svc.conn, svc._fp, svc._last_sync = cfg, ks, None, "", time.monotonic()
        svc._emit_changed = lambda: None
        why = raised(svc._dispatch, "SetPending", V("(ss)", ("allow_lan", "1")))
        check("held for a file that says locked: what the network decides cannot be staged, and the way back is named",
              "refused" in why and "kiwi-killswitch panic" in why and not cfg["pending"], why)
        cfg["pending"]["vpn"] = "plain"         # staged before the file came
        svc._dispatch("Apply", None)
        check("...nor applied when it was staged before", not cfg["vpn"] and not cfg["pending"]
              and ks.status["network_refused"] == "closed", f'{cfg["vpn"]} {cfg["pending"]}')
        whys = [raised(svc._dispatch, m, V(t, (a,))) for m, t, a in (
            ("WriteSplit", "(a{ss})", {"vpn": "plain", "split": "1"}),
            ("WriteNode", "(a{ss})", {"name": "n", "ip": "10.9.0.2", "mac": "02:00:00:00:00:09", "dns": ""}),
            ("DeleteNode", "(s)", "n"))]
        check("...nor an own VPN's choice, nor a trusted node", all("refused" in w for w in whys)
              and not cfg["split"] and not cfg["nodes"], str(whys))
        why = raised(svc._dispatch, "SetAutoConnect", V("(b)", (True,)))
        check("...nor Auto-connect", "refused" in why and not ksd.truthy(cfg["auto_connect"]), why)
        ks._deadman_expired()
        check("...and a deadman that runs out does not open it", ks.present() and ks.held
              and ks.status["network_refused"] == "closed", str(ks.status))
        check("...and it says the hardening it has: Strict, with Paranoid set", st["hardening"] == "strict"
              and cfg["hardening"] == "paranoid" and not ksd.nft_present(netdev=True), str(st))
        check("...and that it is held, so the front-ends show it as locked", st["network_held"] is True
              and ks.status["network_held"] is True, str(st))
        tunnel(True)
        cfg["mgmt_subnets"] = "172.31.0.0/16"
        ks.sync()
        check("...the admin's answers go to the LAN, not into the VPN that is up beside it",
              Net.route_dev("172.31.5.5") == "lan0" and Net.route_dev("203.0.113.77") == "kiwi-a",
              sh("ip", "route") + sh("ip", "rule"))
        ks._del_mgmt_routes()
        tunnel(False)
        cfg, ks = fresh_with(dict(bad["full"], locked=False))
        look(ks)
        svc.cfg, svc.ks = cfg, ks
        why = raised(svc._dispatch, "SetPending", V("(ss)", ("allow_lan", "1")))
        svc._dispatch("Apply", None)
        st = ks.status
        check("a refused file that says it is not locked refuses no setting",
              not why and ksd.truthy(cfg["allow_lan"]), why)
        check("...and applying one while held leaves the hold in force, and said",
              st["state"] == "blocking" and st["network_refused"] == "closed" and ks.present(), str(st))
        check("...without network_held: nothing is shown as locked", st["network_held"] is False, str(st))
        why = raised(svc._dispatch, "WriteSplit", V("(a{ss})", ({"vpn": "plain", "split": "1"},)))
        check("...so does an own VPN's choice", not why and ks.status["state"] == "blocking" and ks.present(),
              f"{why} {ks.status}")

        # its good file arrives through the VPN
        svc = ksd.Service.__new__(ksd.Service)
        svc.cfg, svc.ks, svc.conn, svc._fp, svc._last_sync = cfg, ks, None, "", time.monotonic()
        FAKE["show"][("wireguard.peers", "kiwi-a")] = f"wireguard.peers:{hub_pub} allowed-ips=0.0.0.0/0 endpoint=10.9.0.2:51820"
        tunnel(True)
        cfg, ks = fresh_with(bad["full"])
        svc.cfg, svc.ks = cfg, ks
        look(ks)
        nft_was = sh("nft", "list", "tables")
        net_file(d=good)
        svc._check_policy()
        st = ks.status
        check("a good file: taken without a restart, protected through its master", st["network"] == "home2" and cfg["armed"] is True
              and st["state"] == "protected" and st["network_refused"] == "" and st["network_error"] == "" and ks.held is None
              and "kiwi_ks" in nft_was, str(st))
        net_file(raw=b"{ torn")
        svc._check_policy()
        st = ks.status
        check("...refused after that: the last good one stays, and it is said that it is closed", st["network"] == "home2"
              and st["state"] == "protected" and st["network_refused"] == "closed" and ks.held is None, str(st))
        net_file(d=dict(good, default="network", modes=["network"]))
        svc._check_policy()
        net_file(raw=b"{ torn")
        svc._check_policy()
        check("...the last good one in network mode: the Internet is open, said so", ks.status["network_mode"] == "network"
              and ks.status["network_refused"] == "open", str(ks.status))

        # off
        tunnel(False)
        cfg, ks = fresh_with(dict(good, default="off", modes=["off"], masters="x"))
        st = look(ks)
        check("a refused file that says off: off, and said that it is open", st["armed"] is False and st["state"] == "off"
              and st["network_refused"] == "open" and "kiwi_ks" not in tables() and out() >= {"lan", "internet", "dns"}, str(st))
        check("...the boot unit leaves it so", ksd.restore_only() == 0 and "kiwi_ks" not in tables())

        # a file that cannot be read
        ksd.nft_drop_tables()
        cfg, ks = fresh()
        real_file = os.path.join(SCR, "elsewhere.json")
        with open(real_file, "w") as fh:
            json.dump(good, fh)
        os.symlink(real_file, ksd.NETWORK_JSON)
        st = look(ks)
        check("a link in place of the file: closed", st["network_refused"] == "closed" and st["armed"] is True
              and out() == set(), str(st))
        os.unlink(ksd.NETWORK_JSON)
        st = look(ks)
        check("the file is gone: as a computer without a network, off", st["armed"] is False and st["network_refused"] == ""
              and "kiwi_ks" not in tables(), str(st))

        # at boot, and what the daemon notices
        cfg, ks = fresh_with(bad["network"])
        check("the block at boot counts for it too", ksd.restore_only() == 0 and "kiwi_ks" in tables()
              and "policy drop" in chain("output") and out() == set())
        look(ks)
        svc.cfg, svc.ks = cfg, ks
        ksd.nft_drop_tables()
        check("its rules deleted: loaded again", ks.reassert() and out() == set())
        ksd.nft_drop_tables()
        svc._reconcile()
        check("...by the regular check as well", "kiwi_ks" in tables() and svc._fp != "")
        svc._reconcile()
        n = len([c for c in FAKE["calls"] if c[0] == "nmcli"])
        svc._reconcile()
        check("...an unchanged world re-syncs nothing", len([c for c in FAKE["calls"] if c[0] == "nmcli"]) == n)

        # who may turn it off
        V = ksd.GLib.Variant
        for method, arg in (("Disarm", None), ("Arm", V("(s)", ("own-wg",)))):
            check(f"a file that says locked, or does not say: {method} is refused, with the way out", "refused" in
                  raised(svc._dispatch, method, arg) and "panic" in raised(svc._dispatch, method, arg) and ks.held and out() == set())
        ksd.panic()
        cfg = ksd.Config()
        check("root's panic opens it, and it stays open: daemon and boot", "kiwi_ks" not in tables()
              and not ksd.blocks_at_start(cfg) and ksd.restore_only() == 0 and "kiwi_ks" not in tables())
        ks = ksd.KillSwitch(cfg, None)
        ks._notify = lambda: None
        st = look(ks)
        check("...the daemon after it: off, said that it is open", st["armed"] is False and st["network_refused"] == "open"
              and ks.held is None and ksd.Config()["network_aside"] != "" and st["network_held"] is False, str(st))
        net_file(raw=b"{ torn otherwise")
        st = look(ks)
        check("...until the network sends another file, refused or not: closed again", st["network_refused"] == "closed", str(st))
        os.unlink(ksd.NETWORK_JSON)
        os.symlink(real_file, ksd.NETWORK_JSON)
        look(ks)
        ksd.panic()
        check("...panic with a file that cannot be read", not ksd.blocks_at_start(ksd.Config()) and "kiwi_ks" not in tables())
        os.unlink(ksd.NETWORK_JSON)

        cfg, ks = fresh_with(dict(bad["full"], locked=False))
        look(ks)
        svc.cfg, svc.ks = cfg, ks
        svc._dispatch("Disarm", None)
        ks2 = ksd.KillSwitch(ksd.Config(), None)
        ks2._notify = lambda: None
        check("a person's own computer (locked false): they may turn it off, also over a restart", "kiwi_ks" not in tables()
              and ks.status["armed"] is False and look(ks2)["armed"] is False and not ksd.blocks_at_start(ksd.Config()),
              f"{ks.status} {ks2.status}")

        # beside an own VPN that is protected
        FAKE["show"][("wireguard.peers", "own-wg")] = "wireguard.peers:K= allowed-ips=0.0.0.0/0 endpoint=198.51.100.7:51820"
        cfg, ks = fresh_with(bad["full"])
        cfg["vpn"], cfg["armed"] = "own-wg", True
        st = look(ks)
        check("their own VPN is protected already: its rules stay", "198.51.100.7" in chain("output") and st["vpn"] == "own-wg"
              and st["network_refused"] == "closed", str(st))
        cfg, ks = fresh_with(bad["full"])
        cfg["armed"] = True
        look(ks)
        check("armed with no VPN chosen (a network that let go): not locked out, WireGuard gets out",
              "meta mark 0x0000cc4d" in chain("output"), chain("output"))
    finally:
        REAL.discard("wg")
        for f, _pub in keys:
            os.unlink(f)
        peer.close()

    # the command, against the real service
    ksd.nft_drop_tables()
    fresh()
    net_file(raw=b"{ torn")
    child = subprocess.Popen([sys.executable, "-B", __file__, "_serve", "fast"], env=dict(os.environ, LAB_VPNS="kiwi-a:wireguard"))

    def cli(*args):
        r = subprocess.run(["bash", os.path.join(HERE, "..", "bin", "kiwi-killswitch"), *args], capture_output=True, text=True,
                           env=dict(os.environ, KIWI_KILLSWITCH_BUS="--session"))
        return r.returncode, r.stdout.strip() + r.stderr.strip()
    try:
        for _ in range(50):
            rc, text = cli("status")
            if rc != 1:
                break
            time.sleep(0.2)
        check("status: exit code 3 while the file is refused, and network_refused says closed", rc == 3
              and "\nnetwork_refused = closed" in text and "\nnetwork_error = it is not valid JSON" in text, f"{rc} {text}")
        rc, text = cli("disarm")
        check("...disarm is refused, exit code 1", rc == 1 and "only WireGuard gets out" in text, f"{rc} {text}")
        net_file(d=dict(good, default="off", modes=["off"]))
        for _ in range(40):
            rc, text = cli("status")
            if rc != 3:
                break
            time.sleep(0.25)
        check("...a good file: exit code 0, nothing refused", rc == 0 and "network_error = \n" in text + "\n"
              and "network_refused = \n" in text + "\n", f"{rc} {text}")
        net_file(d=dict(good, default="off", modes=["off"],
                        gateways=[dict(POLICY2["gateways"][0], ip="fd00:9::2")]))
        for _ in range(40):
            rc, text = cli("status")
            if "left out" in text:
                break
            time.sleep(0.25)
        check("...one with an IPv6 gateway: exit code 0, the part left out is said, nothing refused",
              rc == 0 and "is IPv6, so it is left out" in text and "network_refused = \n" in text + "\n",
              f"{rc} {text}")
    finally:
        child.kill()
        child.wait()
        net_gone()


DOH = """
import base64, http.server, json, socket, ssl, struct, sys
d = sys.argv[1]
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        q = self.path.partition("dns=")[2]; w = base64.urlsafe_b64decode(q + "=" * (-len(q) % 4))
        at, name = 12, []
        while w[at]: name.append(w[at + 1:at + 1 + w[at]].decode()); at += 1 + w[at]
        kind = struct.unpack(">H", w[at + 1:at + 3])[0]
        ips = json.load(open(d + "/zone.json")).get(".".join(name), [])
        ips = [i for i in ips if (":" in i) == (kind == 28)]
        open(d + "/asked", "a").write(".".join(name) + " " + self.client_address[0] + "\\n")
        body = struct.pack(">HHHHHH", 0, 0x8180, 1, len(ips), 0, 0) + w[12:at + 5]
        for i in ips:
            r = socket.inet_pton(socket.AF_INET6 if ":" in i else socket.AF_INET, i)
            body += b"\\xc0\\x0c" + struct.pack(">HHIH", kind, 1, 60, len(r)) + r
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
s = http.server.ThreadingHTTPServer(("1.1.1.1", 443), H)
c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); c.load_cert_chain(d + "/" + sys.argv[2] + ".pem", d + "/" + sys.argv[2] + ".key")
s.socket = c.wrap_socket(s.socket, server_side=True); print("up", flush=True); s.serve_forever()
"""

ANSWERS = r"""
import socket, threading, time
def udp(port, again=False):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("203.0.113.9", port))   # (answers from there, not 10.9.0.2)
    while True:
        d, a = s.recvfrom(999); s.sendto(b"re:" + d, a)
        if again: threading.Timer(2.0, lambda a=a: s.sendto(b"again", a)).start()
def tcp(port):
    l = socket.socket(); l.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    l.bind(("0.0.0.0", port)); l.listen(8)
    while True:
        c, _ = l.accept(); c.sendall(b"hello"); c.close()
for p in (51820, 51821, 53): threading.Thread(target=udp, args=(p,), daemon=True).start()
threading.Thread(target=udp, args=(9999, True), daemon=True).start()
threading.Thread(target=tcp, args=(8080,), daemon=True).start()
print("ready", flush=True); time.sleep(600)
"""


def t_replies():
    """strict_input: the answers of what goes out around the tunnel come in, from there only; a flow opened before
    arming stays out. With strict_input off, every answer comes in as before."""
    peer = Peer()
    link(peer)
    fake_physical("lan0")
    sh("ip", "route", "add", "203.0.113.9/32", "via", "10.9.0.2", "dev", "lan0")
    sh("ip", "link", "add", "wg9", "type", "dummy")
    sh("ip", "link", "set", "wg9", "up")
    srv = subprocess.Popen(["nsenter", "-t", peer.pid, "-n", "python3", "-c", ANSWERS],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        srv.stdout.readline()
        _replies_drill(mark := 0x51820)
    finally:
        srv.kill()
        peer.close()
        sh("ip", "link", "del", "wg9")


def _replies_drill(mark):

    def udp(addr, port, mark=0):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if mark:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_MARK, mark)
        s.settimeout(2)
        try:
            s.sendto(b"x", (addr, port))
            return s.recv(99).startswith(b"re:")
        except OSError:
            return False
        finally:
            s.close()

    def tcp(addr, port):
        try:
            with socket.create_connection((addr, port), 2) as c:
                c.settimeout(2)
                return c.recv(9) == b"hello"
        except OSError:
            return False

    for strict, up in ((False, True), (True, True), (True, False)):
        # (the tunnel down is when its server answers the handshake, and when
        # strict_input used to turn itself off)
        name = ("strict_input on" if strict else "strict_input off") + ("" if up else ", no tunnel up")
        ksd.nft_drop_tables()
        ev = mkev(exit="wg9" if up else "", eps=[("203.0.113.9", "udp", "51820")], resolver="203.0.113.9",
                  dns_link="lan0")
        ev.node_ways = [(mark, [("203.0.113.9", "51821")])]
        # a flow opened while an earlier setting let it out (to the server's address, on another port); the
        # ruleset below replaces that one in one transaction, as a changed setting does
        cfg, ks = fresh(bypass_subnets="203.0.113.9/32")
        early = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        early.settimeout(2)
        first = ksd.nft_apply(ks.fw.full(ev, cfg.settings(), []))
        early.sendto(b"x", ("203.0.113.9", 9999))
        try:
            first = first and early.recv(99).startswith(b"re:")
        except OSError:
            first = False
        cfg, ks = fresh(strict_input=strict, bypass_subnets="10.9.0.0/24")
        text = ks.fw.full(ev, cfg.settings(), [])
        loaded = ksd.nft_apply(text)
        check(f"{name}: the ruleset loads", loaded and first, (LOG or [""])[-1][:200])
        check(f"{name}: the VPN server's answer comes in on the card",
              udp("203.0.113.9", 51820), sh("nft", "list", "chain", "inet", ksd.TABLE, "input")[-600:])
        check(f"{name}: a node's WireGuard answer comes in", udp("203.0.113.9", 51821, mark))
        if up:
            check(f"{name}: the resolver outside the tunnel answers", udp("203.0.113.9", 53))
            check(f"{name}: a host on a bypass subnet answers", tcp("10.9.0.2", 8080))
        check(f"{name}: without the node's mark nothing goes there", not udp("203.0.113.9", 51821))
        try:
            late = early.recv(99) == b"again"
        except OSError:
            late = False
        early.close()
        check(f"{name}: the answer to a flow opened before arming " + ("stays out" if strict else "comes in"),
              late != strict)


def t_moved():
    """A master whose address changed is found again by its name, while
    everything is closed. Real WireGuard, and a real DNS over HTTPS server."""
    P, v4 = ksd.NetworkPolicy, socket.AF_INET
    one = [dict(POLICY2["masters"][0], server="Home.Example.org."), POLICY2["masters"][1]]
    base = dict(POLICY2, gateways=[], locked=True, modes=["full"], masters=one)
    check("server: read, and kept in the last good copy", P.from_dict(base).masters[0]["server"] == "home.example.org"
          and "server" not in P.from_dict(base).masters[1] and P.from_dict(P.from_dict(base).to_dict()).to_dict()
          == P.from_dict(base).to_dict())
    for bad in ("203.0.113.5", "a b", "", 'x"; accept', 5, ["x"], "home.example.org:51820", "a" * 300):
        why = raised(P.from_dict, dict(base, masters=[dict(one[0], server=bad), one[1]]))
        check(f"server: {str(bad)[:30]!r} refuses the file", "is not a DNS name" in why, why)

    D = os.path.join(SCR, "doh")
    os.makedirs(D, exist_ok=True)

    def ssl_(*a):
        subprocess.run(["openssl", *a], cwd=D, capture_output=True, check=True)
    ssl_("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "2", "-subj", "/CN=lab",
         "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign",
         "-keyout", "ca.key", "-out", "ca.pem")
    for name, san in (("good", "IP:1.1.1.1"), ("other", "IP:8.8.8.8")):
        with open(f"{D}/{name}.ext", "w") as fh:
            # Python's strict verification wants both key identifiers, as public CAs give them.
            fh.write(f"subjectAltName={san}\nauthorityKeyIdentifier=keyid,issuer\nsubjectKeyIdentifier=hash\n"
                     "basicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n")
        ssl_("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-subj", "/CN=x", "-keyout", f"{name}.key",
             "-out", f"{name}.csr")
        ssl_("x509", "-req", "-in", f"{name}.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-days", "2", "-extfile", f"{name}.ext",
             "-out", f"{name}.pem")
    with open(f"{D}/doh.py", "w") as fh:
        fh.write(DOH)
    os.environ["SSL_CERT_FILE"] = f"{D}/ca.pem"

    def zone(*ips):
        with open(f"{D}/zone.json", "w") as fh:
            json.dump({"home.example.org": list(ips)}, fh)

    def asked():
        try:
            with open(f"{D}/asked") as fh:
                return fh.read().splitlines()
        except OSError:
            return []

    def serve_(cert="good"):
        srv = peer.popen("python3", f"{D}/doh.py", D, cert)
        srv.stdout.readline()
        return srv

    def turn(secs=12):
        """The daemon's main loop, until the lookup that is due is answered."""
        ctx, end = ksd.GLib.MainContext.default(), time.time() + secs
        while (F._asking or ctx.pending()) and time.time() < end:
            ctx.iteration(False)
            time.sleep(0.02)
        return ks.status

    def due():
        """...the next one, now."""
        F._tries = (F._tries[0], F._tries[1], -1000.0)
        ks.sync()
        return turn()

    def saved(ip):
        """What the agent does with an address: the connection has it."""
        for f in ("wireguard.peers", "wireguard.peers,wireguard.fwmark"):
            FAKE["show"][(f, "kiwi-a")] = (f"wireguard.peers:{hub_pub} allowed-ips=0.0.0.0/0 endpoint={ip}:51820"
                                          + ("\nwireguard.fwmark:0xcc4d" if "mark" in f else ""))
        sh("wg", "set", "kiwi-a", "peer", hub_pub, "remove")
        sh("wg", "set", "kiwi-a", "peer", hub_pub, "endpoint", f"{ip}:51820", "allowed-ips", "0.0.0.0/0", "persistent-keepalive", "1")

    def shake(secs=8):
        end = time.time() + secs
        while time.time() < end and not Net.wg_handshake("kiwi-a", hub_pub):
            time.sleep(0.2)
        return Net.wg_handshake("kiwi-a", hub_pub) > 0

    def others():
        """What a program of root's gets to: the DoH server, the LAN's DNS, the master's new address."""
        got = probe(peer, [("dns", v4, "10.9.0.2")], secs=2.0, port=53) | probe(peer, [("lan", v4, "10.9.0.2")], secs=2.0, port=5995)
        for name, addr, kind in (("doh", ("1.1.1.1", 443), socket.SOCK_STREAM), ("master", (NEW, 51820), socket.SOCK_DGRAM)):
            x = socket.socket(v4, kind)
            x.settimeout(1)
            x.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"lan0")
            try:
                x.connect(addr)
                x.send(b"x")
                got.add(name)
            except OSError:
                pass
            x.close()
        return got

    OLD, NEW = "203.0.113.40", "203.0.113.50"
    peer, keys, srv = Peer(), [], None
    REAL.add("wg")
    try:
        lan(peer)
        v2_world()
        for n in ("pc", "hub"):
            k = subprocess.run(["wg", "genkey"], capture_output=True, text=True, check=True).stdout.strip()
            f = os.path.join(SCR, f"mv-{n}.key")
            with open(f, "w", opener=lambda x, fl: os.open(x, fl, 0o600)) as fh:
                fh.write(k)
            keys.append((f, subprocess.run(["wg", "pubkey"], input=k, capture_output=True, text=True).stdout.strip()))
        (pc, pc_pub), (hub, hub_pub) = keys
        peer.run("ip", "link", "add", "hub", "type", "wireguard")
        peer.run("wg", "set", "hub", "private-key", hub, "listen-port", "51820", "peer", pc_pub, "allowed-ips", "10.99.0.7/32")
        for c in (("addr", "add", "10.99.0.1/32", "dev", "hub"), ("link", "set", "hub", "up"), ("route", "add", "10.99.0.7/32", "dev", "hub"),
                  ("addr", "add", "1.1.1.1/32", "dev", "peer0"), ("addr", "add", f"{OLD}/32", "dev", "peer0")):
            peer.run("ip", *c)
        sh("wg", "set", "kiwi-a", "private-key", pc, "fwmark", "0xcc4d")
        sh("ip", "route", "add", "default", "dev", "kiwi-a", "table", "52301")
        sh("ip", "rule", "add", "not", "fwmark", "0xcc4d", "table", "52301", "priority", "31665")
        sh("ip", "rule", "add", "table", "main", "suppress_prefixlength", "0", "priority", "31664")
        sh("ip", "link", "set", "kiwi-b", "down")
        FAKE["active"] = FAKE["active"][:1]
        zone(OLD)
        srv = serve_()
        cfg, ks = fresh(doh_servers="1.1.1.1")
        F = ks.finder
        saved(OLD)
        net_file(d=base)
        ks.load_policy()
        ks.follow_policy()
        check("the master answers: nothing is looked for", shake() and turn()["state"] == "protected"
              and (ks.sync() or ks.status["network_master_found"] == "") and not F.looking and "master lookup" not in chain("output"),
              str(ks.status))

        # its line gets another address
        peer.run("ip", "addr", "del", f"{OLD}/32", "dev", "peer0")
        peer.run("ip", "addr", "add", f"{NEW}/32", "dev", "peer0")
        zone(NEW)
        saved(OLD)                                      # (the session is over: 3 minutes in no time)
        ks.sync()
        check("no session: not at once, a tunnel that just comes up needs a moment", not F.looking and not asked()
              and "master lookup" not in chain("output") and F._timer != 0)
        F._since -= F.GRACE_SEC
        ks.sync()
        out = chain("output")
        # (a locked computer asks the default DoH servers, whatever its own settings say)
        check("20 s later it is looked for: the daemon's lookups get out, by their mark", F.looking == ["a"]
              and "meta mark 0x6b776e73 ip daddr { 1.1.1.1, 8.8.8.8 } tcp dport 443 accept" in out, out)
        check("...the person reads it", ks.status["detail"].endswith("so nothing gets through — looking for the new address of a"),
              ks.status["detail"])
        got = others()
        check("...no other program gets out for it, root's neither", got == set(), str(got))
        st = turn()
        check("the new address is found, through a tunnel that is dead, and said for the agent",
              st["network_master_found"] == f"a {NEW}" and asked() == ["home.example.org 10.9.0.1"], f"{st} {asked()}")
        out = chain("output")
        check("...it opens for WireGuard's own packets alone", f"meta mark 0x0000cc4d ip daddr {NEW} udp dport 51820 accept" in out
              and f"ip daddr {NEW} udp dport 51820 accept comment \"vpn endpoint\"" not in out and others() == set(), out)
        n = len(asked())
        ks.sync()
        turn()
        check("...not asked again at every look", len(asked()) == n and F._timer != 0)
        saved(NEW)                                      # the agent
        ks.sync()
        check("the agent put it into the connection: it is an ordinary server now", ks.status["network_master_found"] == ""
              and f"ip daddr {NEW} udp dport 51820 accept comment \"vpn endpoint\"" in chain("output"), chain("output"))
        check("...the master answers: nothing is looked for any more, the way of the lookups is shut", shake()
              and (ks.sync() or True) and not F.looking and "master lookup" not in chain("output") + chain("input")
              and "looking" not in ks.status["detail"], str(ks.status))

        # the master is only down
        def silent():
            saved(NEW)
            sh("wg", "set", "kiwi-a", "peer", hub_pub, "persistent-keepalive", "0")
            ks.sync()
            F._since -= F.GRACE_SEC
        peer.run("ip", "link", "set", "hub", "down")
        silent()
        st = due()
        check("its name still has the address the connection has: nothing found", st["network_master_found"] == "" and F.looking == ["a"])
        zone(NEW, "203.0.113.60")
        check("...one of several: the same", due()["network_master_found"] == "")
        zone(OLD)
        check("...an address that was left just now: not taken again, no going back and forth", due()["network_master_found"] == "")
        F._left[("a", OLD)] -= F.LEFT_SEC
        check("...ten minutes later it is", due()["network_master_found"] == f"a {OLD}")
        zone(NEW)
        check("...and dropped when the name has the connection's address again", due()["network_master_found"] == "")
        zone("127.0.0.1", "10.99.0.9", "192.168.1.1", "0.0.0.0", "224.0.0.1", "169.254.1.1")
        check("...addresses no master can have on the Internet: not taken", due()["network_master_found"] == "")
        zone()
        check("...a name without an address", due()["network_master_found"] == "")
        zone("203.0.113.60")
        for k, v in (("strict_input", True), ("hardening", "paranoid")):
            F.found.clear()
            cfg[k] = v
            check(f"...with {k} {v} too", due()["network_master_found"] == "a 203.0.113.60", str(ks.status))
        rs = sh("nft", "list", "table", "netdev", ksd.NETDEV_TABLE)
        check("...Paranoid's layer lets out the same and nothing else", "meta mark 0x6b776e73 ip daddr { 1.1.1.1, 8.8.8.8 } tcp dport 443" in rs
              and "meta mark 0x0000cc4d ip daddr 203.0.113.60 udp dport 51820" in rs, rs)
        cfg["strict_input"], cfg["hardening"] = False, "strict"

        # who may answer
        F.found.clear()
        srv.kill()
        srv.wait()
        srv = serve_("other")
        n = len(asked())
        check("a server with another's certificate: no answer is taken", due()["network_master_found"] == "" and len(asked()) == n)
        srv.kill()
        srv.wait()
        t = time.monotonic()
        F._tries = (F._tries[0], F._tries[1], -1000.0)
        ks.sync()
        took = time.monotonic() - t
        check("no server at all: the daemon goes on meanwhile, and asks again later", took < 3 and turn()["network_master_found"] == ""
              and F._timer != 0 and F.looking == ["a"], str(took))
        check("...the address the master had stays open meanwhile: nobody is locked out by a DoH server nobody reaches",
              f"ip daddr {NEW} udp dport 51820 accept comment \"vpn endpoint\"" in chain("output"), chain("output"))
        srv = serve_()

        # when not to
        sh("ip", "route", "del", "default", "dev", "lan0")
        n = len(asked())
        due()
        check("no network at all: nothing to ask through", len(asked()) == n and not F._asking)
        sh("ip", "route", "add", "default", "via", "10.9.0.2", "dev", "lan0")
        ks.sync()
        turn()
        check("...a network again: asked at once", len(asked()) == n + 1, str(asked()))
        F.reset()
        row = [("a", "home.example.org", "down", [OLD])]
        F.look(row, [])
        if F._since is not None:                # (not started at all: the fault)
            F._since -= F.GRACE_SEC
        F.look(row, [])
        check("the master's connection is down, not only silent: it is looked for all the same",
              F.looking == ["a"], str(F.looking))
        F.reset()
        # behind a trusted gateway the agent may take the masters' connections
        # down (docs/network-masters.md): down there is no master that moved
        keep = ks._v2_states
        ks._v2_states = json.dumps([{"name": m["name"], "state": "down"} for m in ks.policy.masters])
        seen = {}
        for where, gw in (("away", None), ("behind the gateway", {"name": "home gateway"})):
            F.reset()
            ev = types.SimpleNamespace(via_node="", gw_node=gw, looking=False, moved_ways=[])
            ks._look_for_masters(ev)
            if F._since is not None:
                F._since -= F.GRACE_SEC
            ks._look_for_masters(ev)
            seen[where] = (ev.looking, list(F.looking))
        ks._v2_states = keep
        F.reset()
        check("masters down away from home: looked for (the case below is not empty)",
              seen["away"][0] and seen["away"][1] == ["a"], str(seen))
        check("...behind a trusted gateway, where the agent takes them down: nothing looked for",
              not seen["behind the gateway"][0] and seen["behind the gateway"][1] == [], str(seen))
        sh("ip", "link", "set", "kiwi-a", "down")
        ks.sync()
        if F._since is not None:
            F._since -= F.GRACE_SEC
        ks.sync()
        st = turn()
        check("its tunnel down, NetworkManager still shows it: the person reads that it is looked for",
              st["state"] == "blocking" and "still shows" in st["detail"]
              and st["detail"].endswith("— looking for the new address of a"), str(st["detail"]))
        active, FAKE["active"] = FAKE["active"], []
        ks.sync()
        st = turn()
        check("...the connection down: the person waits, and reads the same",
              st["state"] == "blocking" and "waiting for" in st["detail"]
              and st["detail"].endswith("— looking for the new address of a"), str(st["detail"]))
        FAKE["active"] = active
        sh("ip", "link", "set", "kiwi-a", "up")
        ks.sync()
        REAL.discard("wg")
        FAKE["wg"]["kiwi-a"] = [("KA=", "0", "25")]
        FAKE["wg"]["kiwi-b"] = [("KB=", str(int(time.time())), "25")]
        sh("ip", "link", "set", "kiwi-b", "up")
        FAKE["active"] = ["kiwi-a:wireguard:kiwi-a", "kiwi-b:wireguard:kiwi-b"]
        ks.sync()
        check("another master answers: its agent asks through that one, nothing opens here", not F.looking
              and "master lookup" not in chain("output"), str(ks.status["network_master_states"]))
        del FAKE["wg"]["kiwi-b"]
        FAKE["wg"]["kiwi-b"] = [("KB=", "0", "25")]
        ks.sync()
        F._since -= F.GRACE_SEC
        net_file(d=dict(base, modes=["network"], default="network"))
        ks.load_policy()
        ks.follow_policy()
        st = turn()
        check("split tunnel: the same, and said", "looking for the new address of a" in st["detail"]
              and st["network_master_found"] == "a 203.0.113.60", str(st))
        got = probe(peer, [("dns", v4, "10.9.0.2")], secs=2.0, port=53)
        check("...the LAN's DNS stays shut", got == set(), str(got))
        net_file(d=dict(base, masters=POLICY2["masters"]))
        ks.load_policy()
        ks.follow_policy()
        check("a file without names: as before", not F.looking and "master lookup" not in chain("output"))
        net_file(d=dict(base, modes=["off"], default="off"))
        ks.load_policy()
        ks.follow_policy()
        check("off: nothing is looked for", F._since is None and ks.status["network_master_found"] == "")
    finally:
        REAL.discard("wg")
        os.environ.pop("SSL_CERT_FILE", None)
        for f, _pub in keys:
            os.unlink(f)
        if srv:
            srv.kill()
        peer.close()


def t_endpoints():
    sp = Net._split_hostport
    for tok, want in (("198.51.100.44:51820", ("198.51.100.44", "51820", "")),
                      ("198.51.100.44\\:51820", ("198.51.100.44", "51820", "")),
                      ("[2001:db8::1]:51820", ("2001:db8::1", "51820", "")),
                      ("2001:db8::1", ("2001:db8::1", "", "")),
                      ("vpn.example.com", ("vpn.example.com", "", "")),
                      ("vpn.example.com:443:tcp", ("vpn.example.com", "443", "tcp")),
                      (" 203.0.113.52:53", ("203.0.113.52", "53", ""))):
        check(f"endpoint {tok!r}", sp(tok) == want, str(sp(tok)))
    FAKE["show"][("wireguard.peers", "wg")] = ("wireguard.peers:KEY= allowed-ips=0.0.0.0/0;::/0 "
                                               "endpoint=198.51.100.44:51820 persistent-keepalive=25")
    check("WireGuard: saved peer -> udp/port",
          Net.static_endpoints("wg") == [("198.51.100.44", "udp", "51820")])
    FAKE["show"][("vpn.data", "ov")] = (
        "vpn.data:ca = /x/ca.pem, cipher = AES-256-GCM, dev = tun, proto-tcp = yes, "
        "remote = 203.0.113.52:53\\, 203.0.113.52:80\\, 203.0.113.108:1194, ta-dir = 1")
    check("OpenVPN: every remote with its port, protocol from proto-tcp",
          Net.static_endpoints("ov") == [("203.0.113.52", "tcp", "53"), ("203.0.113.52", "tcp", "80"),
                                         ("203.0.113.108", "tcp", "1194")], str(Net.static_endpoints("ov")))
    FAKE["show"][("vpn.data", "ov2")] = "vpn.data:port = 443, remote = a.example:1194:udp\\, b.example"
    check("OpenVPN: per-remote protocol, default port from `port`",
          Net.static_endpoints("ov2") == [("a.example", "udp", "1194"), ("b.example", "udp", "443")])
    FAKE["show"][("vpn.data", "ov3")] = ("vpn.data:proxy-port = 3128, proxy-server = 10.1.1.1, "
                                         "proxy-type = http, remote = far.example:443")
    check("OpenVPN through a proxy: the proxy is the endpoint",
          Net.static_endpoints("ov3") == [("10.1.1.1", "tcp", "3128")])
    FAKE["show"][("vpn.data", "ov4")] = "vpn.data:port = 1194, remote = 203.0.113.52:443 203.0.113.108 198.51.100.9:53:tcp"
    check("OpenVPN: servers apart by spaces, as NetworkManager also takes them",
          Net.static_endpoints("ov4") == [("203.0.113.52", "udp", "443"), ("203.0.113.108", "udp", "1194"),
                                          ("198.51.100.9", "tcp", "53")], str(Net.static_endpoints("ov4")))
    FAKE["show"] = {}


def t_nm():
    """How NetworkManager's listings are read."""
    FAKE["active"] = [r"home\: wg:wireguard:wg0"]
    FAKE["all"] = [r"home\: wg:wireguard", "plain:802-3-ethernet"]
    check("a connection name containing a colon is read whole",
          Net.active_vpns() == ["home: wg"] and Net.conn_active("home: wg")
          and Net.all_vpns() == [("home: wg", "wireguard", "yes")], str(Net.all_vpns()))

    if "Error" in sh("ip", "tuntap", "add", "dev", "tun0", "mode", "tun"):
        print("  skip  (no tun device available here)")
        return
    sh("ip", "tuntap", "add", "dev", "tun7", "mode", "tun")
    sh("ip", "addr", "add", "10.41.0.5/21", "dev", "tun0")
    # what NM really lists with OpenVPN up: the connection, and its tun device
    FAKE["active"] = ["corp-ovpn:vpn:eth0", "tun0:tun:tun0", "Wired:802-3-ethernet:eth0"]
    FAKE["all"] = ["corp-ovpn:vpn", "tun0:tun", "other-wg:wireguard", "Wired:802-3-ethernet"]
    FAKE["show"][("IP4.ADDRESS,IP6.ADDRESS,IP4.GATEWAY", "corp-ovpn")] = \
        "IP4.ADDRESS[1]:10.41.0.5/21\nIP4.GATEWAY:10.41.0.1"
    check("a plugin VPN's own tun device is not a second VPN",
          Net.active_vpns() == ["corp-ovpn"], str(Net.active_vpns()))
    check("...and is not offered as a connection to protect",
          [v[0] for v in Net.all_vpns()] == ["corp-ovpn", "other-wg"], str(Net.all_vpns()))
    cfg, ks = fresh(vpn="corp-ovpn")
    ev = ksd.Situation(cfg, ks.resolver).evaluate()
    check("...so the protected VPN does not conflict with itself", ev.conflicts == [], str(ev.conflicts))
    FAKE["active"].append("tun7:tun:tun7")
    FAKE["all"].append("tun7:tun")
    check("a tun started outside NetworkManager still counts as another tunnel",
          Net.active_vpns() == ["corp-ovpn", "tun7"]
          and ksd.Situation(cfg, ks.resolver).evaluate().conflicts == ["tun7"])
    cfg, ks = fresh(vpn="tun7")
    check("...and can itself be the protected one", Net.conn_active("tun7")
          and "tun7" in [v[0] for v in Net.all_vpns()])
    FAKE["active"], FAKE["all"], FAKE["show"] = [], [], {}


def t_fwd():
    lan, guest = Peer(), Peer()
    try:
        link(lan)
        sh("ip", "link", "add", "vm0", "type", "veth", "peer", "name", "g0")
        sh("ip", "link", "set", "g0", "netns", guest.pid)
        sh("ip", "addr", "add", "10.88.0.1/24", "dev", "vm0")
        sh("ip", "link", "set", "vm0", "up")
        guest.run("ip", "link", "set", "lo", "up")
        guest.run("ip", "addr", "add", "10.88.0.2/24", "dev", "g0")
        guest.run("ip", "link", "set", "g0", "up")
        guest.run("ip", "route", "add", "default", "via", "10.88.0.1")
        with open("/proc/sys/net/ipv4/ip_forward", "w") as fh:
            fh.write("1")
        time.sleep(1.5)
        ping = lambda dst: "1 received" in guest.run("ping", "-c1", "-W2", dst)   # noqa: E731
        check("baseline: the guest reaches the LAN host", ping("10.9.0.2"))
        cfg, ks = fresh(bypass_subnets="10.9.0.0/24")
        ksd.nft_apply(ks.fw.full(mkev(), cfg.settings(), []))
        check("strict: a guest can use an allowed LAN, replies included", ping("10.9.0.2"))
        check("...and still cannot reach anything else", not ping("203.0.113.9"))
        lan_to_guest = "1 received" in lan.run("ping", "-c1", "-W2", "10.88.0.2")
        check("...and the LAN cannot open a connection INTO the guest", not lan_to_guest)

        def asks(port):
            """What a resolver on the allowed LAN hears from the guest."""
            rx = lan.popen("python3", "-c", RECV, "3", str(port))
            time.sleep(0.5)
            guest.run("python3", "-c", "import socket,time\ns=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)\n"
                      f"for i in range(6):\n s.sendto(b'asked',('10.9.0.2',{port})); time.sleep(0.3)")
            return rx.communicate(timeout=10)[0].split()
        check("...but its lookups do not go to a resolver there, like this computer's own",
              asks(53) == [] and asks(5353) == ["asked"], chain("forward"))

        # The guest asks this computer for an address. It has none yet, so the
        # question comes from 0.0.0.0 and both ways are broadcasts.
        def lease():
            srv = subprocess.Popen([sys.executable, "-c", """
import select, socket
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"vm0")
s.bind(("0.0.0.0", 67))
print("up", flush=True)
if select.select([s], [], [], 3)[0]:
    s.recv(100); print("asked", flush=True)
    try: s.sendto(b"offer", ("255.255.255.255", 68))
    except OSError: pass
"""], stdout=subprocess.PIPE, text=True)
            srv.stdout.readline()
            got = guest.run(sys.executable, "-c", r"""
import socket, struct, time
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0800))
s.bind(("g0", 0x0800)); s.settimeout(0.4)
udp = struct.pack("!HHHH", 68, 67, 11, 0) + b"ask"
h = struct.pack("!BBHHHBBH4s4s", 69, 0, 20 + len(udp), 1, 0, 64, 17, 0, bytes(4), b"\xff" * 4)
c = sum(struct.unpack("!10H", h)); c = (c & 65535) + (c >> 16); c = ~((c & 65535) + (c >> 16)) & 65535
s.send(b"\xff" * 6 + s.getsockname()[4] + b"\x08\x00" + h[:10] + struct.pack("!H", c) + h[12:] + udp)
end = time.time() + 2
while time.time() < end:
    try: r = s.recv(2000)
    except OSError: continue
    if r[-5:] == b"offer": print("offer from", socket.inet_ntoa(r[26:30])); break
""")
            return srv.communicate(timeout=10)[0].split() + got.split()
        ksd.nft_drop_tables()
        whole = ["asked", "offer", "from", "10.88.0.1"]
        check("baseline: a guest without an address gets one", lease() == whole, str(lease()))
        ksd.nft_apply(ks.fw.full(mkev(), cfg.settings(), []))
        check("armed: this computer's own services are closed to guests", lease() == [], str(lease()))
        cfg, ks = fresh(mgmt_subnets="10.88.0.0/24")
        ksd.nft_apply(ks.fw.full(mkev(), cfg.settings(), []))
        check("its network in mgmt_subnets: the guest gets an address", lease() == whole, str(lease()))
        check("...and still nothing but broadcasts leaves as a DHCP server", "sport 67" in chain("output") and
              all("255.255.255.255" in ln for ln in chain("output").splitlines() if "sport 67" in ln), chain("output"))
        cfg, ks = fresh(mgmt_subnets="fd00:88::/64")
        ksd.nft_apply(ks.fw.full(mkev(), cfg.settings(), []))
        check("...no IPv4 network there, no such rule", "mgmt dhcp" not in chain("output") + chain("input"))
    finally:
        lan.close()
        guest.close()


HS_SEND = r"""
import socket, sys, time
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("0.0.0.0", int(sys.argv[1])))
end = time.time() + float(sys.argv[4])
while time.time() < end:
    try: s.sendto(b"x", (sys.argv[2], int(sys.argv[3])))
    except OSError: pass
    time.sleep(0.2)
"""
HS_RECV = r"""
import socket, select, sys
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("0.0.0.0", int(sys.argv[1])))
r, _, _ = select.select([s], [], [], float(sys.argv[2]))
print("got" if r else "nothing")
"""


def t_hotspot():
    """kiwi-hotspot's access point under an armed kill switch: its DHCP and its
    tunnel device are let through, nothing else is, and its note is believed
    only as far as the machine agrees with it."""
    import fcntl
    import select
    import struct
    lan, phone = Peer(), Peer()
    ksd.HOTSPOT_JSON = SCR + "/firewall.json"
    wifi = {"ap0"}
    Net.is_wifi = staticmethod(lambda i: i in wifi)

    def note(mode=0o600, **over):
        d = {"device": "ap0", "tun": "kh-tun", "subnet": "10.42.77.0/24", **over}
        with open(ksd.HOTSPOT_JSON, "w") as fh:
            json.dump(d, fh)
        os.chmod(ksd.HOTSPOT_JSON, mode)

    def no_note():
        if os.path.exists(ksd.HOTSPOT_JSON):
            os.remove(ksd.HOTSPOT_JSON)

    try:
        link(lan)
        sh("ip", "link", "add", "ap0", "type", "veth", "peer", "name", "sta0")
        sh("ip", "link", "set", "sta0", "netns", phone.pid)
        sh("ip", "addr", "add", "10.42.77.1/24", "dev", "ap0")
        sh("ip", "link", "set", "ap0", "up")
        phone.run("ip", "link", "set", "lo", "up")
        phone.run("ip", "addr", "add", "10.42.77.10/24", "dev", "sta0")
        phone.run("ip", "link", "set", "sta0", "up")
        phone.run("ip", "route", "add", "default", "via", "10.42.77.1")
        # the hotspot's tunnel device, a real tun this test reads like the
        # tunnel program would
        tun = os.open("/dev/net/tun", os.O_RDWR)
        fcntl.ioctl(tun, 0x400454CA, struct.pack("16sH", b"kh-tun", 0x0001 | 0x1000))
        sh("ip", "addr", "add", "198.18.0.1/24", "dev", "kh-tun")
        sh("ip", "link", "set", "kh-tun", "up")
        with open("/proc/sys/net/ipv4/ip_forward", "w") as fh:
            fh.write("1")
        time.sleep(1.5)

        def drain():
            while select.select([tun], [], [], 0)[0]:
                os.read(tun, 2000)

        def into_tunnel():
            """A packet of the phone's arrives on the tunnel device."""
            drain()
            phone.run("ping", "-c2", "-i0.3", "-W1", "198.18.0.2")
            end = time.time() + 1.0
            while time.time() < end:
                if select.select([tun], [], [], 0.2)[0]:
                    pkt = os.read(tun, 2000)
                    if pkt[12:16] == socket.inet_aton("10.42.77.10"):
                        return True
            return False

        def dhcp_in():
            """The phone's request (68 -> 67) reaches a server on this machine."""
            rx = subprocess.Popen([sys.executable, "-c", HS_RECV, "67", "2.5"],
                                  stdout=subprocess.PIPE, text=True)
            time.sleep(0.4)
            tx = phone.popen("python3", "-c", HS_SEND, "68", "10.42.77.1", "67", "1.5")
            got = rx.communicate()[0].strip() == "got"
            tx.wait()
            return got

        def dhcp_out():
            """This machine's answer (67 -> 68) reaches the phone."""
            rx = phone.popen("python3", "-c", HS_RECV, "68", "2.5")
            time.sleep(0.4)
            tx = subprocess.Popen([sys.executable, "-c", HS_SEND, "67", "10.42.77.10", "68", "1.5"])
            got = rx.communicate()[0].strip() == "got"
            tx.wait()
            return got

        def apply(cfg, ks, ev=None):
            return ksd.nft_apply(ks.fw.full(ev or mkev(), cfg.settings(), []))

        check("baseline: the phone's packets reach the tunnel device", into_tunnel())
        check("baseline: dhcp both ways", dhcp_in() and dhcp_out())

        cfg, ks = fresh()
        no_note()
        apply(cfg, ks)
        check("armed, no hotspot: dhcp toward this machine is dropped", not dhcp_in())
        check("...and so is a dhcp answer from it", not dhcp_out())
        check("...and nothing is forwarded into a tun device", not into_tunnel())

        note()
        check("with the hotspot's note the ruleset loads", apply(cfg, ks))
        check("the phone gets its lease: request in", dhcp_in())
        check("...and the answer out", dhcp_out())
        check("its packets reach the hotspot's tunnel device", into_tunnel())
        fwd = chain("forward")
        check("...and the way back is open from that device only",
              'iifname "kh-tun" oifname "ap0" accept' in fwd, fwd)
        check("the phone still cannot go out through the LAN",
              "1 received" not in phone.run("ping", "-c1", "-W1", "10.9.0.2")
              and "1 received" not in phone.run("ping", "-c1", "-W1", "203.0.113.9"))
        check("the dhcp answer is open on the access point only",
              'oifname "ap0" udp sport 67' in chain("output")
              and not probe(lan, [("leak", socket.AF_INET, "203.0.113.9")], secs=2.5))
        out_lan = subprocess.Popen([sys.executable, "-c", HS_SEND, "67", "10.9.0.2", "68", "1.5"])
        rx = lan.popen("python3", "-c", HS_RECV, "68", "2.5")
        check("...a 67 -> 68 packet toward the LAN is still dropped",
              rx.communicate()[0].strip() == "nothing")
        out_lan.wait()

        # hardening: standard has no forward chain to open, paranoid has one more layer
        cfg, ks = fresh(hardening="standard")
        apply(cfg, ks)
        check("standard: dhcp is let through as well", dhcp_in() and dhcp_out())
        fake_physical("ap0", "lan0")
        cfg, ks = fresh(hardening="paranoid", hardening_confirmed=True)
        ok = apply(cfg, ks)
        egress = sh("nft", "list", "chain", "netdev", ksd.NETDEV_TABLE, "egress_ap0")
        check("paranoid: loads, and the access point's card may send to its clients",
              ok and "10.42.77.0/24" in egress and "hotspot dhcp" in egress, egress)
        check("paranoid: the lease still gets out", dhcp_out())
        check("paranoid: the LAN card got none of it",
              "hotspot" not in sh("nft", "list", "chain", "netdev", ksd.NETDEV_TABLE, "egress_lan0"))

        # the note is believed only as far as the machine agrees
        cfg, ks = fresh()
        for why, kw in (("a real card as its tunnel", {"tun": "lan0"}),
                        ("a tunnel that does not exist", {"tun": "nope0"}),
                        ("an access point that is no Wi-Fi card", {"device": "lan0"}),
                        ("a public network", {"subnet": "8.8.8.0/24"}),
                        ("a network that is none", {"subnet": "10.42.77.0/24; accept"}),
                        ("an interface name nft would choke on", {"device": 'ap0" accept #'}),
                        ("a file others can write", {"mode": 0o666})):
            wifi.add("lan0") if kw.get("tun") == "lan0" else wifi.discard("lan0")
            note(**kw)
            ok = apply(cfg, ks)
            check(f"a note with {why} opens nothing",
                  ok and "hotspot" not in sh("nft", "list", "table", "inet", ksd.TABLE))
        wifi.discard("lan0")
        note()
        check("a note naming the exit itself opens nothing",
              apply(cfg, ks, mkev(exit="kh-tun"))
              and "hotspot" not in sh("nft", "list", "table", "inet", ksd.TABLE))
        with open(ksd.HOTSPOT_JSON, "w") as fh:
            fh.write("{not json")
        check("a broken note opens nothing, and the ruleset still loads",
              apply(cfg, ks) and "hotspot" not in sh("nft", "list", "table", "inet", ksd.TABLE))

        # the daemon notices the hotspot coming and going without a link event
        note()
        before = Net.fingerprint()
        no_note()
        check("the drift check sees the note come and go", Net.fingerprint() != before)
        apply(cfg, ks)
        # (not asked of dhcp_in(): its flow from above is still tracked, and
        # the input chain accepts established flows whoever opened them)
        check("hotspot stopped: its openings are gone",
              "hotspot" not in sh("nft", "list", "table", "inet", ksd.TABLE) and not into_tunnel())
        os.close(tun)
    finally:
        lan.close()
        phone.close()


def t_churn():
    sh("ip", "link", "add", "nic0", "type", "dummy")
    sh("ip", "link", "set", "nic0", "up")
    sh("ip", "addr", "add", "192.168.60.5/24", "dev", "nic0", "valid_lft", "300", "preferred_lft", "200")
    raw1 = sh("ip", "-o", "addr", "show")
    fp1 = Net.fingerprint()
    time.sleep(2.2)
    check("a DHCP-style lease really does tick in `ip addr`", raw1 != sh("ip", "-o", "addr", "show"))
    check("the fingerprint ignores the countdown", fp1 == Net.fingerprint())
    sh("ip", "addr", "add", "192.168.61.5/24", "dev", "nic0")
    check("...and still sees a real change", fp1 != Net.fingerprint())

    sh("ip", "route", "add", "default", "dev", "nic0")       # so packets get as far as the hook
    cfg, ks = fresh(mgmt_subnets="192.168.60.0/24")
    ks.arm()
    drops = lambda: int(chain("output").split("ks-drop-out")[0].rsplit("packets", 1)[1].split()[0])   # noqa: E731
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    for _ in range(3):
        try:
            s.sendto(b"x", ("198.51.100.1", 9))
        except OSError:
            pass
    n = drops()
    check("blocked packets are counted", n >= 3, str(n))
    flushes = lambda: sum(1 for c in FAKE["calls"] if c[:2] == ["resolvectl", "flush-caches"])   # noqa: E731
    loads = sum(1 for line in LOG if line.startswith("applied"))
    notes, fl = ks.notified, flushes()
    for _ in range(3):
        ks.sync()
    check("re-syncing an unchanged world keeps the drop counters", drops() >= n, str(drops()))
    check("...signals no front-end", ks.notified == notes)
    check("...flushes no DNS cache", flushes() == fl)
    check("...and logs nothing", sum(1 for line in LOG if line.startswith("applied")) == loads)
    sh("nft", "delete", "table", "inet", ksd.TABLE)
    ks.sync()
    check("but a table that vanished is reloaded", "kiwi_ks" in tables())

    # the reconcile tick itself
    svc = ksd.Service.__new__(ksd.Service)
    svc.cfg, svc.ks, svc.conn, svc._fp, svc._last_sync = cfg, ks, None, "", time.monotonic()
    drifts = lambda: sum(1 for line in LOG if "drifted" in line)                  # noqa: E731
    d0 = drifts()
    svc._reconcile()
    svc._reconcile()
    check("the first tick after a start takes its baseline quietly", drifts() == d0 and svc._fp != "")
    sh("ip", "addr", "add", "192.168.62.5/24", "dev", "nic0")
    svc._reconcile()
    check("...and a change nobody announced is still called drift", drifts() == d0 + 1)
    cfg["armed"] = False
    svc._reconcile()
    check("...and disarmed, the tick does nothing and keeps no baseline", svc._fp == "")
    cfg["armed"] = True

    # the resolver path: flush once per change
    sh("ip", "link", "add", "wg9", "type", "dummy")
    FAKE["calls"].clear()
    ev = mkev(exit="wg9", resolver="10.8.0.1", dns_link="wg9")
    ks.dns.apply(ev, cfg.settings())
    ks.dns.apply(ev, cfg.settings())
    check("DNS steering is re-asserted every time, the cache flushed once", flushes() == 1
          and sum(1 for c in FAKE["calls"] if c[:3] == ["resolvectl", "dns", "wg9"]) == 2)
    ev.resolver = "10.8.0.53"
    ks.dns.apply(ev, cfg.settings())
    check("...and again when the resolver actually changes", flushes() == 2)
    live = ("IP4.SEARCHES,IP6.SEARCHES,IP4.DOMAIN,IP6.DOMAIN", "wg9")
    FAKE["show"][live] = "IP4.SEARCHES[1]:~.\nIP4.SEARCHES[2]:~corp"
    ks.dns.apply(mkev(exit="nic0", resolver="192.168.60.1", dns_link="nic0"), cfg.settings())
    check("names move to another link: the old tunnel does not get its own `~.` back meanwhile",
          not RESOLVED.get("wg9") and RESOLVED.get("nic0") == ["~."], str(RESOLVED))
    ks.dns.clear()
    check("...only once nothing is steered any more", RESOLVED.get("wg9") == ["~.", "~corp"],
          str(RESOLVED))
    del FAKE["show"][live]
    ks.dns.apply(ev, cfg.settings())
    sh("ip", "link", "del", "wg9")
    ks.dns.apply(mkev(exit="nic0", resolver="192.168.60.1", dns_link="nic0"), cfg.settings())
    check("a link that is gone (a tunnel that ended, a container's) is not kept for ever",
          "wg9" not in ks.dns.touched
          and "wg9" not in ksd.Config()["runtime"]["dns_links"], str(ks.dns.touched))
    ks.dns.clear()

    # the resolver TTL
    cfg, ks = fresh()
    cfg["endpoint_cache"]["vpn.example.com"] = ["198.51.100.7"]
    asked = []
    ks.resolver._doh_query = lambda *a: asked.append(a) or ["198.51.100.7"]
    for _ in range(5):
        ks.resolver.resolve("vpn.example.com")
    check("a hostname endpoint is not re-resolved on every apply", len(asked) == 2, str(len(asked)))

    # a firewall drops both DoH servers while armed: the addresses known from before
    def dropped(*a):
        raise OSError("timed out")
    ks.resolver._asked.clear()
    ks.resolver._doh_query = dropped
    keep = ksd.nft_present
    ksd.nft_present = lambda *a, **k: True          # armed: the system's resolver is shut
    try:
        got = ks.resolver.resolve("vpn.example.com")
        check("no DoH server answers while armed: the server's addresses known from before are used",
              got == ["198.51.100.7"] and any("using 1 cached" in line for line in LOG), str(got))
        check("...and kept for the next time", cfg["endpoint_cache"]["vpn.example.com"] == ["198.51.100.7"])
    finally:
        ksd.nft_present = keep


def t_monitor():
    from gi.repository import GLib
    loop = GLib.MainLoop()
    seen = []
    deb = ksd.Debounced(lambda: seen.append(time.monotonic()))
    mon = ksd.LinkMonitor(deb.poke)
    GLib.timeout_add(300, lambda: sh("ip", "link", "add", "ev0", "type", "dummy") and False)
    GLib.timeout_add(2600, lambda: mon._proc.kill() or False)
    GLib.timeout_add(5600, lambda: sh("ip", "link", "add", "ev1", "type", "dummy") and False)
    GLib.timeout_add(8000, loop.quit)
    loop.run()
    check("a kernel link event reaches the handler (debounced)", len(seen) >= 1)
    check("the monitor restarts after it dies", any("ip monitor ended" in line for line in LOG))
    check("...and delivers events again", len(seen) >= 2, str(len(seen)))

    # the ruleset deleted by somebody else: not up to 15 s without one
    sh("ip", "link", "add", "nic0", "type", "dummy")        # paranoid filters cards
    sh("ip", "link", "set", "nic0", "up")
    fake_physical("nic0")
    cfg, ks = fresh(hardening="paranoid")
    svc = ksd.Service.__new__(ksd.Service)
    svc.cfg, svc.ks, svc.conn, svc._fp, svc._last_sync = cfg, ks, None, "", 0
    told = []
    svc._emit_changed = lambda: told.append(1)
    pokes = []
    tables_ = ksd.TableMonitor(lambda: pokes.append(1) or svc._table_deleted())

    def turn(secs):
        GLib.timeout_add(int(secs * 1000), loop.quit)
        loop.run()

    def gone(*cmd, netdev=False):
        """Delete it, let the daemon's loop run; how long until it is back."""
        sh("nft", *cmd)
        t, end = time.monotonic(), time.monotonic() + 3
        while time.monotonic() < end:
            if ksd.nft_present(netdev=netdev):
                return time.monotonic() - t
            GLib.MainContext.default().iteration(False)
        return 99

    ks.arm()
    pokes.clear()
    ks._loaded = None
    ks.sync()
    turn(0.5)
    check("our own reload is heard, and is no reason to load again", pokes and not told
          and not any("was deleted" in x for x in LOG), f"{len(pokes)} {told}")
    for what, cmd in (("the whole ruleset flushed", ("flush", "ruleset")),
                      ("our table deleted", ("delete", "table", "inet", ksd.TABLE)),
                      ("the per-card table deleted", ("delete", "table", "netdev", ksd.NETDEV_TABLE))):
        dt = gone(*cmd, netdev=True)
        check(f"{what}: back at once", dt < 0.5 and "policy drop" in chain("output"), f"{dt:.2f}s")
        turn(0.5)
        check("...and said", told and ks.status["enforcing"] is True, str(ks.status))
        told.clear()
    sh("nft", "add", "table", "inet", "somebody")
    LOG.clear()
    sh("nft", "delete", "table", "inet", "somebody")
    turn(0.5)
    check("another program's table is not ours", not told and not any("was deleted" in x for x in LOG))
    ks._loaded = None
    dt = gone("flush", "ruleset")
    check("what was loaded is not known (a cut gateway): a block at once", dt < 0.5
          and "policy drop" in chain("output"), f"{dt:.2f}s")
    turn(0.5)
    sh("nft", "flush", "ruleset")
    st = svc._dispatch("GetStatus", None).unpack()[0]
    check("the status asks the kernel, also before that event is handled",
          st["enforcing"] is False and st["state"] == "unprotected", str(st))
    turn(0.5)
    ks.disarm()
    turn(0.5)
    check("disarmed on purpose: it stays away", not ksd.nft_present())
    check("junk from the socket is no deletion", not ksd.TableMonitor.deleted(b"")
          and not ksd.TableMonitor.deleted(b"\0" * 40) and not ksd.TableMonitor.deleted(b"\x10\0\0\0\x01\x0a" + b"\0" * 10))
    tables_.poke = lambda: None

    seen.clear()
    t0 = time.monotonic()
    tick = GLib.timeout_add(400, lambda: deb.poke() or True)      # a link that never settles
    GLib.timeout_add(9000, loop.quit)
    loop.run()
    GLib.source_remove(tick)
    check("a continuous stream of events cannot postpone the sync for ever",
          bool(seen) and seen[0] - t0 < 7.5, str([round(x - t0, 1) for x in seen[:3]]))


def t_dbus():
    """The real Service, on a private session bus, driven like a client would."""
    stuck = os.path.join(SCR, "stuck")
    child = subprocess.Popen([sys.executable, "-B", __file__, "_serve"], env=dict(os.environ, LAB_STUCK=stuck))
    dest, obj = ksd.BUS_NAME, ksd.OBJ_PATH

    def call(method, *args):
        r = subprocess.run(["gdbus", "call", "--session", "-d", dest, "-o", obj,
                            "-m", f"{dest}.{method}", *args], capture_output=True, text=True)
        return r.returncode, (r.stdout + r.stderr).strip()

    def cli(*args):
        r = subprocess.run(["bash", os.path.join(HERE, "..", "bin", "kiwi-killswitch"), *args], capture_output=True,
                           text=True, env=dict(os.environ, KIWI_KILLSWITCH_BUS="--session"))
        return r.returncode, r.stdout.strip(), r.stderr.strip()

    try:
        for _ in range(50):
            if call("GetStatus")[0] == 0:
                break
            time.sleep(0.2)
        rc, out = call("GetStatus")
        check("GetStatus answers and carries `state`", rc == 0 and "'state': <'off'>" in out, out)
        check("...and the version", f"'version': <'{ksd.VERSION}'>" in out, out)
        top = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        files = [open(os.path.join(top, f)).read() for f in
                 ("kiwi.manifest", "pyproject.toml", "src/kiwi_killswitch/__init__.py")]
        check("...the one of the manifest and the package", f"VERSION={ksd.VERSION}\n" in files[0]
              and f'\nversion = "{ksd.VERSION}"' in files[1]
              and f'__version__ = "{ksd.VERSION}"' in files[2], ksd.VERSION)
        rc, out = call("SetPending", "allow_in_ports", "22 99999")
        check("a bad value comes back as a D-Bus error with a readable reason",
              rc != 0 and "not a port" in out, out)
        rc, out = call("SetPending", "mgmt_subnets", "192.168.0.0/255.255.0.0")
        check("a netmask is accepted and stored as CIDR",
              rc == 0 and "'mgmt_subnets': '192.168.0.0/16'" in call("GetPending")[1])
        check("Apply promotes it", call("Apply")[0] == 0
              and "'mgmt_subnets': '192.168.0.0/16'" in call("GetConfig")[1])
        rc, out = call("WriteNode", "{'name': 'n', 'ip': '10.0.0.1', 'mac': '', 'dns': '1.1.1.1 accept'}")
        check("WriteNode refuses a resolver that is not an address", rc != 0 and "not an IP" in out, out)
        check("WriteNode accepts a good one", call(
            "WriteNode", "{'name': 'n', 'ip': '10.0.0.1', 'mac': 'AA:BB:CC:00:11:22', 'dns': '10.0.0.1'}")[0] == 0
            and "'mac': 'aa:bb:cc:00:11:22'" in call("ListNodes")[1])
        check("Arm refuses a name that reads as an option", call("Arm", "--help")[0] != 0)
        check("Arm works", call("Arm", "")[0] == 0)
        rc, out = call("GetStatus")
        check("...and reports blocking, enforcing", "'state': <'blocking'>" in out
              and "'enforcing': <true>" in out and "kiwi_ks" in tables(), out)
        sh("nft", "delete", "table", "inet", ksd.TABLE)
        rc, out = call("GetStatus")
        time.sleep(0.3)
        check("a table removed behind its back is there again, and the status is right",
              "kiwi_ks" in tables() and "'enforcing': <true>" in call("GetStatus")[1], call("GetStatus")[1])
        check("Disarm works", call("Disarm")[0] == 0 and "'state': <'off'>" in call("GetStatus")[1]
              and our_rules() == [], call("GetStatus")[1] + str(our_rules()))

        # rules that cannot be removed: Disarm answered "done", so `panic`
        # printed "disarmed" and never reached --panic, the way out. Its
        # --panic here is a stand-in: /usr/local/sbin of this namespace only.
        sbin = os.path.realpath("/usr/local/sbin")
        fake = os.path.join(SCR, "sbin")
        os.makedirs(fake, exist_ok=True)
        with open(os.path.join(fake, "kiwi-killswitchd"), "w") as fh:
            fh.write("#!/bin/sh\necho \"stand-in $*\"\n")
        os.chmod(os.path.join(fake, "kiwi-killswitchd"), 0o755)
        sh("mount", "--bind", fake, sbin)
        try:
            call("Arm", "")
            open(stuck, "w").close()
            rc, out, err = cli("disarm")
            check("CLI disarm while the rules cannot be removed: exit 1, and why", rc == 1
                  and "could not be removed" in err and "disarmed" not in out, f"{rc} {out} {err}")
            check("...and the status says so", "'state': <'blocking'>" in call("GetStatus")[1]
                  and "kiwi_ks" in tables(), call("GetStatus")[1])
            rc, out, err = cli("panic")
            check("CLI panic: on to --panic, not \"disarmed\"", "stand-in --panic" in out
                  and "disarmed" not in out and "tearing it down directly" in err, f"{rc} {out} {err}")
        finally:
            sh("umount", sbin)
            if os.path.exists(stuck):
                os.unlink(stuck)
        rc, out, err = cli("disarm")
        check("...once they can go: disarmed", rc == 0 and out == "disarmed" and our_rules() == []
              and "'state': <'off'>" in call("GetStatus")[1], f"{rc} {out} {err}")
        rc, out = subprocess.getstatusoutput(
            f"gdbus introspect --session -d {dest} -o {obj} | grep -cE '^ +(Arm|GetStatus|Changed)\\('")
        check("introspection lists the interface", out.strip() == "3", out)

        # the real service with its folder really read-only
        sh("mount", "--bind", SCR, SCR)
        sh("mount", "-o", "remount,bind,ro", SCR)
        try:
            rc, out = call("SetPending", "dns_search", "~ro")
            check("read-only disk: SetPending fails with the reason",
                  rc != 0 and "could not save" in out and "Read-only" in out, out)
            check("...and staged nothing", "~ro" not in call("GetPending")[1])
            check("...Arm still arms", call("Arm", "")[0] == 0
                  and "'enforcing': <true>" in call("GetStatus")[1])
            check("...and the status warns it would not survive a restart",
                  "could not be saved" in call("GetStatus")[1])
        finally:
            sh("mount", "-o", "remount,bind,rw", SCR)
        rc, out = call("SetPending", "dns_search", "~rw")
        check("writable again: the same edit is accepted and saved",
              rc == 0 and ksd.Config()["pending"].get("dns_search") == "~rw", out)
        check("...and the warning is gone", "'unsaved': <''>" in call("GetStatus")[1])
        call("Revert")
        call("Disarm")
    finally:
        child.kill()
        child.wait()

    # NetworkManager's monitor cannot start: the kernel's watchers still do
    started = os.path.join(SCR, "started")
    child = subprocess.Popen([sys.executable, "-B", __file__, "_serve"], env=dict(os.environ, LAB_NO_NM="1"))
    try:
        for _ in range(50):
            if os.path.exists(started):
                break
            time.sleep(0.2)
        got = json.load(open(started)) if os.path.exists(started) else {}
        check("NetworkManager's watcher cannot start: the links and the ruleset are still watched",
              got == {"monitor": False, "links": True, "tables": True}, str(got))
    finally:
        child.kill()
        child.wait()


def serve(fast=False):
    from gi.repository import GLib, Gio
    ksd.BUS_TYPE = Gio.BusType.SESSION
    ksd.log = lambda m: None
    if os.environ.get("LAB_VPNS"):            # the person's own connections
        FAKE["all"] = os.environ["LAB_VPNS"].split(",")
    if fast:
        # a file change has to reach the daemon even where inotify does not
        # work (a user namespace may have none to spare): tick every second
        ksd.RECONCILE_SEC = 1
    if os.environ.get("LAB_STUCK"):
        ran = ksd.run

        def stuck(cmd, **kw):
            if cmd[:3] == ["nft", "delete", "table"] and os.path.exists(os.environ["LAB_STUCK"]):
                return subprocess.CompletedProcess(cmd, 1, "", "Device or resource busy")
            return ran(cmd, **kw)
        ksd.run = stuck
    if os.environ.get("LAB_NO_NM"):
        class NoNM:
            def __init__(self, *_a):
                raise RuntimeError("NetworkManager is not on this bus")
        ksd.NMMonitor = NoNM
    svc = ksd.Service()
    svc.start()
    if os.environ.get("LAB_NO_NM"):
        # whole or not at all: the test reads it as soon as it is there
        with open(os.path.join(SCR, "started.tmp"), "w") as fh:
            json.dump({a: getattr(svc, a, None) is not None for a in ("monitor", "links", "tables")}, fh)
        os.replace(os.path.join(SCR, "started.tmp"), os.path.join(SCR, "started"))
    GLib.MainLoop().run()


def t_sysinstall():
    """The root half of install.sh, in a mount namespace of its own whose
    /etc parts, /usr/local and /run are folders of the lab: nothing of the
    host's is read or written, and no bus or resolver of the host's can be
    reached (no /run). systemctl and busctl are stubs; nft is the lab's."""
    box = os.path.join(SCR, "sys")
    calls = os.path.join(box, "calls.log")
    usrlocal = os.path.realpath("/usr/local")
    binds = {"etc-ks": "/etc/kiwi-killswitch", "dbus": "/etc/dbus-1/system.d",
             "units": "/etc/systemd/system", "usrlocal": usrlocal, "run": "/run"}
    stub = os.path.join(box, "stubs")
    repo = os.path.join(HERE, "..")
    shutil.rmtree(box, ignore_errors=True)
    for d in list(binds) + ["stubs", "state"]:
        os.makedirs(os.path.join(box, d))
    for d in ("bin", "sbin"):
        os.makedirs(os.path.join(box, "usrlocal", d))
    st = os.path.join(box, "state")
    # systemctl show: the daemon's process, from st/pids ("4242 4343": the first
    # asking gets 4242, every later one 4343; none: 0, nothing runs). The CLI's
    # status answers from the st/answer_at-th asking on (none: never). sleep
    # takes no time but moves a clock of the lab's (st/clock, in hundredths),
    # and `date +%s` reads that one: five minutes of waiting are some seconds.
    # st/hang: each asking takes 5 s of that clock; st/hang_real: the first one
    # hangs for real, as a daemon that owns the name and answers nothing.
    # st/full: writing the previous version back fails, as on a full disk.
    # st/ro_bus: the bus policy's folder cannot be written (read-only).
    # st/stuck: nft cannot delete a table.
    for name, body in (("systemctl", f'echo "systemctl $*" >> {calls}\n[ "$1" = is-active ] && exit 3\n'
                                     f'if [ "$1" = show ]; then n=$(($(cat {st}/shows 2>/dev/null || echo 0) + 1)); '
                                     f'echo $n > {st}/shows; set -- $(cat {st}/pids 2>/dev/null || echo 0); '
                                     'while [ $# -gt 1 ] && [ $n -gt 1 ]; do shift; n=$((n - 1)); done; echo $1; fi\nexit 0'),
                       ("busctl", f'echo "busctl $*" >> {calls}\nexit 0'),
                       ("nft", f'echo "nft $*" >> {calls}\n'
                               f'[ -e {st}/stuck ] && [ "$1 $2" = "delete table" ] && exit 1\nexec /usr/sbin/nft "$@"'),
                       ("sleep", f'c=$(cat {st}/clock 2>/dev/null || echo 0)\ncase "$1" in 0.25) d=25;; *) d=$((${{1%%.*}} * 100));; esac\n'
                                 f'echo $((c + d)) > {st}/clock\nexit 0'),
                       ("date", f'if [ "$1" = +%s ]; then echo $(($(cat {st}/clock 2>/dev/null || echo 0) / 100)); exit 0; fi\n'
                                'exec /usr/bin/date "$@"'),
                       ("install", f'if [ -e {st}/ro_bus ]; then case "$3" in */system.d/*) exit 1;; esac; fi\n'
                                   f'if [ -e {st}/full ]; then case "$2" in */kiwi-killswitch-update.*/policy) ;; '
                                   '*/kiwi-killswitch-update.*) echo half > "$3"; exit 1;; esac; fi\nexec /usr/bin/install "$@"'),
                       ("python3", f'if [ "$1 $2 $4 $5" = "-I -c kv GetStatus" ]; then n=$(($(cat {st}/asks 2>/dev/null || echo 0) + 1)); '
                                   f'echo $n > {st}/asks; a=$(cat {st}/answer_at 2>/dev/null || echo 0); '
                                   f'[ -e {st}/hang_real ] && [ $n = 1 ] && exec /usr/bin/sleep 60; '
                                   f'[ -e {st}/hang ] && echo $(($(cat {st}/clock 2>/dev/null || echo 0) + 500)) > {st}/clock; '
                                   '[ "$a" -gt 0 ] && [ "$n" -ge "$a" ] && { echo "state = protected"; exit 0; }; exit 1; fi\n'
                                   'exec /usr/bin/python3 "$@"')):
        with open(os.path.join(stub, name), "w") as fh:
            fh.write(f"#!/bin/sh\n{body}\n")
        os.chmod(os.path.join(stub, name), 0o755)
    mounts = "".join(f"mount --bind {os.path.join(box, k)} {v}\n" for k, v in binds.items())
    env = {k: v for k, v in os.environ.items() if not k.startswith("DBUS_")}
    env.update(PATH=f"{stub}:/usr/sbin:/usr/bin:/sbin:/bin", KIWI_SCOPE="system")

    def inst(action, answer_at=0, pids="", *marks):
        with open(calls, "w"):
            pass
        for f in os.listdir(st):
            os.unlink(os.path.join(st, f))
        for f, v in (("answer_at", answer_at), ("pids", pids)) + tuple((m, 1) for m in marks):
            if v:
                with open(os.path.join(st, f), "w") as fh:
                    fh.write(f"{v}\n")
        r = subprocess.run(["unshare", "-m", "--propagation", "private", "bash", "-euc",
                            mounts + f'exec bash {repo}/install.sh {action}'],
                           env=env, capture_output=True, text=True, timeout=120)
        return r.returncode, r.stdout + r.stderr, open(calls).read()

    def path(p):
        """Where a path of the installer's is in the lab. Never the host's:
        a path outside the binds is a mistake of the test."""
        if p.startswith("/usr/local/"):
            p = usrlocal + p[len("/usr/local"):]
        for k, v in binds.items():
            if p.startswith(v + "/"):
                return os.path.join(box, k, p[len(v) + 1:])
        raise AssertionError(f"{p} is not in the lab")

    def old(p, text, mode=0o755):
        os.makedirs(os.path.dirname(path(p)), exist_ok=True)
        with open(path(p), "w") as fh:
            fh.write(text)
        os.chmod(path(p), mode)

    daemon, cli = "/usr/local/sbin/kiwi-killswitchd", "/usr/local/bin/kiwi-killswitch"
    conf = "/etc/dbus-1/system.d/eu.kiwinetwork.KillSwitch.conf"
    unit = "/etc/systemd/system/kiwi-killswitchd.service"
    new_daemon = open(os.path.join(repo, "daemon", "kiwi-killswitchd")).read()

    rc, out, log_ = inst("install")
    check("a first install whose daemon does not answer (no bus here): installed, with a warning",
          rc == 0 and open(path(daemon)).read() == new_daemon and "not answering" in out
          and os.path.exists(path(conf)), out[-400:])

    # an update from a version that answered to one that does not: the
    # computer was left with a daemon nobody can reach, and "installed"
    def olds():
        for p_, text in ((daemon, "#!/bin/sh\n# old daemon\nexit 0\n"), (cli, "#!/bin/sh\nexit 0\n"),
                         (conf, "<!-- old policy -->\n"), (unit, "[Service]\n# old unit\n")):
            old(p_, text, 0o644 if p_ in (conf, unit) else 0o755)

    def rolled_back(rc):
        return rc != 0 and "# old daemon" in open(path(daemon)).read()

    # the rules of the computer while all of it happens: the update never
    # touches them, and the daemon that stops leaves them in the kernel
    with open(os.path.join(box, "rules.nft"), "w") as fh:
        fh.write("table inet kiwi_ks { chain output { type filter hook output priority -10; policy drop; }; }\n")
    sh("nft", "-f", os.path.join(box, "rules.nft"))
    rules = sh("nft", "list", "table", "inet", "kiwi_ks")
    check("(the rules of the computer are loaded)", "kiwi_ks" in tables() and "policy drop" in rules, rules)
    olds()
    rc, out, log_ = inst("update")
    check("an update whose new daemon does not answer: the previous version is put back, and it says so",
          rc != 0 and "# old daemon" in open(path(daemon)).read() and open(path(cli)).read() == "#!/bin/sh\nexit 0\n"
          and "old policy" in open(path(conf)).read() and "old unit" in open(path(unit)).read()
          and os.stat(path(daemon)).st_mode & 0o777 == 0o755, f"rc {rc} {out[-500:]}")
    check("...and the previous daemon is started again", log_.count("restart kiwi-killswitchd.service") == 2
          and "daemon-reload" in log_.split("restart kiwi-killswitchd.service")[1], log_)
    check("...the blocking stays in force all the while: no rule is touched", "nft " not in log_
          and sh("nft", "list", "table", "inet", "kiwi_ks") == rules, log_)

    # a slow machine: the new daemon answers after 50 s. It was taken back
    # after 30, at every update, so the update never arrived
    olds()
    rc, out, log_ = inst("update", answer_at=200, pids="4242")
    check("a new daemon still starting after 30 s is waited for, and it is the update",
          rc == 0 and open(path(daemon)).read() == new_daemon and "still starting" in out
          and log_.count("restart kiwi-killswitchd.service") == 1, f"rc {rc} {out[-500:]}")
    olds()
    rc, out, log_ = inst("update", pids="4242 4343")
    check("...one that was started again meanwhile is not: it failed, and the previous version is back",
          rolled_back(rc) and "nft " not in log_, f"rc {rc} {out[-400:]}")
    olds()
    rc, out, log_ = inst("update", pids="4242")
    def waited():
        return int(open(os.path.join(st, "clock")).read()) / 100

    check("...nor one silent for five minutes", rolled_back(rc) and 300 <= waited() < 301,
          f"rc {rc} {waited()} s {out[-400:]}")
    # a daemon that owns the name and answers nothing: each asking waited for
    # the bus's 30 s, and the five minutes were more than an hour
    olds()
    t0 = time.time()
    rc, out, log_ = inst("update", 0, "4242", "hang", "hang_real")
    check("...nor one that owns the name and hangs: each asking ends after 5 s, and it is taken back "
          "after five minutes by the clock", rolled_back(rc) and time.time() - t0 < 30 and 300 <= waited() < 310,
          f"rc {rc} {time.time() - t0:.0f} s real, {waited()} s {out[-400:]}")
    check("the blocking is still the same", sh("nft", "list", "table", "inet", "kiwi_ks") == rules)
    sh("nft", "delete", "table", "inet", "kiwi_ks")
    left = [f for d in ("usrlocal/bin", "usrlocal/sbin", "dbus", "units")
            for f in os.listdir(os.path.join(box, d)) if f.startswith(".") or f.endswith((".new", ".tmp"))]
    check("...no half-written file is left beside them", not left and not [
          f for f in os.listdir(os.path.join(box, "run")) if "update" in f], str(left))

    # the disk is full while the previous version goes back: the half-written
    # file took the good one's place, and then the copies were deleted
    olds()
    rc, out, log_ = inst("update", 0, "", "full")
    kept = [os.path.join(box, "run", f) for f in os.listdir(os.path.join(box, "run")) if "update" in f]
    check("a full disk while the previous version goes back: no half-written file takes a good one's place",
          rc != 0 and open(path(daemon)).read() == new_daemon
          and not [f for d in ("usrlocal/bin", "usrlocal/sbin", "dbus", "units")
                   for f in os.listdir(os.path.join(box, d)) if f.endswith(".new")], f"rc {rc} {out[-400:]}")
    check("...and the copies of the previous version are kept, and it says where",
          len(kept) == 1 and "# old daemon" in open(os.path.join(kept[0], "kiwi-killswitchd")).read()
          and f"kept in {kept[0].replace(os.path.join(box, 'run'), '/run')}" in out
          and "not back in full" in out, f"{kept} {out}")
    for k in kept:
        shutil.rmtree(k)

    # an update that stops part-way: the bus policy's folder cannot be
    # written, after the daemon and the command were replaced. The rollback
    # was silent, and it would have called the untouched policy "not back"
    olds()
    rc, out, log_ = inst("update", 1, "", "ro_bus")
    check("an update that stops part-way (a folder it cannot write): the daemon and the command go back",
          rc != 0 and "# old daemon" in open(path(daemon)).read() and open(path(cli)).read() == "#!/bin/sh\nexit 0\n"
          and open(path(conf)).read() == "<!-- old policy -->\n", f"rc {rc} {out[-400:]}")
    check("...the previous daemon is started again, and it says the previous version runs again",
          "systemctl restart kiwi-killswitchd.service" in log_ and "the previous version runs again" in out
          and "not back in full" not in out and "could not put" not in out, out[-500:])
    check("...nothing of it is left under /run", not [f for f in os.listdir(os.path.join(box, "run"))
                                                    if "update" in f], str(os.listdir(os.path.join(box, "run"))))

    # uninstall while neither the daemon nor its panic answers: the tables were
    # deleted while the daemon still ran, which put them back, and then it stopped
    old(daemon, "#!/bin/sh\nexit 1\n")
    old(cli, "#!/bin/sh\nexit 1\n")
    rc, out, log_ = inst("uninstall")
    lines = log_.splitlines()
    stop = next((i for i, x in enumerate(lines) if "disable --now kiwi-killswitchd.service" in x), 99)
    drop = next((i for i, x in enumerate(lines) if x.startswith("nft delete table inet kiwi_ks")), -1)
    check("uninstall with a daemon that answers nothing: stopped before its tables go",
          rc == 0 and 0 <= stop < drop and not os.path.exists(path(daemon)), log_)

    # rules that cannot be removed: the daemon and the command that remove
    # them were deleted anyway, and the computer stayed blocked
    old(daemon, "#!/bin/sh\nexit 0\n")
    old(cli, "#!/bin/sh\nexit 0\n")
    sh("nft", "-f", os.path.join(box, "rules.nft"))
    check("(loaded again)", "kiwi_ks" in tables())
    rc, out, log_ = inst("uninstall", 0, "", "stuck")
    check("uninstall while the rules cannot be removed: nothing is uninstalled, and it says what to run",
          rc != 0 and os.path.exists(path(daemon)) and os.path.exists(path(cli))
          and "nothing was uninstalled" in out and "--panic" in out, f"rc {rc} {out[-300:]} LOG {log_}")
    sh("nft", "delete", "table", "inet", "kiwi_ks")


def t_install():
    """The user half of install.sh in a throwaway home: the app icon through
    install, a choice in Preferences, update, uninstall, reinstall and purge.
    A plain uninstall removes the icon and keeps the choice; the reinstall
    used to say "kept" and leave the launcher with no icon at all."""
    home = os.path.join(SCR, "home")
    stub = os.path.join(SCR, "stubs")
    os.makedirs(stub, exist_ok=True)
    for c in ("gnome-extensions", "gtk-update-icon-cache", "update-desktop-database"):
        with open(os.path.join(stub, c), "w") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(os.path.join(stub, c), 0o755)
    env = dict(os.environ, HOME=home, XDG_DATA_HOME=f"{home}/.local/share",
               XDG_CONFIG_HOME=f"{home}/.config", PATH=f"{stub}:{os.environ['PATH']}",
               KIWI_SCOPE="user", KIWI_GUI="1")
    repo = os.path.join(HERE, "..")
    icon = f"{home}/.local/share/icons/hicolor/scalable/apps/eu.kiwinetwork.KiwiKillSwitch.svg"
    choice = f"{home}/.config/kiwi-killswitch/settings.json"
    stock = open(os.path.join(repo, "data", "kiwi-killswitch.svg")).read()

    def inst(*a):
        r = subprocess.run(["bash", os.path.join(repo, "install.sh"), *a], env=env,
                           capture_output=True, text=True, cwd=repo)
        return r.returncode, r.stdout + r.stderr

    def now():
        if not os.path.exists(icon):
            return "missing"
        return "stock" if open(icon).read() == stock else "custom"

    rc, out = inst("install")
    check("install: the stock icon", rc == 0 and now() == "stock", out[-300:])
    os.makedirs(os.path.dirname(choice), exist_ok=True)
    with open(choice, "w") as fh:
        json.dump({"kit.icon_style": "night"}, fh)
    r = subprocess.run([sys.executable, "-P", "-c",
                        "from kiwi_killswitch import INFO; from kiwi_killswitch.kit import icon; "
                        "from kiwi_killswitch.kit.settings import Store; "
                        "print(icon.apply(INFO, Store(INFO, {})) or 'ok')"],
                       env=dict(env, PYTHONPATH=f"{home}/.local/lib/kiwi-killswitch"),
                       capture_output=True, text=True)
    check("a style chosen in Preferences is written by the app", now() == "custom", r.stdout + r.stderr)
    rc, out = inst("update")
    check("update keeps it", rc == 0 and now() == "custom" and "kept the app icon" in out, out[-300:])
    rc, out = inst("uninstall")
    check("uninstall removes the icon and keeps the choice",
          now() == "missing" and os.path.exists(choice), out[-300:])
    rc, out = inst("install")
    check("reinstall makes the chosen icon again (it used to leave none)",
          rc == 0 and now() == "custom" and "made the app icon" in out, out[-300:])
    with open(choice, "w") as fh:
        json.dump({"kit.icon_file": "gone.svg"}, fh)
    os.remove(icon)
    rc, out = inst("install")
    check("a chosen file that is gone: the stock icon, and a warning",
          rc == 0 and now() == "stock" and "cannot be made" in out, out[-300:])
    rc, out = inst("uninstall", "--purge")
    check("purge: the icon and the choice both go",
          now() == "missing" and not os.path.exists(os.path.dirname(choice)), out[-300:])
    env.pop("USER", None)
    env.pop("LOGNAME", None)
    rc, out = inst("install")
    check("install where USER is not set (a service, su without a login): it still runs to the end",
          rc == 0 and "unbound" not in out and now() == "stock", out[-300:])
    mine = os.path.join(os.path.dirname(choice), "icons", "mine.svg")
    os.makedirs(os.path.dirname(mine))
    with open(mine, "w") as fh:
        fh.write(stock)
    with open(choice, "w") as fh:
        json.dump({"kit.icon_file": "mine.svg"}, fh)
    rc, out = inst("uninstall", "--purge")
    check("purge: the choice goes, the person's own pictures stay, and it says so",
          rc == 0 and os.path.exists(mine) and not os.path.exists(choice) and "Kept your own icons" in out, out[-300:])


GROUPS = {"validate": t_validate, "limits": t_limits, "rulesets": t_rulesets, "failclosed": t_failclosed,
          "inject": t_inject, "mgmt": t_mgmt, "endpoints": t_endpoints, "near": t_near, "pcathome": t_pcathome, "refused": t_refused, "moved": t_moved, "replies": t_replies, "nodeonly": t_nodeonly, "autoown": t_autoown, "net6": t_net6,
          "arp": t_arp, "classify": t_classify, "nm": t_nm, "fwd": t_fwd, "churn": t_churn,
          "monitor": t_monitor, "dbus": t_dbus, "install": t_install, "sysinstall": t_sysinstall, "hotspot": t_hotspot,
          "netfile": t_netfile, "netabsent": t_netabsent, "netfull": t_netfull,
          "nexthop": t_nexthop, "gatecut": t_gatecut, "wayin": t_wayin, "waymesh": t_waymesh, "wayopen": t_wayopen, "droptables": t_droptables, "lanrange": t_lanrange, "netgateway": t_netgateway, "netv2": t_netv2, "netv2dns": t_netv2dns,
          "netnetwork": t_netnetwork, "netoff": t_netoff, "netbad": t_netbad, "gate6": t_gate6, "netlocked": t_netlocked,
          "netchoice": t_netchoice, "netauto": t_netauto, "rights": t_rights, "forall": t_forall,
          "netown": t_netown, "netsettings": t_netsettings, "ownsplit": t_ownsplit,
          "netfallback": t_netfallback, "netdbus": t_netdbus, "ext": t_ext}

if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else ""
    if which == "_serve":
        serve(fast=sys.argv[2:3] == ["fast"])
    elif which == "_mgmt_reboot":
        t_mgmt("reboot")
    elif which in GROUPS:
        print(f"== {which}")
        GROUPS[which]()
        with open(os.path.join(SCR, "result"), "w") as fh:
            json.dump(RESULTS, fh)
        sys.exit(1 if RESULTS["fail"] else 0)
    else:
        sys.exit(f"usage: lab.py <{'|'.join(GROUPS)}>   (run via tests/run.sh)")
