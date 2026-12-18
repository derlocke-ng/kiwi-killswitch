"""Adw.Application entry point: kiwi-killswitch-settings."""

from __future__ import annotations

import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from .. import APP_ID  # noqa: E402
from ..core.daemon import Daemon  # noqa: E402
from .window import Window  # noqa: E402


class App(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_startup(self) -> None:  # noqa: N802 - GObject naming
        Adw.Application.do_startup(self)
        # every window this app opens — the error window included — carries the
        # app's own icon (installed into hicolor under APP_ID by install.sh)
        Gtk.Window.set_default_icon_name(APP_ID)

    def do_activate(self) -> None:  # noqa: N802
        win = self.get_active_window()
        if not win:
            # No asking the daemon first: that blocked the window behind a
            # round trip, and a daemon that was merely restarting (an update)
            # ended the app with an error. The window says what it can reach
            # and picks the daemon up when it appears.
            try:
                daemon = Daemon()
            except Exception as e:  # noqa: BLE001 - no system bus at all
                dialog = Adw.AlertDialog(
                    heading="Kill switch daemon unavailable",
                    body=f"{e}\n\nStart it with:\nsudo systemctl enable --now kiwi-killswitchd",
                )
                dialog.add_response("close", "Close")
                tmp = Adw.ApplicationWindow(application=self)
                dialog.connect("response", lambda *_a: self.quit())
                dialog.present(tmp)
                return
            win = Window(daemon, application=self)
        win.present()


def main(argv: list[str] | None = None) -> int:
    # the command's name, as before the package: in --help, and the window
    # class an X11 session matches to the launcher
    GLib.set_prgname("kiwi-killswitch-settings")
    argv = list(argv if argv is not None else sys.argv)
    return App().run(["kiwi-killswitch-settings", *argv[1:]])
