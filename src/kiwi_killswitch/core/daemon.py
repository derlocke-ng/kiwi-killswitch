"""The daemon, as the app reaches it: kiwi-killswitchd on the D-Bus system bus.

No pkexec, no polkit prompts: the daemon's bus policy lets the admin group
(wheel, or sudo on Debian) call it, so everything here is passwordless. The
daemon checks every value itself; a refusal comes back as a D-Bus error whose
message is the daemon's own reason (see `reason`).

Every call blocks until the daemon answers, so the window makes them through
the kit's worker, never on the main loop.
"""

from __future__ import annotations

import re

from gi.repository import Gio, GLib

DEST = "eu.kiwinetwork.KillSwitch"
OBJ = "/eu/kiwinetwork/KillSwitch"
TIMEOUT_MS = 15000


def reason(err) -> str:
    """The daemon's own words for a refusal, without the D-Bus error name."""
    return re.sub(r"^GDBus\.Error:\S+\s+", "", getattr(err, "message", None) or str(err))


class Daemon:
    """A thin synchronous client. `bus` is for the tests, which run the real
    daemon on a private bus; the app always uses the system bus."""

    def __init__(self, bus: Gio.DBusConnection | None = None) -> None:
        self.bus = bus or Gio.bus_get_sync(Gio.BusType.SYSTEM, None)

    def _call(self, method, variant=None, reply=None):
        return self.bus.call_sync(
            DEST, OBJ, DEST, method, variant, reply, Gio.DBusCallFlags.NONE, TIMEOUT_MS, None
        )

    def available(self) -> bool:
        try:
            self.status()
            return True
        except GLib.Error:
            return False

    def status(self) -> dict:
        return dict(self._call("GetStatus", None, GLib.VariantType("(a{sv})")).unpack()[0])

    def config(self) -> dict:
        """What is in effect. Staged values are in `pending`."""
        return self._call("GetConfig", None, GLib.VariantType("(a{ss})")).unpack()[0]

    def pending(self) -> dict:
        return self._call("GetPending", None, GLib.VariantType("(a{ss})")).unpack()[0]

    def set_pending(self, key: str, value: str) -> None:
        self._call("SetPending", GLib.Variant("(ss)", (key, str(value))))

    def apply(self) -> None:
        self._call("Apply")

    def revert(self) -> None:
        self._call("Revert")

    def confirm(self) -> None:
        self._call("Confirm")

    def list_vpns(self) -> list:
        """[(name, type, "yes"|"no" connected)] as NetworkManager knows them."""
        return self._call("ListVpns", None, GLib.VariantType("(a(sss))")).unpack()[0]

    def list_nodes(self) -> list:
        return self._call("ListNodes", None, GLib.VariantType("(aa{ss})")).unpack()[0]

    def write_node(self, node: dict) -> None:
        self._call("WriteNode", GLib.Variant("(a{ss})", (node,)))

    def delete_node(self, name: str) -> None:
        self._call("DeleteNode", GLib.Variant("(s)", (name,)))

    def list_split(self) -> list:
        """ "Only its networks" per remembered connection: [{vpn, split "1"|"0",
        subnets, domains}]; subnets and domains are the ones named by hand."""
        return self._call("ListSplit", None, GLib.VariantType("(aa{ss})")).unpack()[0]

    def write_split(self, entry: dict) -> None:
        """One connection's "Only its networks": vpn (required), split "1"/"0",
        subnets, domains ("" = the connection's own). Keys left out keep their
        value. In effect at once, not staged; refused on a locked computer."""
        self._call("WriteSplit", GLib.Variant("(a{ss})", ({k: str(v) for k, v in entry.items()},)))

    def arm(self, vpn: str = "") -> None:
        """Arm("") turns the switch on as it is set up. Arm(<connection>) picks
        that connection and turns it on: a complete action, not a staged one.
        On a Kiwi network that is "your own VPN" (mode own)."""
        self._call("Arm", GLib.Variant("(s)", (vpn,)))

    def set_mode(self, mode: str) -> None:
        """A Kiwi network's mode: full, network, own or off."""
        self._call("SetMode", GLib.Variant("(s)", (mode,)))

    def disarm(self) -> None:
        """Off. On a Kiwi network the daemon makes this the mode `off`."""
        self._call("Disarm")

    def watch_name(self, appeared, vanished) -> int:
        """Call back when the daemon starts answering on the bus and when it
        goes away — it says nothing itself when it stops (an update restarts
        it). Also called once at once with whichever is true now."""
        return Gio.bus_watch_name_on_connection(
            self.bus, DEST, Gio.BusNameWatcherFlags.NONE,
            lambda *_a: appeared(), lambda *_a: vanished(),
        )

    def unwatch_name(self, watch_id: int) -> None:
        Gio.bus_unwatch_name(watch_id)

    def watch(self, callback) -> int:
        """Call back (on the main loop) whenever the daemon says it changed."""
        return self.bus.signal_subscribe(
            DEST, DEST, "Changed", OBJ, None, Gio.DBusSignalFlags.NONE, lambda *_a: callback()
        )
