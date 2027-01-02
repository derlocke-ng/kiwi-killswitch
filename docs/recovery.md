# Recovery

This page is for when the kill switch blocks more than you want: a setting
cut your SSH session, the daemon stopped answering, or you need the network
back at once. The ways back are listed from the gentlest to the most direct.
Each of them removes the protection: traffic leaves without the VPN until you
arm the kill switch again.

## Turn it off from a text console

The command-line tool needs no network, so a text console (TTY) is always
enough:

```bash
kiwi-killswitch disarm
```

On a Kiwi network, `disarm` picks the mode `off`. On a computer that the
network locks, `disarm` is refused; use `panic` below.

## When the daemon does not answer

```bash
kiwi-killswitch panic
```

`panic` first asks the daemon to disarm. If the daemon does not answer,
refuses, or could not remove the rules, the command runs
`/usr/local/sbin/kiwi-killswitchd --panic` as root:
directly when you are root already, else through the first of `sudo`, `doas`,
`run0` or `pkexec` it finds. You can also run it yourself:

```bash
sudo /usr/local/sbin/kiwi-killswitchd --panic
```

`--panic` does not use the D-Bus system bus, so it works when the daemon
hangs. It does this:

1. It stops `kiwi-killswitchd.service`.
2. It deletes both firewall tables, `inet kiwi_ks` and `netdev kiwi_ks_egress`.
3. It removes the routes and rules it added for management subnets, and puts
   the DNS settings of systemd-resolved back.
4. On a Kiwi network (0.3.0 and later), it sets the network's current policy
   aside until the network sends a different one. A locked computer comes out
   too. The network's file itself is not touched.
5. It clears the armed flag in `/etc/kiwi-killswitch/config.json`.
6. It starts the daemon again, disarmed.

If step 4 or 5 cannot be saved, for example because the disk is full or
read-only, the rules are still removed, but the daemon stays stopped: it
would read the old settings and block again at once. The command says so and
ends with exit status 1. The network stays open until you reboot; a reboot
blocks again. Make `/etc/kiwi-killswitch` writable, then run `--panic` again.

If the firewall tables cannot be deleted, `--panic` says that the rules still
block everything and ends with exit status 1. The daemon it started again
keeps trying to remove them. Run `--panic` again, or remove them by hand as
below.

## By hand

If even `--panic` is not available, these commands remove the rules. The two
`nft` commands alone unblock the network while the daemon is stopped:

```bash
sudo systemctl stop kiwi-killswitchd
sudo nft delete table inet kiwi_ks
sudo nft delete table netdev kiwi_ks_egress
sudo resolvectl revert <nic> && sudo resolvectl dns <nic> <your resolvers>
```

Then clear the saved intent, so that a restart of the daemon or a reboot does
not block again at once:

```bash
sudo python3 -c "
import json; p='/etc/kiwi-killswitch/config.json'
d=json.load(open(p)); d['armed']=False; json.dump(d, open(p,'w'), indent=2)"
```

On a Kiwi network this is not enough: the network's policy arms the computer
again when the daemon starts. Use `--panic` there.

## Before you work on a remote machine

A machine you reach only over the network needs a way back that does not
depend on that network:

- Set the networks you administer from before you arm:
  [Before you arm on a machine you reach over SSH](usage.md#before-you-arm-on-a-machine-you-reach-over-ssh).
- Put a timer on it that runs `--panic` unless you stop it:
  [Before you start](verify.md#before-you-start).
- Or turn on the auto-disarm timer, which disarms the kill switch after
  arming unless you confirm: [Developer mode](settings.md#developer-mode).

To remove the kill switch completely, see [Uninstall](install.md#uninstall).
It disarms before it removes anything.
