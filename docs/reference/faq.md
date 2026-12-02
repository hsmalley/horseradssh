# FAQ

> This page overlaps `FAQ.md` at the repo root. Both are maintained pending consolidation into a single page.

## Project

### What is RadSSH?

A Python package that builds on Paramiko to give you a parallel shell-like environment: connect to dozens or hundreds of hosts, run commands in parallel, and get consolidated output.

### How do I install RadSSH?

Use `uv venv --python 3.11 && uv pip install .` (from a checkout), or `pip install .` with a Python 3.10 or 3.11 interpreter. See [Install how-to](../how-to/install.md).

### What Python versions does RadSSH support?

Python 3.10 and 3.11. The plugin loader imports `imp`, which the standard library removed in Python 3.12, so plugins do not load on 3.12 or later. Paramiko 2.7 through 3.x is supported; Paramiko 4 and 5 removed `paramiko.DSSKey` and `paramiko.__version_info__`. Python 2 is not supported; for Python 2, install version 1.1.2. The fixes that widen this window are Phase 0 of [Audit](../audit.md).

### Does RadSSH work on Windows?

Yes. Since 1.1.2, Windows is supported via `colorama`.

### Can I use wildcard host names?

No direct expansion. Use bash expansion: `webfarm_{001..025}`, or pass a file with `cat hosts.txt`. Custom plugins can also translate names into hosts.

### Does RadSSH work with Cisco or force10 switches?

Yes. Switches needing a tty are detected by the `force_tty` setting (default: `Cisco,force10networks`). For other switches, add the SSH server version string to `force_tty`.

## Shell

### Why doesn't `exit` work?

`exit` is run as a remote command on every host. It does not exit the RadSSH session. To exit, use `*exit` or Ctrl-D.

### Can I run `sudo`?

No, if you need to enter a password interactively. Use a `NOPASSWD` sudo configuration and a `!requiretty` environment.

### How do I change my configuration settings?

All settings can be set in `~/.radssh_config` or on the command line (`--keyword=value`). Print the template with `python -m radssh.config`.

### I keep getting "Unable to verify host key"

By default RadSSH prompts before trusting a host whose key is not in `~/.ssh/known_hosts` (it refuses only when `StrictHostKeyChecking yes` is set). Run `ssh <host>` once to record the key. For other choices, see [Explanation → Host key verification](../explanation/host-key-verification.md).

### Plugins failed to load

Plugins are optional. A load failure is a warning, not an error. Use `python -m radssh.plugins list` to see which failed and why; this command itself fails on stock Python 3.12 or later (the loader imports `imp`, which the standard library removed — see [CLI modules](cli-modules.md)). Install the missing dependency, or add the plugin name to `disable_plugins`.

## Authentication

### Can I use SSH keys instead of passwords?

Yes. RadSSH uses keys first (`~/.ssh/id_*`, `IdentityFile` in `~/.ssh/config`, and ssh-agent). It then falls back to a password.

### Can I set a saved password in ~/.radssh_config?

No. Passwords must live in the AuthFile (`~/.radssh_auth`). Prefer PKCS-OAEP-encrypted passwords via the `radssh.pkcs` utility.

### Can I set a saved password in the AuthFile?

Yes. Use plaintext (insecure) or `PKCSOAEP` entries (recommended). Run `python -m radssh.pkcs "<password>"` to encrypt (quote the placeholder).
