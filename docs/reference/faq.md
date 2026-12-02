# FAQ

> This is the fact-checked version of the FAQ. The original `FAQ.md` at the repo root contains stale Python 2.6-era answers and is scheduled for removal.

## Project

### What is RadSSH?

A Python package that builds on Paramiko to give you a parallel shell-like environment: connect to dozens or hundreds of hosts, run commands in parallel, and get consolidated output.

### How do I install RadSSH?

Use `pip install radssh` (from PyPI) or `pip install .` (from a checkout). See [Install how-to](../how-to/install.md).

### What Python versions does RadSSH support?

1.3.0 requires Python 3.5+. Use Python 3.10+ for modern support. Python 2 is not supported. For Python 2, install version 1.1.2.

### Does RadSSH work on Windows?

Yes. Since 1.1.2, Windows is supported via `colorama`.

### Can I use wildcard host names?

No direct expansion. You can leverage bash: `webfarm_{001..025}` or `cat hosts.txt`. Custom plugins can also translate names into hosts.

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

RadSSH refuses to communicate with hosts not in `~/.ssh/known_hosts` by default. Run `ssh <host>` once to refresh it. For other choices, see [Explanation → Host key verification](../explanation/host-key-verification.md).

### Plugins failed to load

Plugins are optional. A load failure is a warning, not an error. Use `python -m radssh.plugins list` to see which failed and why. Install the missing dependency, or add the plugin name to `disable_plugins`.

## Authentication

### Can I use SSH keys instead of passwords?

Yes. RadSSH uses keys first (`~/.ssh/id_*`, `IdentityFile` in `~/.ssh/config`, and ssh-agent). It then falls back to a password.

### Can I set a saved password in ~/.radssh_config?

No. Passwords must live in the AuthFile (`~/.radssh_auth`). Prefer PKCS-OAEP-encrypted passwords via the `radssh.pkcs` utility.

### Can I set a saved password in the AuthFile?

Yes. Use plaintext (insecure) or `PKCSOAEP` entries (recommended). Run `python -m radssh.pkcs <password>` to encrypt.
