# Configuration settings reference

All settings live in one of four sources (in increasing precedence): embedded defaults, system file `/etc/radssh_config`, user file `~/.radssh_config`, and command-line `--keyword=value`. See [Explanation → Configuration precedence](../explanation/configuration-precedence.md).

> Settings marked **obsolete** are ignored (and a warning is printed). Use the new name instead.

Columns: setting key, default value, description.

## General

| Setting                 | Default                | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| ----------------------- | ---------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `username`              | `$SSH_USER` or `$USER` | Login name for SSH sessions                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `loglevel`              | `ERROR`                | `CRITICAL` / `ERROR` / `WARNING` / `INFO` / `DEBUG`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `shell.prompt`          | `RadSSH $`             | Prompt shown at each command line                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `shell.console`         | `color`                | `color` (default; colorized only when ANSI escapes are supported — stdout is a terminal, `TERM` is not `dumb`, `NO_COLOR` unset, and on Windows colorama initialized — plain output otherwise), `monochrome` (always plain), or `<module>.<function>` to select a formatter function from a loaded plugin, for example `formatters.ansi256`. An explicit `<module>.<function>` formatter is used as given, without the gating applied to `color`. The formatter functions are `monochrome` and `colorizer` (in `radssh/console.py`) plus `ansi256`, `ansi256_rj`, and `ip_colorizer` (`radssh/plugins/formatters.py`) |
| `output_mode`           | `stream`               | `stream` / `ordered` / `off`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `ordered_placeholder`   | `on`                   | `on` / `off` — show `[No Output]` in ordered mode                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `stalled_job_buffer`    | `0`                    | Retain last N lines of output for stalled jobs (Ctrl-C)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `show_altered_commands` | `off`                  | `on` / `off` — report when a plugin modifies your command                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `auto_tty`              | `off`                  | `on` / `off` — enter `*tty` mode immediately if the cluster is single-host. Ships with default `off`; set `auto_tty=on` in a settings file or pass `--auto_tty=on` to enable it                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `max_threads`           | `120`                  | Upper bound on the connection/command thread pool; the pool is sized `min(max_threads, number of hosts)`. The console output runs on its own thread                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `socket.timeout`        | `30`                   | Socket/read timeout in seconds                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| `keepalive`             | `180`                  | Send keepalive traffic every 180 seconds to hold the connection open                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `character_encoding`    | `sys.stdout.encoding`  | Character encoding for output                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |

## Session logging

| Setting       | Default                 | Description                                                     |
| ------------- | ----------------------- | --------------------------------------------------------------- |
| `logdir`      | `session_%Y%m%d_%H%M%S` | Session logging directory; `%Y`/`%m`/`%d`/`%H`/`%M`/`%S` expand |
| `log_out`     | `out.log`               | Consolidated stdout filename (in logdir)                        |
| `log_err`     | `err.log`               | Consolidated stderr filename (in logdir)                        |
| `historyfile` | `~/.radssh_history`     | Command history file                                            |

## Command safety

| Setting               | Default                                    | Description                                                                                                               |
| --------------------- | ------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------- |
| `commands.forbidden`  | `telnet,ftp,sftp,vi,vim,ssh`               | Comma-separated command names the shell refuses to run. The check matches the command's basename (after stripping `sudo`) |
| `commands.restricted` | `rm,reboot,shutdown,halt,poweroff,telinit` | Comma-separated command names the shell runs only after you type `100%` at the STOP prompt                                |

## Host key / SSH config

| Setting             | Default                 | Description                                                                        |
| ------------------- | ----------------------- | ---------------------------------------------------------------------------------- |
| `ssh_config`        | `~/.ssh/config`         | OpenSSH config file to use for host verification (not `hostkey.verify` — obsolete) |
| `force_tty`         | `Cisco,force10networks` | Comma-separated SSH server identifiers needing a forced tty                        |
| `force_tty.signon`  | `term length 0`         | Command issued at signon for forced tty                                            |
| `force_tty.signoff` | `term length 20`        | Command issued at signoff for forced tty                                           |
| `try_auth_none`     | `off`                   | `on` / `off` — initial auth-none probe (needed by OpenSSH 4.3 banner)              |

## Quotas

| Setting       | Default | Description                                                |
| ------------- | ------- | ---------------------------------------------------------- |
| `quota.time`  | `0`     | Abort after this many seconds of silence (`0` = unlimited) |
| `quota.bytes` | `0`     | Abort after this many bytes of output (`0` = unlimited)    |
| `quota.lines` | `0`     | Abort after this many lines of output (`0` = unlimited)    |

## Plugins and auth

| Setting           | Default            | Description                                                                                                                                                                                                                                                                              |
| ----------------- | ------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `plugins`         | (none)             | Plugin directories, separated by `;`. The shell appends its own system plugin directory                                                                                                                                                                                                  |
| `disable_plugins` | (none)             | Comma-separated plugin names to skip                                                                                                                                                                                                                                                     |
| `authfile`        | `~/.radssh_auth`   | AuthFile path                                                                                                                                                                                                                                                                            |
| `gssapi`          | `off`              | `on` / `off` — try `gssapi-with-mic` (Kerberos) first where the server offers it. Needs Paramiko 4.x (paramiko 5.0.0 removed GSSAPI) and a GSSAPI provider (the python `gssapi` module); when either is missing, RadSSH logs why and continues with the remaining authentication methods |
| `user.settings`   | `~/.radssh_config` | Override for the user settings file; blank disables user settings                                                                                                                                                                                                                        |

## Plugin-specific settings

Settings with `plugin.<name>.<key>` syntax are passed to plugins:

| Plugin     | Setting                        | Default | Description                                        |
| ---------- | ------------------------------ | ------- | -------------------------------------------------- |
| `star_tty` | `plugin.star_tty.prompt_delay` | `5`     | Seconds before the tty prompt appears              |
| `star_tty` | `plugin.star_tty.rc_file`      | (none)  | Path to a startup command file                     |
| `star_cd`  | `plugin.star_cd.paths`         | (none)  | Extra `$PATH` entries to append to the remote side |

## Obsolete settings (ignored)

| Obsolete              | Replacement                                  |
| --------------------- | -------------------------------------------- |
| `verbose`             | `loglevel`                                   |
| `paramiko_log_level`  | `loglevel`                                   |
| `hostkey.verify`      | `StrictHostKeyChecking` (in `~/.ssh/config`) |
| `hostkey.known_hosts` | `UserKnownHostsFile` (in `~/.ssh/config`)    |
| `ssh-identity`        | `IdentityFile` (in `~/.ssh/config`)          |
| `ssh-agent`           | `IdentitiesOnly` (in `~/.ssh/config`)        |

Passing an obsolete setting prints a warning and the setting is ignored.

## File format

Settings files use `keyword=value` lines, with `#` as a comment prefix. Blank lines are ignored. The `user.settings` file format is identical to the system file format.
