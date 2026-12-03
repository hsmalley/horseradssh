# Configuration precedence

RadSSH merges settings from four sources in increasing order of precedence, so that a keyword set in more than one place always resolves the same way (later overrides earlier):

1. **Embedded defaults**—the `default_config` string inside `radssh/config.py`. Always present. Always wins if no other source sets the same keyword.
2. **System config**—`/etc/radssh_config` (if present). Overrides embedded defaults.
3. **User config**—`~/.radssh_config` (if present). Overrides system and embedded. Controlled by the `user.settings` setting (blank string disables user settings).
4. **Command line**—`--keyword=value` options. Highest precedence. Only honored when `user.settings` is set (which is the default).

## Resolution order

```text
default_config → /etc/radssh_config → ~/.radssh_config → --keyword=value
```

## What each layer controls

- **Embedded defaults**: shell prompt, output mode, quota, keepalive, logdir, logging, plugin defaults.
- **System**: operator-level overrides. A system config can set `user.settings` to blank to disable user settings entirely.
- **User**: per-user personalization.
- **Command line**: one-shot overrides for a specific shell invocation.

## Important edge cases

- **`user.settings`**: setting this in the system config to a blank string disables user settings entirely and disables command-line settings.
- **Obsoleted settings**: `verbose`, `paramiko_log_level`, `hostkey.verify`, `hostkey.known_hosts`, `ssh-identity`, `ssh-agent` are ignored with a warning. Use the new names (see [Reference → Configuration settings](../reference/config-settings.md)).
- **Command line only applies to user settings**: if `user.settings` is blank, `--keyword=value` options are ignored.

The `keyword=value` line format of these files is specified in [Reference → Configuration settings](../reference/config-settings.md#file-format).
