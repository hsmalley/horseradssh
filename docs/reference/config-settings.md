# Configuration settings reference

All settings live in one of four sources (in increasing precedence): embedded defaults, system file `/etc/radssh_config`, user file `~/.radssh_config`, and command-line `--keyword=value`. See [Explanation → Configuration precedence](../explanation/configuration-precedence.md).

> Settings marked **obsolete** are ignored (and a warning is printed). Use the new name instead.

## General

| Setting | Default | Description |
|---------|---------|-------------|
| `username` | `$SSH_USER` or `$USER` | Login name for SSH sessions |
| `loglevel` | `ERROR` | `CRITICAL` / `ERROR` / `WARNING` / `INFO` / `DEBUG` |
| `shell.prompt` | `RadSSH $` | Prompt shown at each command line |
| `shell.console` | `color` | `color` or `mono` |
| `output_mode` | `stream` | `stream` / `ordered` / `off` |
| `ordered_placeholder` | `on` | `on` / `off` — show `[No Output]` in ordered mode |
| `stalled_job_buffer` | `0` | Retain last N lines of output for stalled jobs (Ctrl-C) |
| `show_altered_commands` | `off` | `on` / `off` — report when a plugin modifies your command |
| `auto_tty` | `off` | `on` / `off` — enter `*tty` mode immediately if the cluster is single-host. Read at `radssh/shell.py:486` with a direct dict lookup, and not present in the built-in defaults, so the shell raises `KeyError: 'auto_tty'` on a single-host success unless you set this key in a settings file |
| `max_threads` | `120` | Thread pool size (excluding 1 per-connection overhead) |
| `socket.timeout` | `30` | Socket/read timeout in seconds |
| `keepalive` | `180` | Send periodic traffic to keep the connection open |
| `character_encoding` | `sys.stdout.encoding` | Character encoding for output |

## Session logging

| Setting | Default | Description |
|---------|---------|-------------|
| `logdir` | `session_%Y%m%d_%H%M%S` | Session logging directory; `%Y`/`%m`/`%d`/`%H`/`%M`/`%S` expand |
| `log_out` | `out.log` | Consolidated stdout filename (in logdir) |
| `log_err` | `err.log` | Consolidated stderr filename (in logdir) |
| `historyfile` | `~/.radssh_history` | Command history file |

## Command safety

| Setting | Default | Description |
|---------|---------|-------------|
| `commands.forbidden` | `telnet,ftp,sftp,vi,vim,ssh` | Commands whose names are passed verbatim and blocked |
| `commands.restricted` | `rm,reboot,shutdown,halt,poweroff,telinit` | Commands requiring `100%` confirmation |

## Host key / SSH config

| Setting | Default | Description |
|---------|---------|-------------|
| `ssh_config` | `~/.ssh/config` | OpenSSH config file to use for host verification (not `hostkey.verify` — obsolete) |
| `force_tty` | `Cisco,force10networks` | Comma-separated SSH server identifiers needing a forced tty |
| `force_tty.signon` | `term length 0` | Command issued at signon for forced tty |
| `force_tty.signoff` | `term length 20` | Command issued at signoff for forced tty |
| `try_auth_none` | `off` | `on` / `off` — initial auth-none probe (needed by OpenSSH 4.3 banner) |

## Quotas

| Setting | Default | Description |
|---------|---------|-------------|
| `quota.time` | `0` | Abort after this many seconds of silence (`0` = unlimited) |
| `quota.bytes` | `0` | Abort after this many bytes of output (`0` = unlimited) |
| `quota.lines` | `0` | Abort after this many lines of output (`0` = unlimited) |

## Plugins and auth

| Setting | Default | Description |
|---------|---------|-------------|
| `plugins` | (none) | Plugin directories, separated by `;` (`radssh/shell.py:346`). The shell appends its own system plugin directory |
| `disable_plugins` | (none) | Comma-separated plugin names to skip |
| `authfile` | `~/.radssh_auth` | AuthFile path |
| `username` | `$SSH_USER` / `$USER` | Remote login name |
| `user.settings` | `~/.radssh_config` | Override for the user settings file; blank disables user settings |

## Plugin-specific settings

Settings with `plugin.<name>.<key>` syntax are passed to plugins:

| Plugin | Setting | Default | Description |
|--------|---------|---------|-------------|
| `star_tty` | `plugin.star_tty.prompt_delay` | `5.0` | Seconds before the tty prompt appears |
| `star_tty` | `plugin.star_tty.rc_file` | (none) | Path to a startup command file |
| `star_cd` | `plugin.star_cd.paths` | (none) | Extra `$PATH` entries to append to the remote side |

## Obsolete settings (ignored)

| Obsolete | Replacement |
|----------|-------------|
| `verbose` | `loglevel` |
| `paramiko_log_level` | `loglevel` |
| `hostkey.verify` | `StrictHostKeyChecking` (in `~/.ssh/config`) |
| `hostkey.known_hosts` | `UserKnownHostsFile` (in `~/.ssh/config`) |
| `ssh-identity` | `IdentityFile` (in `~/.ssh/config`) |
| `ssh-agent` | `IdentitiesOnly` (in `~/.ssh/config`) |

Passing an obsolete setting prints a warning and the setting is ignored.
