# The settings app

Kiwi Kill Switch is the window of the kill switch. In it you pick what the
kill switch protects, see whether it protects you right now, and change its
settings. It only asks the daemon, over the D-Bus system bus; the daemon
checks every request and changes the firewall. Open it from the app grid
("Kiwi Kill Switch"), from Quick Settings (Kill Switch, "Settings…"), or with
the command `kiwi-killswitch-settings`.

The app is built on the kit of
[kiwi-template](https://github.com/derlocke-ng/kiwi-template) and follows its
UI rules, so it looks and behaves like the other Kiwi apps. The kit is the
folder `src/kiwi_killswitch/kit`, copied unchanged from a kiwi-template
release: `tools/kit-check.sh` checks that it is, and `tools/kit-update.sh`
brings a newer release.

## The front page

At the top, a card answers the one question a kill switch has: are you
protected. It says it in one word and one colour: green "Protected", red
"NOT PROTECTED", amber "Blocking everything" or "DNS only — not a kill
switch", grey "Not protecting" or "Only the network". The switch on the card
turns the kill switch on and off.

When the daemon does not answer, for example while an update restarts it,
the card says "Daemon unavailable", the title bar says the state is unknown,
and nothing can be switched or applied until it is back. The window picks it
up again by itself.

Below it, the list "Protected Connection" has one entry per choice, the one in
force ticked. Ticking another entry switches to it at once, as in Quick
Settings:

| Entry | What ticking it does |
|---|---|
| "home (Kiwi network)" | Only on a computer in a Kiwi network: the network's connection with the network's settings, mode `full`. Under it, the switch "Only the network" chooses mode `network` (when the network offers both modes), and "Settings from home" shows what the network's file decides (read only). |
| one of your VPN connections | Protects that connection with your own settings (mode `own` on a Kiwi network). The label on the right says PROTECTING, CONNECTED or OFF. The row opens to "Only its networks" (see below). |
| "No VPN (a trusted node only)" | Shown when you have a trusted kiwi-node. Only the node protects you, on its network; anywhere else everything is blocked. It takes effect through Apply: when other changes are staged, the app asks first whether to apply them too. |
| Off | Turns the kill switch off. |

You connect and disconnect your own VPN connections in GNOME Settings; the
kill switch never does. On a computer the network locks, the list shows only
the network's entry, marked "Set by your network", and nothing can be changed,
except the switch "Only the network" when the network leaves that to you.
After root's `--panic` has set the network's file aside, the switch on the
status card turns the network's protection back on.
See [On a Kiwi network](network.md) for the modes.

Without admin rights, the app shows the status card and the network's entry on
a computer that its network locks, and "For administrators only" on any other.

Each of your own connections opens to the switch **Only its networks**, for a
VPN that carries only some networks, such as a work VPN. With it on, that
connection's networks go only through it, its DNS domains go to its resolver,
and everything else goes out directly: not a kill switch, and the card says
so. Below the switch, "Its Networks" and "Its Domains" name them by hand;
left empty, the kill switch reads them from the connection, and "In Effect
Now" shows what it uses. The switch and the two fields take effect at once,
not staged. While the network's entry is ticked, the switch is kept but not
used, and says so.

A bar under the header shows a problem that needs you: Paranoid hardening that
waits for you to confirm it (with a Confirm button), another tunnel that
cannot reach its server while the kill switch is on, or a network file that
could not be used.

## Settings and where they apply

The settings are on pages behind the front page, in two groups:

- **Settings for Your Own VPNs**: DNS, Mode and Trusted Node, kiwi-nodes. They
  are used when one of your own connections is ticked.
- **Settings for Every Connection**: Reachable While Armed, Hardening,
  Advanced. They are used with every entry but Off.

[Settings](settings.md) lists every setting with its row, its default and
what it does. When a setting does nothing with the entry ticked now, a line
at the top of its group says so and why, for example "Stored: every name
goes to home's resolvers now" while the network is ticked. The app follows
the table [Which setting applies where](network.md#which-setting-applies-where).

## Staged changes

A changed setting does not take effect at once. It is staged: its row is
marked "Staged — not applied yet", and a bar at the bottom of the window says
how many changes are staged. Apply puts all of them in effect in one step;
Discard forgets them. Advanced, "Apply Changes Immediately", turns staging
off.

## Preferences, Help and About

The gear opens Preferences, the same in every Kiwi app: the app's icon and
its style, and the window size with a Reset button. The menu has Help (this
documentation) and About. The window remembers its size. Both are kept in
`~/.config/kiwi-killswitch/` (`settings.json`, `window.json`); the kill
switch's own settings stay with the daemon, in `/etc/kiwi-killswitch/`.

## Where it is installed

`./install.sh install`, without sudo, installs the app with the Quick Settings
toggle:

| Path | What |
|---|---|
| `~/.local/lib/kiwi-killswitch/` | the app, a Python package (`src/kiwi_killswitch` in the repository) |
| `~/.local/bin/kiwi-killswitch-settings` | the command that starts it |
| `~/.local/share/applications/eu.kiwinetwork.KiwiKillSwitch.desktop` | the entry in the app grid |
| `~/.local/share/icons/hicolor/scalable/apps/eu.kiwinetwork.KiwiKillSwitch.svg` | the icon; an update keeps one you chose in Preferences |

`./install.sh uninstall` removes them and keeps `~/.config/kiwi-killswitch/`;
`./install.sh uninstall --purge` removes that too, except pictures you put in
its `icons` folder.

## Tests

`tests/run.sh gui` builds the real window for every state the daemon can
report, and changes every setting through its row in the app against the real
daemon, in a throwaway namespace. It runs on a headless display of its own and
touches nothing of your desktop. `tests/gui_shots.py` takes pictures of every
page in light and dark, to look at.
