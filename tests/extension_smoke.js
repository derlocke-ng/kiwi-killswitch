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

async function main() {
    const ext = new KiwiKillSwitchExtension();
    ext.enable();
    const toggle = Stubs.added[0].quickSettingsItems[0];
    const items = () => toggle._vpns.items;
    const labels = () => JSON.stringify(items().map(i => i.label));

    await until(() => toggle.menu.header?.subtitle === 'home' && items().length === 4);
    check('a network: the menu is headed with its name', toggle.menu.header?.subtitle === 'home',
        JSON.stringify(toggle.menu.header));
    check('...and offers exactly the modes it allows',
        labels() === JSON.stringify(['Everything through the VPN', 'Only the network (and its DNS)',
            'Off', 'Set by your network']), labels());
    check('locked: none of them can be picked', items().every(i => !i.sensitive));
    check('...the one in force is marked', items()[0].ornament === Stubs.Ornament.DOT);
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
    const unlocked = JSON.stringify(['Everything through the VPN', 'Only the network (and its DNS)',
        '— Your own VPN', 'own-wg', 'Off']);
    await until(() => labels() === unlocked && items().every(i => i.sensitive));
    check('unlocked: the network\'s modes, then your own VPN as without a network, then Off',
        labels() === unlocked, labels());
    check('...all of them can be picked, and the network\'s own connection is not in your list',
        items().every(i => i.sensitive) && !labels().includes('kiwi-home'));

    items()[1].activate();
    await until(() => toggle.subtitle === 'Only home — internet direct');
    check('network: the subtitle says the Internet goes direct',
        toggle.subtitle === 'Only home — internet direct', toggle.subtitle);
    check('...with the open padlock, never the closed one',
        toggle.iconName === 'changes-allow-symbolic', toggle.iconName);
    check('...and network is the one marked', items()[1].ornament === Stubs.Ornament.DOT &&
        items()[0].ornament === Stubs.Ornament.NONE);

    items()[3].activate();
    await until(() => items()[3]?.ornament === Stubs.Ornament.DOT);
    check('your own VPN: picking it protects it with your own settings, as without a network',
        items()[3].ornament === Stubs.Ornament.DOT && items()[1].ornament === Stubs.Ornament.NONE
        && toggle.checked, labels());

    items()[4].activate();
    await until(() => toggle.subtitle === 'Off' && !toggle.checked);
    check('off: the toggle is off', !toggle.checked && toggle.subtitle === 'Off', toggle.subtitle);

    toggle.checked = true;
    toggle.emit('clicked');
    await until(() => items()[0].ornament === Stubs.Ornament.DOT && toggle.checked);
    check('switching it on again picks the network\'s default',
        items()[0].ornament === Stubs.Ornament.DOT && toggle.checked);

    GLib.unlink(policyPath);
    await until(() => toggle.menu.header?.subtitle === '' && !labels().includes('Everything'));
    check('the network goes: your connection list as without a network, the name gone',
        toggle.menu.header?.subtitle === '' && labels().includes('own-wg')
        && labels().includes('kiwi-home') && !labels().includes('Everything'), labels());

    ext.disable();
}

// A top-level await, not a GLib.MainLoop: gjs keeps its own loop turning
// while the module awaits, and runs the extension's async D-Bus replies on it.
// A MainLoop.run() inside module evaluation never delivers them.
try {
    await main();
    print('END');
} catch (e) {
    check('the extension ran', false, `${e}\n${e.stack}`);
}
System.exit(fails ? 1 : 0);
