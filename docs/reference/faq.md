# FAQ

> This page overlaps `FAQ.md` at the repo root. Both are maintained pending consolidation into a single page.

## Project

### What is RadSSH?

A Python package that builds on Paramiko to give you a parallel shell-like environment: connect to dozens or hundreds of hosts, run commands in parallel, and get consolidated output.

### How do I install RadSSH?

From a checkout, run `uv venv && uv pip install .` (uv reads `.python-version`) or `pip install .` on a Python 3.14 or newer interpreter. The distribution is not published to PyPI. See [Install how-to](../how-to/install.md).

### What Python versions does RadSSH support?

Python 3.14 or newer, with Paramiko 4 or 5 — declared in `pyproject.toml` (`requires-python = ">=3.14"`, `paramiko>=4`) and refused at install time otherwise. The exact matrix, including what older interpreters do, is in [Install how-to](../how-to/install.md#supported-python-versions). Python 2 was dropped in 1.3.0; version 1.1.2 is the last release that runs on Python 2.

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

Plugins are optional. A load failure is a warning, not an error. Use `python -m radssh.plugins list` to see which failed and why. Install the missing dependency, or add the plugin name to `disable_plugins`.

## Authentication

### Can I use SSH keys instead of passwords?

Yes. RadSSH uses keys first (`~/.ssh/id_*`, `IdentityFile` in `~/.ssh/config`, and ssh-agent). It then falls back to a password.

### Can I set a saved password in ~/.radssh_config?

No. Passwords must live in the AuthFile (`~/.radssh_auth`). Prefer PKCS-OAEP-encrypted passwords via the `radssh.pkcs` utility.

### Can I set a saved password in the AuthFile?

Yes. Use plaintext (insecure) or `PKCSOAEP` entries (recommended). Run `python -m radssh.pkcs "<password>"` to encrypt (quote the placeholder).
