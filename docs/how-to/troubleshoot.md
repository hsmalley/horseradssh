# Troubleshoot RadSSH

Use this guide to diagnose common failure modes.

## Connection failed

- Check that the host is reachable: `ssh <host>` from your machine.
- Confirm the host key is in `~/.ssh/known_hosts` (standard OpenSSH trust).
- Run `*info` — failed hosts are listed with the specific error (`Name or service not known`, `Authentication failed`, `Timed out`).
- Check the session log directory (`session_*/out.log`, `err.log`) for per-host errors.

## Authentication failed

- RadSSH uses keys first, then passwords. Check your `~/.ssh/config` for `IdentityFile`, `IdentitiesOnly`, `User`.
- Confirm the `authfile` path is correct: `~/.radssh_auth` (set via `authfile=` in config).
- Try `*auth` inside the shell — it re-attempts authentication for hosts that are not already authenticated. Add a username: `*auth root`.

## Host key rejected

If the key is unknown, RadSSH refuses to connect by default. Do not ignore this prompt. Options:

- Refresh known_hosts: `ssh <host>` once from a healthy machine.
- Set `StrictHostKeyChecking ask` (OpenSSH config) if you want an interactive prompt.
- `StrictHostKeyChecking accept-new` is a valid, explicit choice — it auto-accepts new keys but rejects known-key mismatches. See [Explanation → Host key verification](../explanation/host-key-verification.md).

## Plugins fail to load

```bash
python -m radssh.plugins list
```

Shows which plugins failed and why. Most failures are missing Python dependencies; some are plugins that don't support the current runtime. If a plugin is unnecessary, disable it with `disable_plugins=`.

## `*tty` hangs

If the connection is a Cisco/Force10 switch or a known exec_command-incompatible server, the `force_tty` setting is already on by default. Confirm with `*vars`.

If a session does not come back promptly, check `plugin.star_tty.prompt_delay` (default 5.0) and `force_tty.signoff` — a `term length 20` signoff may be too long for slower hardware.

## Output is truncated or missing

Check quota settings:

```bash
*quota
```

If `quota.bytes` or `quota.lines` is set, RadSSH aborts the command after the limit. Set to `0` (unlimited) for long-running commands.

## "sudo requires a tty"

RadSSH does not provide a tty on by default. Run commands that need interactive input via the `*tty` plugin:

```
*tty <command>
```

Or set `auto_tty=on` to launch directly into `*tty` mode when the cluster has a single host.

## History doesn't load

Check `historyfile` (default `~/.radssh_history`). It must be writable.

## Debug logging

Set `loglevel=DEBUG` in `~/.radssh_config`. Logs go to `radssh.log` in the current directory (or `logdir` if set).
