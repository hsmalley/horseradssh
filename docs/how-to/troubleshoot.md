# How to troubleshoot RadSSH

This guide shows you how to diagnose common failure modes.

Narrow any failure down in this order, then jump to the matching section below:

1. Reproduce it and note which hosts are affected—`*info` lists failed hosts with the specific error.
2. Read the session log (`session_*/out.log` and `err.log`) for the per-host error.
3. Match the symptom to a section below and apply its checks.
4. If the logs say too little, restart with `--loglevel=DEBUG` (see Debug logging).

## Connection failed

- Check that the host is reachable: `ssh <host>` from your machine.
- Confirm the host key is in `~/.ssh/known_hosts` (standard OpenSSH trust).
- Run `*info`—failed hosts are listed with the specific error (`Name or service not known`, `Authentication failed`, `Timed out`).
- Check the session log directory (`session_*/out.log`, `err.log`) for per-host errors.

## Authentication failed

- RadSSH uses keys first, then passwords. Check your `~/.ssh/config` for `IdentityFile`, `IdentitiesOnly`, `User`.
- Confirm the `authfile` path is correct: `~/.radssh_auth` (set via `authfile=` in config).
- On Portable Operating System Interface (POSIX) systems, check its permissions. An auth file that a group or others can reach isn't loaded at all (the warning names the mode—fix it with `chmod 600 ~/.radssh_auth`).
- An encrypted entry that fails with `Unable to decrypt` has a hash mismatch: the line type and the ciphertext disagree. Re-encrypt with `python -m radssh.pkcs` (the Secure Hash Algorithm (SHA), SHA-256 by default, for `PKCSOAEP256` lines) or `--sha1` (for legacy `PKCSOAEP` lines).
- Try `*auth` inside the shell—it tries authentication again for hosts that aren't already authenticated. Add a username: `*auth root`.

## Host key rejected

If the key is unknown, RadSSH prompts you to accept it by default (the `ask` mode). don't dismiss this prompt blindly. Options:

- Refresh known_hosts: `ssh <host>` once from a healthy machine.
- `StrictHostKeyChecking yes` refuses any host whose key isn't already recorded—the strict setting.
- `StrictHostKeyChecking no` accepts every key without prompting.
- `StrictHostKeyChecking accept-new` records a key for a host with no `known_hosts` entry **without** prompting (OpenSSH's semantics) and refuses a host already pinned under a different key type. Any other unrecognized value falls through to the interactive prompt. See [Explanation → Host key verification](../explanation/host-key-verification.md).

## Plugins fail to load

```bash
python -m radssh.plugins list
```

Shows which plugins failed and why. Most failures are missing Python dependencies; some are plugins that don't support the current runtime. If a plugin is unnecessary, disable it with `disable_plugins=`.

## `*tty` stops responding

If the connection is a Cisco or Force10 switch, the default `force_tty=Cisco,force10networks` already matches its SSH server banner, and RadSSH runs it through a persistent tty. For any other exec_command-incompatible server, add its SSH server version string to `force_tty`—`*banner` prints the string each host sent. `*vars` reports the session's `%var%` values; for a config setting such as `force_tty`, check your settings file (`~/.radssh_config`) or run `python -m radssh.config` for the template.

If a session doesn't come back promptly, check `plugin.star_tty.prompt_delay` (default `5`) and `force_tty.signoff`—a `term length 20` signoff may be too long for slower hardware.

## Output is truncated or missing

Check quota settings:

```bash
*quota
```

If `quota.bytes` or `quota.lines` is set, RadSSH aborts the command after the limit. Set to `0` (unlimited) for long-running commands.

## "Sudo requires a tty"

RadSSH doesn't provide a tty on by default. Two ways to run commands that need interactive input:

- Command lines starting with `sudo` are handled automatically: the shell prompts once for the sudo password and feeds it to every host on stdin (see [FAQ](../reference/faq.md#can-i-run-sudo)).
- For any other prompt, use the `*tty` plugin, which gives each host an interactive pty session:

```text
*tty [<host>...]
```

`*tty` drops you at each host's remote prompt, where you run the command yourself. With no arguments it visits every enabled host in turn. Pass host names to visit only those.

Or set `auto_tty=on` to launch directly into `*tty` mode when the cluster has a single host.

## History doesn't load

Check `historyfile` (default `~/.radssh_history`). It must be writable.

## Debug logging

Set `loglevel=DEBUG` in `~/.radssh_config`. RadSSH writes the logs inside the session log directory (`logdir`, a `session_*` directory under it), not the current directory.
