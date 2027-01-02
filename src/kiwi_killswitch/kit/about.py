"""About (ui-rules 4): the same dialog in every app, filled from AppInfo."""

from __future__ import annotations

from gi.repository import Adw, Gtk

from .info import AppInfo

# Every kit app's icon is drawn by kiwi-icons' kiwi_icon.py (kit/kiwi_icon.py):
# its credit, in every About.
ICON_CREDIT = "kiwi-icons https://github.com/derlocke-ng/kiwi-icons"


def show(info: AppInfo, parent) -> None:
    kw = dict(
        application_name=info.name,
        application_icon=info.app_id,
        version=info.version,
        comments=info.description,
        license_type=Gtk.License.GPL_3_0,
        website=info.homepage,
        issue_url=f"{info.homepage}/issues" if info.homepage else "",
    )
    if info.developer:
        kw["developer_name"] = info.developer
    # Adw.AboutDialog since libadwaita 1.5; before it, the window of the same name
    if hasattr(Adw, "AboutDialog"):
        dialog = Adw.AboutDialog(**kw)
    else:
        dialog = Adw.AboutWindow(transient_for=parent, **kw)
    dialog.add_credit_section("Icon", [ICON_CREDIT])
    dialog.add_link("Kiwi Network", "https://kiwi-network.eu")
    if hasattr(Adw, "AboutDialog"):
        dialog.present(parent)
    else:
        dialog.present()
