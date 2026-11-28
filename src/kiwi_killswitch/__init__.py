"""kiwi-killswitch's settings app: the window beside the root daemon.

The daemon (daemon/kiwi-killswitchd) does all the work and owns the firewall;
this package only asks it, over the D-Bus system bus. core/ talks to the daemon
and works out what to show, without GTK; ui/ is the window, built on the kit
(kit/, copied unchanged from kiwi-template).
"""

from pathlib import Path

from .kit import AppInfo

__version__ = "0.3.0"
APP = "kiwi-killswitch"
# The GTK application's id. The desktop entry and the icon are named after it,
# which is how GNOME on Wayland connects the window to its entry.
APP_ID = "eu.kiwinetwork.KiwiKillSwitch"
NAME = "Kiwi Kill Switch"
HOMEPAGE = "https://github.com/derlocke-ng/kiwi-killswitch"

# install.sh puts data/ next to the package; in a checkout it is two levels up.
_HERE = Path(__file__).resolve().parent
_DATA = next(
    (d for d in (_HERE.parent / "data", _HERE.parent.parent / "data") if d.is_dir()), _HERE
)

INFO = AppInfo(
    app=APP,
    app_id=APP_ID,
    name=NAME,
    version=__version__,
    description="Fail-closed VPN kill switch: one VPN, no leaks, no password prompts",
    homepage=HOMEPAGE,
    docs=f"{HOMEPAGE}/blob/main/docs/app.md",
    glyph="killswitch",
    stock_icon=_DATA / "kiwi-killswitch.svg",
    # a single form, not a list (ui-rules 7)
    default_size=(620, 840),
)
