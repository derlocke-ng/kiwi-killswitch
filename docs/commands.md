# Commands and status

This page lists every command of `kiwi-killswitch` and every field of its
status. It is for administrators who control the kill switch from a terminal
or a script. [Using the kill switch](usage.md) shows the same tasks with the
Quick Settings toggle and the app.

## Commands

`kiwi-killswitch` without a command shows the status. It talks to the daemon
over the D-Bus system bus and needs no network, so it also works from a text
console when everything is blocked. Members of the admin group need no
password ([Install](install.md#what-it-needs)).

| Command | What it does |
|---|---|
| `status` | Shows what is enforced right now. |
| `list` | Lists the VPN connections NetworkManager knows. |
| `vpn <name>` | Stages which connection is protected; `vpn ""` stages none. |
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
| `pending` | Shows the staged changes that are not applied yet. |
| `set <key> <value>` | Stages a change to a setting ([Settings](settings.md)). |
| `apply` | Applies the staged changes in one transaction. |
| `revert` | Discards the staged changes. |
| `confirm` | Keeps `paranoid` hardening and stops the auto-disarm timer. |
| `panic` | Removes all protection, also when the daemon does not answer ([Recovery](recovery.md)). |
| `nodes` | Lists the trusted kiwi-nodes. You add and change them in the app. |

A value the daemon cannot use is refused when you set it, with the reason,
and the command exits with an error.

## The status

`kiwi-killswitch status` prints one `key = value` per line:

| Field | What it says |
|---|---|
| `armed` | Whether the kill switch is switched on. This is the intent. |
| `enforcing` | Whether the firewall is loaded. It is read from the kernel every time. |
| `state` | One word: `off`, `protected`, `trusted-node`, `dns-only`, `blocking` or `unprotected` (armed, but no firewall loaded). |
| `detail` | The same in a sentence, for example `protected via wg0`. |
| `vpn` | The protected connection. |
| `exit_iface` | The interface traffic may leave through; empty while everything is blocked. |
| `dns_path` | Where DNS lookups go: `tunnel`, `system`, `custom`, `fallback` (the VPN's resolver, because the network is not trusted), `unmanaged` (left to the system, kept inside the VPN), `network` (the Kiwi network's resolvers) or `blocked`. |
| `mode` | `full` or `node` ([Settings](settings.md#mode-and-trusted-node)). |
| `hardening` | `standard`, `strict` or `paranoid`. |
| `node` | The trusted kiwi-node in use, if any. |
| `conflicts` | Other VPN connections that are up. They cannot reach their servers while the kill switch is armed. |
| `pending` | The number of staged changes. |
| `split`, `split_subnets`, `split_domains` | Whether **Only its networks** is on for the protected connection, and the networks and domains it uses now. |

On a Kiwi network the status also has `network`, `network_mode`,
`network_locked`, `network_error` and more fields from the network's policy
([On a Kiwi network](network.md)).
