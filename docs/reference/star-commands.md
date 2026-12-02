# StarCommands reference

Any command line starting with `*` is intercepted by RadSSH and does not reach the remote hosts. This reference covers the built-in commands and core plugins.

> A StarCommand is an `*`-prefixed meta-command handled within RadSSH, not on the remote hosts.

## Built-in commands

| Command | Signature | Description |
|---------|-----------|-------------|
| `*?` or `*help` | `*help` | List all available StarCommands (built-in and plugins) |
| `*info` | `*info` | Print cluster status: connection times, usernames, IPs, quota, output mode |
| `*status` | `*status` | Print status of the most recently run command (return code, time) |
| `*result` | `*result [hosts] [> file] [>> file]` | Print (or save) the output of the most recently run command |
| `*enable` | `*enable [host|wildcard|cidr]...` | Enable/disable hosts for the next command |
| `*sh` | `*sh` | Invoke a local subshell (RADSSH_CONNECTIONS holds active host names) |
| `*output` | `*output [stream|ordered|off]` | Switch the console output mode |
| `*quota` | `*quota [time [bytes [lines]]]` | Print or set runaway-command limits |
| `*chunk` | `*chunk [size [delay]]` | Limit concurrent dispatch to fixed-size chunks |
| `*fwd` | `*fwd <host> [port]` | Request port forwarding from the connected hosts |
| `*vars` | `*vars [name]` | Print or set internal variable settings |
| `*get` | `*get </path/to/file>` | Pull a file from remote hosts (into the session log directory) |
| `*exit` | `*exit` | Exit the RadSSH session |

## Built-in plugin commands

The following `*commands` are added by core plugins (auto-loaded):

| Command | Plugin | Description |
|---------|--------|-------------|
| `*auth` | `auth` | Re-attempt authentication for unreachable hosts |
| `*add` | `add_drop` | Add host connections to the active cluster |
| `*drop` | `add_drop` | Drop connections from the active cluster |
| `*banner` | `banner` | Print a startup banner |
| `*err` / `*noerr` | `grep` | Enable hosts that match (or don't match) a status code |
| `*match` / `*nomatch` | `grep` | Enable hosts whose output matches (or doesn't match) a pattern |
| `*grep` | `grep` | Print output lines matching a pattern |
| `*lines` | `lines` | Print the last N lines of output (default 10) |
| `*words` | `lines` | Print the last N words of output (default 100) |
| `*jump` | `jumpbox` | Print the jumpbox connection info |
| `*sftp` / `*run` | `sftp` | Push a local file to all hosts (`*sftp <src> [dst]`) or run a local script across hosts |
| `*propagate` | `sftp` | Copy a file to hosts, creating parent directories as needed |
| `*pushkey` | `ssh_key` | Push a local SSH key to remote hosts |
| `*cd` | `star_cd` | Change directory per session (persists for the session) |
| `*tty` | `star_tty` | Launch an interactive TTY session on one host |
| `*tar` / `*tgz` / `*tbz` | `tar` | Tar (and optionally compress) remote files |
| `*record` / `*pause` / `*playback` | `vcr` | Record/replay a session of commands (VCR-like) |
| `*alias` / `*history` | `alias` | Print aliases / replay by history number or `!nnn` |
| `*genders` | `genders_plugin` | Select hosts by gender (cluster attribute). Requires the `genders` module |
| `*chef` | `swedish_chef` | Transform command output to run as the Swedish Chef (demo plugin) |

The built-in registry at `radssh/star_commands.py:321-334` also exposes `*?` as an alias for `*help`.

## Output modes

`*output` switches between three modes:

| Mode | Description |
|------|-------------|
| `stream` | Output prints to the console as it arrives |
| `ordered` | Output is collected per host, printed after the host completes (host-ordered) |
| `off` | Console output is disabled (session logging still works) |

## Quota settings

`*quota` sets or prints three independent limits, each in seconds/bytes/lines:

- `time` — abort a command if no output arrives for this many seconds (`0` = unlimited)
- `bytes` — abort if total output exceeds this many bytes (`0` = unlimited)
- `lines` — abort if output exceeds this many lines (`0` = unlimited)

## Chunk settings

`*chunk 10` limits command dispatch to 10 concurrent hosts at a time, with an optional delay between chunks (`*chunk 10 5` waits 5 seconds between chunks). `*chunk 0` disables chunking and restores maximum parallelism.
