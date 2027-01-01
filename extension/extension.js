import GObject from 'gi://GObject';
import GLib from 'gi://GLib';
import Gio from 'gi://Gio';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as QuickSettings from 'resource:///org/gnome/shell/ui/quickSettings.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import {Extension, gettext as _} from 'resource:///org/gnome/shell/extensions/extension.js';

const DEST = 'eu.kiwinetwork.KillSwitch';
const OBJ = '/eu/kiwinetwork/KillSwitch';

// What a person without admin rights calls instead (see call).
const FOR_EVERYONE = {SetMode: 'ChooseMode', SetAutoConnect: 'ChooseAutoConnect'};

// The one way out of a hold (network_held), as the settings app says it. A
// function: gettext needs the extension loaded, not just this module.
const heldOut = () => _('To let this computer go, as root: kiwi-killswitch panic');

// Talk to kiwi-killswitchd over the system bus. Passwordless via its bus
// policy, so there is no pkexec and no authentication dialog. The policy lets
// administrators make every call. Everyone else may make three, which answer
// only on a computer its network manages: GetNetworkStatus, ChooseMode and
// ChooseAutoConnect.
// This extension
// is an unprivileged process and never touches the firewall itself — it only
// asks the daemon, which is the whole reason for the split.
//
// Every call is ASYNCHRONOUS. This code runs inside gnome-shell, i.e. inside
// the compositor: a synchronous round trip freezes the entire desktop —
// pointer, animations, everything — for as long as the daemon takes to
// answer, and the daemon answers from the same loop that runs nft and nmcli.
function call(method, params, replyType, cancellable) {
    return new Promise((resolve, reject) => {
        Gio.DBus.system.call(DEST, OBJ, DEST, method, params, replyType,
            Gio.DBusCallFlags.NONE, 15000, cancellable, (conn, res) => {
                try {
                    resolve(conn.call_finish(res));
                } catch (e) {
                    reject(e);
                }
            });
    });
}

function cancelled(e) {
    return e instanceof GLib.Error &&
        e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED);
}

// No admin rights: the bus did not pass the call on.
function denied(e) {
    return e instanceof GLib.Error &&
        e.matches(Gio.dbus_error_quark(), Gio.DBusError.ACCESS_DENIED);
}

// The daemon answered, and its answer was no.
function refused(e) {
    return e instanceof GLib.Error &&
        Gio.DBusError.get_remote_error(e) === `${DEST}.Error`;
}

// The daemon's reason for refusing, without the D-Bus error name in front.
// (strip_remote_error works in place and returns a boolean, not the text.)
function reason(e) {
    if (!(e instanceof GLib.Error))
        return String(e);
    Gio.DBusError.strip_remote_error(e);
    return e.message.replace(/^GDBus\.Error:\S+\s+/, '');
}

// For a daemon that predates the `state` field — the two halves of this app
// are installed separately, so a new toggle can meet an old daemon.
function legacyState(st) {
    if (!st.armed)
        return 'off';
    if (!st.enforcing)
        return 'unprotected';
    if (st.mode === 'node')
        return 'dns-only';
    return st.exit_iface ? 'protected' : 'blocking';
}

const KillSwitchToggle = GObject.registerClass({
    Properties: {
        // whether the panel shows the icon: while it is on, and while nobody
        // can say whether it is (the service is not running)
        'in-panel': GObject.ParamSpec.boolean('in-panel', '', '',
            GObject.ParamFlags.READWRITE, false),
    },
}, class KillSwitchToggle extends QuickSettings.QuickMenuToggle {
    _init() {
        super._init({
            title: _('Kill Switch'),
            iconName: 'changes-allow-symbolic',
            toggleMode: true,
        });

        this._busy = false;
        this._warned = false;
        this._gone = false;
        // no admin rights: found out by the first refusal and remembered,
        // because the bus writes every refusal to the journal
        this._limited = false;
        this._held = false;     // a refused first file holds it (network_held)
        this._serial = 0;
        this._menuKey = null;
        this._cancellable = new Gio.Cancellable();

        this.menu.setHeader('network-vpn-symbolic', _('Kiwi Kill Switch'));
        this._vpns = new PopupMenu.PopupMenuSection();
        this.menu.addMenuItem(this._vpns);
        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
        this.menu.addAction(_('Settings…'), () => this._openSettings());

        this.connect('clicked', () => this._onClicked());
        this.connect('destroy', () => this._onDestroy());
        // The daemon signals changes to what it enforces, not to your list of
        // connections (one added in GNOME Settings while off said nothing),
        // so the list is read again whenever the menu opens.
        this.menu.connect('open-state-changed', (_m, open) => {
            if (open)
                this._refresh();
        });

        // live updates: the daemon emits Changed when its answer changes
        this._sigId = Gio.DBus.system.signal_subscribe(
            DEST, DEST, 'Changed', OBJ, null, Gio.DBusSignalFlags.NONE,
            () => this._refresh());

        // ...and it says nothing at all when it stops or comes back — an
        // update restarts it, a crash ends it. Watching the name is what keeps
        // the toggle from showing a state nobody is enforcing any more. The
        // watch also reports the name's presence once right away, which is the
        // first refresh.
        this._watchId = Gio.bus_watch_name(Gio.BusType.SYSTEM, DEST,
            Gio.BusNameWatcherFlags.NONE,
            () => {
                this._limited = false;  // a new daemon, maybe a new bus policy
                this._refresh();
            }, () => this._refresh());
    }

    // Rebuilding the section under an open menu resets hover and focus, so
    // only do it when what it would show is different.
    _same(key) {
        key = JSON.stringify(key);
        if (key === this._menuKey)
            return true;
        this._menuKey = key;
        return false;
    }

    // On a Kiwi network the menu is still ONE list of things to protect, as
    // without a network: the network itself first ("home (Kiwi network)"),
    // then your own connections, then Off. When the network is the pick, one
    // switch under it says how much of it: "Only the network" off is `full`
    // (everything through it), on is `network`. Picking one of your own
    // connections protects it with your own settings (`own`), as before.
    // Locked: only the network's entry, its switch fixed as the file says —
    // or free, where the network leaves that to the person (network_choice).
    // A second switch, where the network offers it and leaves it to the
    // person: "Auto-connect", whether its gateway stands in for the VPN on its LAN.
    _buildModeList(st, vpns) {
        const modes = String(st.network_modes || '').split(' ').filter(m => m);
        const locked = Boolean(st.network_locked);
        const choice = !locked || Boolean(st.network_choice);
        const mode = String(st.network_mode || '');
        const auto = choice ? String(st.network_auto_default || '') : '';
        const autoOn = (st.network_auto_connect || auto) === 'on';
        const own = locked ? [] : vpns.filter(([name]) => name !== st.network_vpn);
        // network_default is in the key: from Off, picking the network means
        // its default, and a new default with nothing else changed left the
        // entry asking for the old one
        if (this._same(['net', st.network, modes, mode, locked, choice, own, st.vpn, st.split,
            st.network_default, auto, autoOn, st.auto_connect]))
            return;
        this.menu.setHeader('network-vpn-symbolic', _('Kiwi Kill Switch'), '');
        this._vpns.removeAll();
        const pick = (label, method, arg, on) => {
            const item = new PopupMenu.PopupMenuItem(label);
            item.connect('activate', () => this._act(method,
                new GLib.Variant('(s)', [arg])));
            item.setOrnament(on ? PopupMenu.Ornament.DOT : PopupMenu.Ornament.NONE);
            item.setSensitive(!locked);
            this._vpns.addMenuItem(item);
            return item;
        };

        // the network: which of its modes "picking it" means — the one in
        // force, else its default, else whichever of the two it offers
        const usable = ['full', 'network'].filter(m => modes.includes(m));
        const onNet = mode === 'full' || mode === 'network';
        const target = onNet ? mode
            : usable.includes(st.network_default) ? st.network_default : usable[0];
        const net = pick(_('%s (Kiwi network)').replace('%s', st.network),
            'SetMode', target || 'full', onNet);
        if (!target)
            net.setSensitive(false);
        if (onNet && usable.length === 2) {
            const only = new PopupMenu.PopupSwitchMenuItem(_('Only the network'),
                mode === 'network');
            only.connect('toggled', (_item, on) => this._act('SetMode',
                new GLib.Variant('(s)', [on ? 'network' : 'full'])));
            only.setSensitive(choice);
            this._vpns.addMenuItem(only);
        }
        if (onNet && auto)
            this._addAutoSwitch(autoOn, _('Local gateway if there is one, else VPN'));
        if (locked) {
            const note = new PopupMenu.PopupMenuItem(onNet && choice && (usable.length === 2 || auto)
                ? _('The rest is set by your network') : _('Set by your network'));
            note.setSensitive(false);
            this._vpns.addMenuItem(note);
            return;
        }
        for (const [name, _type, active] of own) {
            const on = mode === 'own' && st.vpn === name;
            pick(active === 'yes' ? `${name}  ✓` : name, 'Arm', name, on);
            if (on)
                this._addOwnSwitches(name, Boolean(st.split), st.auto_connect);
        }
        pick(_('Off'), 'SetMode', 'off', mode === 'off');
    }

    // On a Kiwi network its agent does it, for your own VPN the daemon. The
    // name alone does not say which way "on" is, so the line under it does.
    _addAutoSwitch(on, line) {
        const item = new PopupMenu.PopupSwitchMenuItem(_('Auto-connect'), on);
        item.label.clutter_text.set_markup(`${_('Auto-connect')}\n<span size="smaller" alpha="65%">${line}</span>`);
        item.connect('toggled', (_item, state) => this._act('SetAutoConnect',
            new GLib.Variant('(b)', [state])));
        this._vpns.addMenuItem(item);
    }

    // The switches under the connection you picked. Auto-connect goes with
    // everything through it: with "Only its networks" there is no node that
    // stands in for it. (Undefined: a daemon that does not have it.)
    _addOwnSwitches(name, split, auto) {
        this._addSplitSwitch(name, split);
        if (!split && auto !== undefined)
            this._addAutoSwitch(Boolean(auto), _('Off at a trusted node, on elsewhere'));
    }

    // "Only its networks" under the connection you picked: its networks
    // through it, the Internet direct, its domains to its resolver. Your
    // connection itself is not changed; the daemon only reads what it routes.
    _addSplitSwitch(name, on) {
        const only = new PopupMenu.PopupSwitchMenuItem(_('Only its networks'), on);
        only.connect('toggled', (_item, state) => this._act('WriteSplit',
            new GLib.Variant('(a{ss})', [{vpn: name, split: state ? '1' : '0'}])));
        this._vpns.addMenuItem(only);
    }

    _buildVpnList(vpns, current, split = false, auto = undefined) {
        if (this._same([vpns, current, split, auto]))
            return;
        this.menu.setHeader('network-vpn-symbolic', _('Kiwi Kill Switch'), '');
        this._vpns.removeAll();
        if (vpns.length === 0) {
            const item = new PopupMenu.PopupMenuItem(_('No VPN connections'));
            item.setSensitive(false);
            this._vpns.addMenuItem(item);
            return;
        }
        for (const [name, _type, active] of vpns) {
            const label = active === 'yes' ? `${name}  ✓` : name;
            const item = new PopupMenu.PopupMenuItem(label);
            // Arm(vpn) both selects and enforces, so picking one here is a
            // complete action rather than a staged one — staging belongs in
            // the settings app, where you can review a batch before applying.
            item.connect('activate', () => this._act('Arm',
                new GLib.Variant('(s)', [name])));
            item.setOrnament(name === current
                ? PopupMenu.Ornament.DOT : PopupMenu.Ornament.NONE);
            this._vpns.addMenuItem(item);
            if (name === current)
                this._addOwnSwitches(name, split, auto);
        }
    }

    // The service is not answering: it was stopped, is restarting (an update
    // does that) or crashed. What the firewall does meanwhile is whatever it
    // last loaded — so say that nobody can tell, and offer nothing to pick.
    _buildGone() {
        if (this._same(['gone']))
            return;
        this.menu.setHeader('network-vpn-symbolic', _('Kiwi Kill Switch'), '');
        this._vpns.removeAll();
        const item = new PopupMenu.PopupMenuItem(_('The kill switch service is not running'));
        item.setSensitive(false);
        this._vpns.addMenuItem(item);
    }

    // A refused first file holds this computer (network_held): nothing to pick,
    // the daemon refuses every change until a good file comes. Same words as
    // the settings app's status card.
    _buildHeld() {
        if (this._same(['held']))
            return;
        this.menu.setHeader('network-vpn-symbolic', _('Kiwi Kill Switch'), '');
        this._vpns.removeAll();
        for (const line of [_('Held until your network sends a good file'), heldOut()]) {
            const item = new PopupMenu.PopupMenuItem(line);
            item.setSensitive(false);
            this._vpns.addMenuItem(item);
        }
    }

    // No admin rights, and no network that lets everyone see the status.
    _buildAdminsOnly() {
        if (this._same(['admins']))
            return;
        this.menu.setHeader('network-vpn-symbolic', _('Kiwi Kill Switch'), '');
        this._vpns.removeAll();
        const item = new PopupMenu.PopupMenuItem(_('Only administrators can use the kill switch here'));
        item.setSensitive(false);
        this._vpns.addMenuItem(item);
    }

    _openSettings() {
        try {
            Gio.Subprocess.new(['kiwi-killswitch-settings'], Gio.SubprocessFlags.NONE);
        } catch (e) {
            Main.notify(_('Kiwi Kill Switch'), _('Settings app is not installed.'));
        }
    }

    _onClicked() {
        if (this._held) {
            // the daemon would refuse it; the switch goes back, with the way out
            Main.notify(_('Kiwi Kill Switch'),
                `${_('Held until your network sends a good file.')} ${heldOut()}`);
            this._refresh();
            return;
        }
        if (this._limited) {
            // turning it on or off is for administrators; the switch goes back
            Main.notify(_('Kiwi Kill Switch'), _('Only an administrator can turn this on or off.'));
            this._refresh();
            return;
        }
        this._act(this.checked ? 'Arm' : 'Disarm',
            this.checked ? new GLib.Variant('(s)', ['']) : null);
    }

    async _act(method, params = null) {
        if (this._busy)
            return;
        this._busy = true;
        this.reactive = false;
        this.subtitle = method === 'Disarm' ? _('Turning off…')
            : method === 'Arm' ? _('Arming…') : _('Switching…');
        try {
            await call(this._limited ? FOR_EVERYONE[method] ?? method : method,
                params, null, this._cancellable);
        } catch (e) {
            if (cancelled(e))
                return;
            // The switch flipped itself, the daemon did not: build it again
            this._menuKey = null;
            // e.g. "set by your network home: this computer stays on full"
            Main.notify(_('Kiwi Kill Switch'), reason(e));
        }
        if (this._gone)
            return;
        this._busy = false;
        this.reactive = true;
        this._refresh();
    }

    async _refresh() {
        // Signals can arrive faster than answers. Only the newest request may
        // paint, or an old reply could overwrite a newer state.
        const serial = ++this._serial;
        let st = null;
        let vpns = [];
        let admins = false;
        try {
            const r = await this._status();
            const dict = r.deepUnpack()[0];
            st = {};
            for (const k in dict)
                st[k] = dict[k].deepUnpack();
            // your own connections, unless a network locks this computer
            if (!this._limited && !st.network_held && (!st.network || !st.network_locked)) {
                const v = await call('ListVpns', null,
                    new GLib.VariantType('(a(sss))'), this._cancellable);
                vpns = v.deepUnpack()[0];
            }
        } catch (e) {
            if (cancelled(e))
                return;
            admins = this._limited && (denied(e) || refused(e));
        }
        if (this._gone || serial !== this._serial)
            return;
        this._render(st, vpns, admins);
    }

    // Everything for an administrator; what the network lets everyone see for
    // anyone else, or an error when there is nothing they may see.
    async _status() {
        const type = new GLib.VariantType('(a{sv})');
        if (!this._limited) {
            try {
                return await call('GetStatus', null, type, this._cancellable);
            } catch (e) {
                if (!denied(e))
                    throw e;
                this._limited = true;
            }
        }
        return call('GetNetworkStatus', null, type, this._cancellable);
    }

    _render(st, vpns, admins = false) {
        if (st === null && admins) {
            // It said "Not running — state unknown" to them, with an icon in
            // the panel for good.
            this.checked = false;
            this.reactive = false;
            this.in_panel = false;
            this.iconName = 'dialog-information-symbolic';
            this.subtitle = _('For administrators only');
            this._buildAdminsOnly();
            return;
        }
        if (st === null) {
            // Not "off": the rules it last loaded may well still be blocking.
            // Not clickable either: there is nobody to ask.
            this.checked = false;
            this.reactive = false;
            this.in_panel = true;
            this.iconName = 'dialog-question-symbolic';
            this.subtitle = _('Not running — state unknown');
            this._buildGone();
            return;
        }
        const state = st.state ?? legacyState(st);
        this._held = Boolean(st.network_held);
        if (!this._busy) {
            this.checked = state !== 'off';
            this.reactive = true;
        }
        this.in_panel = state !== 'off';
        if (this._held)
            this._buildHeld();
        else if (st.network)
            this._buildModeList(st, vpns);
        else
            this._buildVpnList(vpns, st.vpn || '', Boolean(st.split), st.auto_connect);

        let sub;
        switch (state) {
        case 'off':
            this.iconName = 'changes-allow-symbolic';
            this.subtitle = st.network && st.network_locked
                ? _('Off · set by your network') : _('Off');
            this._warned = false;
            return;
        case 'unprotected':
            // Armed but no ruleset loaded: the dangerous state, because it
            // looks protected while traffic is unfiltered. Say so loudly —
            // silence here is how a leak goes unnoticed.
            this.iconName = 'dialog-error-symbolic';
            this.subtitle = _('NOT PROTECTED');
            if (!this._warned) {
                this._warned = true;
                Main.notify(_('Kiwi Kill Switch'),
                    _('Armed, but no firewall is loaded — your traffic is NOT protected. Check: journalctl -u kiwi-killswitchd'));
            }
            return;
        case 'blocking':
            this.iconName = 'dialog-warning-symbolic';
            sub = _('Blocking everything');
            break;
        case 'dns-only':
            // Node mode, and a network's `network` mode, leave the internet
            // open: never the closed padlock, never a word that reads as
            // "safe".
            this.iconName = 'changes-allow-symbolic';
            if (st.network_mode === 'network')
                sub = _('Only %s — internet direct').replace('%s', st.network);
            else if (st.mode === 'split' && st.split_route === 'everything')
                // the switch is on, but the connection is still the default
                // route: everything goes through it, and direct if it drops
                sub = _('%s carries everything — no kill switch').replace('%s', st.vpn);
            else if (st.mode === 'split' && st.split_route)
                // its networks through it (or blocked until it is up), the
                // Internet direct either way
                sub = _('Only %s’s networks — internet direct').replace('%s', st.vpn);
            else if (st.mode === 'split')    // a daemon that does not say which
                sub = _('Only %s’s networks').replace('%s', st.vpn);
            else
                sub = _('DNS only — not protected');
            break;
        default:
            this.iconName = 'changes-prevent-symbolic';
            sub = st.detail || _('Protected');
        }
        this._warned = false;
        if (this._held)
            sub += _(' · held by your network');
        else if (st.network && st.network_locked)
            sub += _(' · set by your network');
        else if (st.pending && Number(st.pending) > 0)
            sub += _(' · unapplied changes');
        this.subtitle = sub;
    }

    _onDestroy() {
        this._gone = true;
        this._cancellable.cancel();
        if (this._sigId) {
            Gio.DBus.system.signal_unsubscribe(this._sigId);
            this._sigId = 0;
        }
        if (this._watchId) {
            Gio.bus_unwatch_name(this._watchId);
            this._watchId = 0;
        }
    }
});

const Indicator = GObject.registerClass(
class Indicator extends QuickSettings.SystemIndicator {
    _init() {
        super._init();
        this._indicator = this._addIndicator();
        this._indicator.icon_name = 'changes-allow-symbolic';
        this._toggle = new KillSwitchToggle();
        this._toggle.bind_property('in-panel', this._indicator, 'visible',
            GObject.BindingFlags.SYNC_CREATE);
        this._toggle.bind_property('icon-name', this._indicator, 'icon-name',
            GObject.BindingFlags.SYNC_CREATE);
        this.quickSettingsItems.push(this._toggle);
    }
});

export default class KiwiKillSwitchExtension extends Extension {
    enable() {
        this._indicator = new Indicator();
        Main.panel.statusArea.quickSettings.addExternalIndicator(this._indicator);
    }

    disable() {
        this._indicator.quickSettingsItems.forEach(i => i.destroy());
        this._indicator.destroy();
        this._indicator = null;
    }
}
