# StarCommands reference

RadSSH handles any command line starting with `*` itself and does not send it to the remote hosts. This reference covers the built-in commands and core plugins.

> A StarCommand is an `*`-prefixed meta-command handled within RadSSH, not on the remote hosts.

## Built-in commands

| Command         | Usage                                | Description                                                                                                                                                                                                                                     |
| --------------- | ------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `*?` or `*help` | `*help`                              | List all available StarCommands (built-in and plugins)                                                                                                                                                                                          |
| `*info`         | `*info`                              | Print cluster status: connection times, usernames, IPs, quota, output mode                                                                                                                                                                      |
| `*status`       | `*status`                            | Print status of the most recently run command (return code, time)                                                                                                                                                                               |
| `*result`       | `*result [hosts] [> file] [>> file]` | Print (or save) the output of the most recently run command                                                                                                                                                                                     |
| `*enable`       | `*enable <pattern>...`               | Enable the matching set of hosts for the next command, where each pattern is a hostname, wildcard, network, or IP glob. Every non-matching host moves to the disabled set, and bare `*enable` enables all hosts. There is no `*disable` command |
| `*sh`           | `*sh`                                | Invoke a local subshell: `$SHELL`, falling back to `bash` (`RADSSH_CONNECTIONS` holds the active host names)                                                                                                                                    |
| `*output`       | `*output <stream\|ordered\|off>`     | Switch the console output mode                                                                                                                                                                                                                  |
| `*quota`        | `*quota [time [bytes [lines]]]`      | Print or set runaway-command limits                                                                                                                                                                                                             |
| `*chunk`        | `*chunk [size [delay]]`              | Limit concurrent dispatch to fixed-size chunks                                                                                                                                                                                                  |
| `*fwd`          | `*fwd [host] [port]`                 | Set up reverse port forwarding: each connected host listens, and RadSSH relays the traffic to `[host] [port]` on this machine (default `127.0.0.1:80`)                                                                                          |
| `*vars`         | `*vars [name]`                       | Print or set internal variable settings                                                                                                                                                                                                         |
| `*get`          | `*get </path/to/file>`               | Pull a file from remote hosts (into the session log directory)                                                                                                                                                                                  |
| `*exit`         | `*exit`                              | Exit the RadSSH session                                                                                                                                                                                                                         |

## Built-in plugin commands

The following `*commands` are added by core plugins (auto-loaded):

| Command                            | Plugin           | Description                                                                                                                                                                                                                                                                                                                                         |
| ---------------------------------- | ---------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `*auth`                            | `auth`           | Re-attempt authentication for unreachable hosts                                                                                                                                                                                                                                                                                                     |
| `*add`                             | `add_drop`       | Add host connections to the active cluster                                                                                                                                                                                                                                                                                                          |
| `*drop`                            | `add_drop`       | Drop connections from the active cluster                                                                                                                                                                                                                                                                                                            |
| `*banner`                          | `banner`         | Print the SSH identification banner each host sent at connect, and record it as the last result                                                                                                                                                                                                                                                     |
| `*err` / `*noerr`                  | `grep`           | Enable hosts that match (or don't match) a status code                                                                                                                                                                                                                                                                                              |
| `*match` / `*nomatch`              | `grep`           | Enable hosts whose output matches (or doesn't match) a pattern                                                                                                                                                                                                                                                                                      |
| `*grep`                            | `grep`           | Print output lines matching a pattern                                                                                                                                                                                                                                                                                                               |
| `*lines`                           | `lines`          | Print a frequency histogram of output lines from the last command across all hosts (count, then content), most frequent first. Ignores arguments                                                                                                                                                                                                    |
| `*words`                           | `lines`          | Print a frequency histogram of output words from the last command across all hosts (count, then content), most frequent first. Ignores arguments                                                                                                                                                                                                    |
| `*jump`                            | `jumpbox`        | Print the jumpbox cluster's connection status. To connect _through_ a jumpbox, pass `jump:<jumpbox>/<host>[,<host>...]` as a connect argument                                                                                                                                                                                                       |
| `*sftp` / `*push` / `*run`         | `sftp`           | Push a local file to all hosts (`*sftp <src> [dst]`), or push a local script, run it, and print a per-host `ok`/`failed`/`unreachable` report with the script's sha256 (`*push [--keep] <script> [args...]`; `*run` is the original name). Output is logged to the session log directory, and the remote script is removed unless `--keep` is given |
| `*propagate`                       | `sftp`           | Copy a file from one remote host to all the others (`*propagate <host>:/path/to/file`)                                                                                                                                                                                                                                                              |
| `*pushkey`                         | `ssh_key`        | Append the public key for a local private key to `~/.ssh/authorized_keys` on the hosts                                                                                                                                                                                                                                                              |
| `*cd`                              | `star_cd`        | Change directory per session (persists for the session). The path may contain spaces: the line is rejoined, and only the whitespace tail is quoted so the remote shell still expands a leading `~` or `$VAR`                                                                                                                                        |
| `*tty`                             | `star_tty`       | Open an interactive TTY session with each enabled host in turn; bare `*tty` targets every enabled host                                                                                                                                                                                                                                              |
| `*tar` / `*tgz` / `*tbz`           | `tar`            | Tar (and optionally compress) remote files                                                                                                                                                                                                                                                                                                          |
| `*record` / `*pause` / `*playback` | `vcr`            | Record and replay a session of commands (like a VCR tape)                                                                                                                                                                                                                                                                                           |
| `*alias` / `*history`              | `alias`          | Print aliases / replay by history number or `!nnn`                                                                                                                                                                                                                                                                                                  |
| `*genders`                         | `genders_plugin` | Select hosts by a named attribute from the `genders` database. Requires the `genders` module                                                                                                                                                                                                                                                        |
| `*chef`                            | `swedish_chef`   | Transform command output to run as the Swedish Chef (demo plugin)                                                                                                                                                                                                                                                                                   |

The built-in registry in `radssh/star_commands.py` also exposes `*?` as an alias for `*help`.

## Output modes

`*output` switches between three modes:

| Mode      | Description                                                               |
| --------- | ------------------------------------------------------------------------- |
| `stream`  | Output prints to the console as it arrives                                |
| `ordered` | Output prints per host in host order, each block once that host completes |
| `off`     | Console output is disabled (session logging still works)                  |

## Quota settings

`*quota` sets or prints three independent limits, each in seconds/bytes/lines:

- `time` — abort a command if no output arrives for this many seconds (`0` = unlimited)
- `bytes` — abort if total output exceeds this many bytes (`0` = unlimited)
- `lines` — abort if output exceeds this many lines (`0` = unlimited)

## Chunk settings

`*chunk 10` limits command dispatch to 10 concurrent hosts at a time, with an optional delay between chunks (`*chunk 10 5` waits 5 seconds between chunks). `*chunk 0` disables chunking and restores maximum parallelism.

Output modes and quota values have their own settings; see [Reference → Configuration settings](config-settings.md). Commands marked with a plugin name are provided by plugins; see [Explanation → Plugin architecture](../explanation/plugin-architecture.md).
