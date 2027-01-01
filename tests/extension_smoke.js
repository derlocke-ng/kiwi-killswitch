// The real Quick Settings extension, driven under plain gjs against the real
// daemon — run it through tests/run.sh ext, never by hand.
//
// lab.py starts the daemon on a private session bus and runs this with that
// bus as the "system" bus (DBUS_SYSTEM_BUS_ADDRESS), so every call the
// extension makes reaches the daemon under test and nothing on this machine.
// The GNOME Shell modules are the stand-ins in ext_stubs.js.
import GLib from 'gi://GLib';
import System from 'system';

const dir = System.programArgs[0];
const policyPath = GLib.getenv('LAB_NETWORK_JSON');
const Stubs = await import(`file://${dir}/ext_stubs.js`);
const {default: KiwiKillSwitchExtension} = await import(`file://${dir}/extension.js`);

let fails = 0;
function check(name, cond, detail = '') {
    print(`  ${cond ? 'ok  ' : 'FAIL'}  ${name}${!cond && detail ? `   [${detail}]` : ''}`);
    if (!cond)
        fails++;
}

function sleep(ms) {
    return new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
        resolve();
        return GLib.SOURCE_REMOVE;
    }));
}

async function until(cond, secs = 8) {
    const end = Date.now() + secs * 1000;
    while (Date.now() < end) {
        if (cond())
            return true;
        await sleep(100);
    }
    return cond();
}

function rewritePolicy(change) {
    const [, bytes] = GLib.file_get_contents(policyPath);
    const policy = JSON.parse(new TextDecoder().decode(bytes));
    change(policy);
    GLib.file_set_contents(policyPath, JSON.stringify(policy));   // whole, by rename
}

// No daemon on the bus at first: the toggle must not claim anything, and must
// come to life by itself when the service appears (lab.py starts it when it
// reads WAITING).
async function gone() {
    const ext = new KiwiKillSwitchExtension();
    ext.enable();
    const indicator = Stubs.added[0];
    const toggle = indicator.quickSettingsItems[0];
    const labels = () => JSON.stringify(toggle._vpns.items.map(i => i.label));
    await until(() => toggle.subtitle === 'Not running — state unknown');
    check('no service: says nobody can tell, not "off"',
        toggle.subtitle === 'Not running — state unknown'
        && toggle.iconName === 'dialog-question-symbolic', toggle.subtitle);
    check('...is not switched on, cannot be clicked, and stays visible in the panel',
        !toggle.checked && !toggle.reactive && indicator._indicator.visible);
    check('...and the menu offers nothing to pick',
        labels() === JSON.stringify(['The kill switch service is not running'])
        && toggle._vpns.items.every(i => !i.sensitive), labels());
    print('WAITING');
    await until(() => toggle.subtitle !== 'Not running — state unknown', 20);
    await until(() => labels().includes('own-wg'));
    check('the service appears: the real state, clickable again, without a refresh by hand',
        toggle.reactive && toggle.iconName !== 'dialog-question-symbolic'
        && labels().includes('own-wg'), `${toggle.subtitle} ${labels()}`);
    check('...and the panel icon follows the switch again',
        indicator._indicator.visible === toggle.checked);
    ext.disable();
}

// A person without admin rights (lab.py rights): the bus lets them make two
// calls. First on a computer whose network leaves them the choice, then with
// the choice taken back, then with no network at all.
async function limited() {
    const ext = new KiwiKillSwitchExtension();
    ext.enable();
    const indicator = Stubs.added[0];
    const toggle = indicator.quickSettingsItems[0];
    const items = () => toggle._vpns.items;
    const labels = () => JSON.stringify(items().map(i => i.label));
    const only = () => items().find(i => i.label === 'Only the network');
    const idle = () => !toggle._busy;
    await until(() => only());
    check('no admin rights: the network, its switch, and nothing of their own',
        labels() === JSON.stringify(['home2 (Kiwi network)', 'Only the network',
            'The rest is set by your network']), labels());
    check('...the switch is theirs, the rest is not', only().sensitive && !items()[0].sensitive);
    check('...the status is the real one', toggle.checked
        && toggle.subtitle === 'Blocking everything · set by your network', toggle.subtitle);
    only().toggle();
    await until(() => idle() && only()?.state === true && toggle.subtitle.startsWith('Only home2'));
    check('...on: only the network, the Internet direct',
        toggle.subtitle.startsWith('Only home2 — internet direct') && only().state === true, toggle.subtitle);
    only().toggle();
    await until(() => idle() && Stubs.notifications.length > 0 && only()?.state === true);
    check('...back at once: told to wait, and the switch says what is in force',
        Stubs.notifications.some(n => n.includes('a moment ago')) && only().state === true,
        JSON.stringify(Stubs.notifications));
    await sleep(2100);
    only().toggle();
    await until(() => idle() && only()?.state === false && toggle.subtitle.startsWith('Blocking'));
    check('...and off a little later: everything through it', only().state === false, toggle.subtitle);

    toggle.checked = false;
    toggle.emit('clicked');
    await until(() => toggle.checked);
    check('switching the kill switch off is for administrators, and it goes back on',
        toggle.checked && Stubs.notifications.some(n => n.includes('Only an administrator')),
        JSON.stringify(Stubs.notifications));

    // Auto-connect: only where the network's file names it
    const auto = () => items().find(i => i.label === 'Auto-connect');
    check('no Auto-connect while the network does not offer it', !auto());
    rewritePolicy(p => {
        p.auto_connect = true;
    });
    await until(() => auto());
    check('the network offers it: a second switch, on as the network set it',
        auto()?.state === true && auto().sensitive && labels() === JSON.stringify(['home2 (Kiwi network)',
            'Only the network', 'Auto-connect', 'The rest is set by your network']), labels());
    check('...with a line that says what it does',
        Stubs.markups.at(-1)?.startsWith('Auto-connect\n') && Stubs.markups.at(-1).includes('else VPN'),
        JSON.stringify(Stubs.markups));
    await sleep(2100);
    auto().toggle();
    await until(() => idle() && auto()?.state === false);
    await sleep(600);
    check('...off, by a person without admin rights: it stays off, nothing else changes',
        auto()?.state === false && only().state === false && toggle.checked
        && !Stubs.notifications.some(n => n.includes('AccessDenied') || n.includes('only administrators')),
        JSON.stringify(Stubs.notifications));
    rewritePolicy(p => {
        p.default = 'network';
    });
    await sleep(1500);
    check('...also when the network sends another file', auto()?.state === false, labels());
    rewritePolicy(p => {
        p.default = 'full';
    });

    rewritePolicy(p => {
        p.choice = false;
    });
    await until(() => only() && !only().sensitive);
    check('the network takes the choice back: shown, fixed, set by your network',
        !only().sensitive && labels().includes('"Set by your network"') && !auto(), labels());

    GLib.unlink(policyPath);
    await until(() => toggle.subtitle === 'For administrators only');
    check('no network: for administrators only, not "not running", and no icon in the panel',
        toggle.subtitle === 'For administrators only' && !toggle.checked && !toggle.reactive
        && !indicator._indicator.visible, toggle.subtitle);
    check('...and the menu says so', labels()
        === JSON.stringify(['Only administrators can use the kill switch here']), labels());
    ext.disable();
}

async function main() {
    const ext = new KiwiKillSwitchExtension();
    ext.enable();
    const toggle = Stubs.added[0].quickSettingsItems[0];
    const items = () => toggle._vpns.items;
    const labels = () => JSON.stringify(items().map(i => i.label));
    const DOT = Stubs.Ornament.DOT;
    const item = label => items().find(i => i.label === label);
    const only = () => item('Only the network');
    const idle = () => !toggle._busy;      // a daemon call has come back

    // locked to full
    await until(() => labels().includes('home (Kiwi network)') && items().length === 3);
    check('locked: the network is one entry, its switch fixed, set by your network',
        labels() === JSON.stringify(['home (Kiwi network)', 'Only the network',
            'Set by your network']), labels());
    check('...nothing can be picked, the network is the one marked, the switch off (full)',
        items().every(i => !i.sensitive) && items()[0].ornament === DOT && only().state === false);
    check('...the toggle is on, and says who decides', toggle.checked &&
        toggle.subtitle === 'Blocking everything · set by your network', toggle.subtitle);
    check('...with the warning icon while it blocks', toggle.iconName === 'dialog-warning-symbolic',
        toggle.iconName);

    toggle.checked = false;
    toggle.emit('clicked');
    await until(() => Stubs.notifications.length > 0 && toggle.checked);
    check('locked: switching it off is refused, and the reason is shown',
        Stubs.notifications.some(n => n.includes('set by your network home')),
        JSON.stringify(Stubs.notifications));
    check('...and the toggle goes back on', toggle.checked);

    rewritePolicy(p => {
        p.locked = false;
    });
    const one = JSON.stringify(['home (Kiwi network)', 'Only the network', 'own-wg', 'Off']);
    await until(() => labels() === one && items().every(i => i.sensitive));
    check('unlocked: one list as without a network — the network, your own connections, Off',
        labels() === one, labels());
    check('...no headings, no mode list, and the network\'s own connection is not in yours',
        !labels().includes('Your own') && !labels().includes('Everything')
        && !labels().includes('kiwi-home'));

    only().toggle();
    await until(() => idle() && toggle.subtitle === 'Only home — internet direct' && only()?.state === true);
    check('"Only the network" on: network mode, the Internet goes direct',
        toggle.subtitle === 'Only home — internet direct' && only().state === true, toggle.subtitle);
    check('...with the open padlock, never the closed one',
        toggle.iconName === 'changes-allow-symbolic', toggle.iconName);
    check('...and the network is still the one marked', items()[0].ornament === DOT);

    only().toggle();
    await until(() => idle() && only()?.state === false && toggle.iconName !== 'changes-allow-symbolic');
    check('"Only the network" off: everything through the VPN again (full)',
        only().state === false && toggle.iconName !== 'changes-allow-symbolic', toggle.subtitle);

    item('own-wg').activate();
    await until(() => idle() && item('own-wg')?.ornament === DOT);
    check('your own connection: picking it protects it with your own settings, as before',
        item('own-wg').ornament === DOT && items()[0].ornament !== DOT && toggle.checked, labels());
    const told = Stubs.notifications.length;
    check('...the network\'s switch goes, and your connection gets its own: Only its networks',
        labels() === JSON.stringify(['home (Kiwi network)', 'own-wg', 'Only its networks', 'Auto-connect', 'Off'])
        && item('Only its networks').state === false, labels());
    check('...and Auto-connect, off until you want it, with a line that says what it does',
        item('Auto-connect').state === false && Stubs.markups.at(-1).includes('Off at a trusted node, on elsewhere'),
        JSON.stringify(Stubs.markups));
    item('Auto-connect').toggle();
    await until(() => idle() && item('Auto-connect')?.state === true);
    await sleep(600);
    check('...switched on: it stays on', item('Auto-connect')?.state === true
        && Stubs.notifications.length === told, JSON.stringify(Stubs.notifications));
    item('Auto-connect').toggle();
    await until(() => idle() && item('Auto-connect')?.state === false);
    await sleep(600);
    check('...and off again', item('Auto-connect')?.state === false);

    item('Only its networks').toggle();
    await until(() => idle() && item('Only its networks')?.state === true
        && toggle.subtitle === 'Only own-wg’s networks — internet direct');
    check('Only its networks on: the Internet direct, said so, open padlock',
        toggle.subtitle === 'Only own-wg’s networks — internet direct'
        && toggle.iconName === 'changes-allow-symbolic', toggle.subtitle);
    item('Only its networks').toggle();
    await until(() => idle() && item('Only its networks')?.state === false
        && toggle.subtitle !== 'Switching…');
    check('...and off again: the kill switch for own-wg', toggle.iconName !== 'changes-allow-symbolic',
        toggle.subtitle);

    item('Off').activate();
    await until(() => idle() && toggle.subtitle === 'Off' && !toggle.checked);
    check('Off: the toggle is off', !toggle.checked && toggle.subtitle === 'Off'
        && item('Off').ornament === DOT, toggle.subtitle);

    items()[0].activate();
    await until(() => idle() && items()[0].ornament === DOT && toggle.checked && only());
    check('picking the network again: its default, with the switch back',
        items()[0].ornament === DOT && toggle.checked && only().state === false, labels());

    item('Off').activate();
    await until(() => idle() && !toggle.checked);
    rewritePolicy(p => {
        p.default = 'network';
    });
    await until(() => toggle._menuKey?.includes('"network"]'));
    toggle.menu.open();
    await sleep(500);
    items()[0].activate();
    await until(() => idle() && items()[0].ornament === DOT && only());
    check('from Off, a new default alone is enough: the network entry asks for it',
        only()?.state === true && toggle.subtitle === 'Only home — internet direct', toggle.subtitle);
    rewritePolicy(p => {
        p.default = 'full';
    });
    item('Off').activate();
    await until(() => idle() && !toggle.checked);
    toggle.checked = true;
    toggle.emit('clicked');
    await until(() => idle() && items()[0].ornament === DOT && toggle.checked);
    check('switching it on from off picks the network\'s default',
        items()[0].ornament === DOT && toggle.checked);

    GLib.unlink(policyPath);
    await until(() => !labels().includes('Kiwi network') && labels().includes('kiwi-home'));
    check('the network goes: your connection list exactly as without a network',
        labels().includes('own-wg') && labels().includes('kiwi-home')
        && !labels().includes('Kiwi network'), labels());

    ext.disable();
}

// A refused first file and nothing good before it: held (network_held). The
// menu and the toggle say so and name the way out; the switch is not sent to
// the daemon to be refused. Then a refused file that says it is not locked:
// everything works as on a computer of one's own.
async function held() {
    const ext = new KiwiKillSwitchExtension();
    ext.enable();
    const toggle = Stubs.added[0].quickSettingsItems[0];
    const items = () => toggle._vpns.items;
    const labels = () => JSON.stringify(items().map(i => i.label));
    await until(() => toggle.subtitle.endsWith(' · held by your network'));
    check('held: the toggle is on, keeps its word, and says who holds it',
        toggle.checked && toggle.subtitle === 'Blocking everything · held by your network', toggle.subtitle);
    check('...the menu says why and names the way out, nothing to pick',
        labels() === JSON.stringify(['Held until your network sends a good file',
            'To let this computer go, as root: kiwi-killswitch panic'])
        && items().every(i => !i.sensitive), labels());
    toggle.checked = false;
    toggle.emit('clicked');
    await until(() => Stubs.notifications.length > 0 && toggle.checked);
    check('held: switching it off is not sent, the way out is shown, the toggle is on again',
        toggle.checked && Stubs.notifications.some(n => n.includes('as root: kiwi-killswitch panic'))
        && !Stubs.notifications.some(n => n.includes('waits for a good file')),
        JSON.stringify(Stubs.notifications));
    GLib.file_set_contents(policyPath, JSON.stringify({version: 3, locked: false}));
    await until(() => !toggle.subtitle.includes('held') && labels().includes('own-wg'));
    check('held by a file that says it is not locked: your own list, the switch is yours',
        !toggle.subtitle.includes('held') && labels().includes('own-wg') && !toggle._held,
        `${toggle.subtitle} ${labels()}`);
    ext.disable();
}

// A top-level await, not a GLib.MainLoop: gjs keeps its own loop turning
// while the module awaits, and runs the extension's async D-Bus replies on it.
// A MainLoop.run() inside module evaluation never delivers them.
try {
    if (System.programArgs[1] === 'gone')
        await gone();
    else if (System.programArgs[1] === 'limited')
        await limited();
    else if (System.programArgs[1] === 'held')
        await held();
    else
        await main();
    print('END');
} catch (e) {
    check('the extension ran', false, `${e}\n${e.stack}`);
}
System.exit(fails ? 1 : 0);
