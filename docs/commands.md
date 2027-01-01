# Commands and status

This page lists every command of `kiwi-killswitch` and every field of its
status. It is for administrators who control the kill switch from a terminal
or a script. [Using the kill switch](usage.md) shows the same tasks with the
Quick Settings toggle and the app.

## Commands

`kiwi-killswitch` without a command shows the status. It talks to the daemon
over the D-Bus system bus and needs no network, so it also works from a text
console when everything is blocked. Members of the admin group need no
password ([Install](install.md#what-it-needs)). Everyone else can use `status`
and `mode`, and only on a computer that its Kiwi network manages
([Without admin rights](network.md#without-admin-rights)).

| Command | What it does |
|---|---|
| `status` | Shows what is enforced right now. |
| `list` | Lists the VPN connections NetworkManager knows, one per line: name, type, and `yes` or `no` for connected. Names are shown exactly as NetworkManager has them. |
| `vpn <name>` | Stages which connection is protected; `vpn ""` stages none. With `instant_apply` on, it is applied at once and the command says so. |
| `arm [<name>]` | Arms the kill switch; with a name, it protects that connection. |
| `disarm` | Removes all rules and restores normal networking. |
| `mode` | On a Kiwi network: the network's name, this computer's mode and the choices. |
| `mode <mode>` | Picks a mode on a Kiwi network: `full`, `network`, `own` or `off` ([Picking a mode](network.md#picking-a-mode)). |
| `split` | Lists which of your own connections carry only their networks. |
| `split on [<name>]` | Turns **Only its networks** on for a connection; without a name, for the protected one. |
| `split off [<name>]` | Turns **Only its networks** off again. |
| `split subnets "<networks>" [<name>]` | Names the connection's networks yourself, in CIDR; `""` means as the connection routes them. |
| `split domains "<names>" [<name>]` | Names the connection's DNS domains yourself; `""` means as the connection sets them. |
| `split forget [<name>]` | Forgets everything about the connection's networks. |
| `config` | Shows the settings in effect. |
| `pending` | Shows the staged changes that are not applied yet, or `nothing staged`. |
| `set <key> <value>` | Stages a change to a setting ([Settings](settings.md)). It prints `staged …`, or `applied …` when `instant_apply` is on. |
| `apply` | Applies the staged changes in one transaction. |
| `revert` | Discards the staged changes. |
| `confirm` | Keeps `paranoid` hardening and stops the auto-disarm timer. |
| `panic` | Removes all protection, also when the daemon does not answer ([Recovery](recovery.md)). |
| `nodes` | Lists the trusted kiwi-nodes. You add and change them in the app. |

A value the daemon cannot use is refused when you set it, with the reason,
and the command exits with an error. So is a change the daemon cannot save
to disk: nothing is changed, and the reason says why (for example a full or
read-only disk).

## The status

`kiwi-killswitch status` prints one `key = value` per line:

| Field | What it says |
|---|---|
| `version` | The version of the running daemon, for example `0.4.5`. Versions before 0.4.5 do not have this field. |
| `armed` | Whether the kill switch is switched on. This is the intent. |
| `enforcing` | Whether the firewall is loaded. It is read from the kernel every time. |
| `state` | One word: `off`, `protected`, `trusted-node`, `dns-only`, `blocking` or `unprotected` (armed, but no firewall loaded). |
| `detail` | The same in a sentence, for example `protected via wg0`. |
| `vpn` | The protected connection. |
| `exit_iface` | The interface traffic may leave through; empty while everything is blocked. |
| `dns_path` | Where DNS lookups go: `tunnel`, `system`, `custom`, `fallback` (the VPN's resolver, because the network is not trusted), `unmanaged` (left to the system, kept inside the VPN), `network` (the Kiwi network's resolvers), `split` (the connection's domains to its resolver, the rest as usual) or `blocked`. |
| `mode` | `full` or `node` ([Settings](settings.md#mode-and-trusted-node)); `split` while **Only its networks** is in force; on a Kiwi network also `network`, and `off` while it is switched off. |
| `hardening` | `standard`, `strict` or `paranoid`. |
| `node` | The trusted kiwi-node in use, if any. |
| `conflicts` | Other VPN connections that are up. They cannot reach their servers while the kill switch is armed. |
| `pending` | The number of staged changes. |
| `split`, `split_subnets`, `split_domains` | Whether **Only its networks** is on for the protected connection, and the networks and domains it uses now. |
| `split_route` | While **Only its networks** is in force: `networks` (its networks through it, the Internet direct), `waiting` (the connection is not up; its networks are blocked, the Internet direct) or `everything` (the connection is still the default route, so everything goes through it, and directly if it drops). Empty otherwise. |
| `unsaved` | Shown only when the daemon could not save its settings to disk: what is in effect now would be lost at the next restart. |

On a Kiwi network the status also has `network`, `network_mode`,
`network_locked`, `network_choice` (whether the person may switch between the
network's modes on a locked computer), `network_error`, `network_refused`,
`network_held` (a refused first file holds this computer, see
[A file that cannot be used](network.md#a-file-that-cannot-be-used)),
`network_master_found` ([A master that moved](network-masters.md#a-master-that-moved)) and
more fields from the network's policy ([On a Kiwi network](network.md)). While
the network's file is refused, `status` ends with exit code 3
([A file that cannot be used](network.md#a-file-that-cannot-be-used)). When a
file is used with a part left out, `network_error` says which part, and the
exit code stays 0.
