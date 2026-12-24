// Stand-ins for the four GNOME Shell modules extension.js imports — just
// enough for the real extension to run under plain gjs (tests/run.sh ext).
// lab.py copies extension.js next to this file and points every
// resource:///org/gnome/shell/... import here, so one module serves as
// Main, QuickSettings, PopupMenu and the Extension base alike.
import GObject from 'gi://GObject';

// ---- ui/main.js ----
export const added = [];
export const notifications = [];
export const panel = {statusArea: {quickSettings: {addExternalIndicator: i => added.push(i)}}};
export function notify(title, body) {
    notifications.push(`${title}: ${body}`);
}

// ---- extensions/extension.js ----
export function gettext(s) {
    return s;
}
export class Extension {}

// ---- ui/popupMenu.js ----
export const Ornament = {NONE: 0, DOT: 1};

class Item {
    constructor(label) {
        this.label = label;
        this.sensitive = true;
        this.ornament = Ornament.NONE;
        this._handlers = [];
    }

    connect(signal, cb) {
        if (signal === 'activate')
            this._handlers.push(cb);
    }

    activate() {
        this._handlers.forEach(cb => cb());
    }

    setOrnament(o) {
        this.ornament = o;
    }

    setSensitive(b) {
        this.sensitive = b;
    }
}

export class PopupMenuItem extends Item {}

export class PopupSeparatorMenuItem extends Item {
    constructor(text = '') {
        super(text ? `— ${text}` : '—');
    }
}

// Labels are plain strings here. What a real one would do with markup shows in
// a picture only; the smoke test looks at what was asked for.
export const markups = [];
Object.defineProperty(String.prototype, 'clutter_text', {
    get: () => ({set_markup: m => markups.push(m)}),
});

export class PopupSwitchMenuItem extends Item {
    constructor(label, active) {
        super(label);
        this.state = Boolean(active);
        this._toggled = [];
    }

    connect(signal, cb) {
        if (signal === 'toggled')
            this._toggled.push(cb);
        else
            super.connect(signal, cb);
    }

    setToggleState(on) {
        this.state = Boolean(on);
    }

    toggle() {          // what a click does
        this.state = !this.state;
        this._toggled.forEach(cb => cb(this, this.state));
    }
}

export class PopupMenuSection {
    constructor() {
        this.items = [];
    }

    addMenuItem(i) {
        this.items.push(i);
    }

    removeAll() {
        this.items = [];
    }
}

// ---- ui/quickSettings.js ----
class Menu {
    constructor() {
        this.header = null;
        this.items = [];
        this._open = [];
    }

    connect(signal, cb) {
        if (signal === 'open-state-changed')
            this._open.push(cb);
    }

    open() {            // what opening the menu does
        this._open.forEach(cb => cb(this, true));
    }

    setHeader(icon, title, subtitle = '') {
        this.header = {icon, title, subtitle};
    }

    addMenuItem(i) {
        this.items.push(i);
    }

    addAction(label, cb) {
        const i = new Item(label);
        i.connect('activate', cb);
        this.items.push(i);
        return i;
    }
}

const str = name => GObject.ParamSpec.string(name, '', '', GObject.ParamFlags.READWRITE, '');
const bool = (name, dflt) => GObject.ParamSpec.boolean(name, '', '', GObject.ParamFlags.READWRITE, dflt);

export const QuickMenuToggle = GObject.registerClass({
    Properties: {
        'title': str('title'), 'subtitle': str('subtitle'), 'icon-name': str('icon-name'),
        'checked': bool('checked', false), 'toggle-mode': bool('toggle-mode', false),
        'reactive': bool('reactive', true),
    },
    Signals: {'clicked': {}, 'destroy': {}},
}, class QuickMenuToggle extends GObject.Object {
    _init(params) {
        super._init(params);
        this.menu = new Menu();
    }

    destroy() {
        this.emit('destroy');
    }
});

const Icon = GObject.registerClass({
    Properties: {'icon-name': str('icon-name'), 'visible': bool('visible', false)},
}, class Icon extends GObject.Object {});

export const SystemIndicator = GObject.registerClass(
class SystemIndicator extends GObject.Object {
    _init() {
        super._init();
        this.quickSettingsItems = [];
    }

    _addIndicator() {
        return new Icon();
    }

    destroy() {}
});
