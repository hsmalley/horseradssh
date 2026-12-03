# FAQ

## Project

### What is RadSSH?

A Python package that builds on Paramiko to give you a parallel shell-like environment: connect to dozens or hundreds of hosts, run commands in parallel, and get consolidated output.

### How do I install RadSSH?

From a checkout, run `uv venv && uv pip install .` (uv reads `.python-version`) or `pip install .` on a Python 3.14 or newer interpreter. The distribution is not published to PyPI. See [Install how-to](../how-to/install.md).

### What Python versions does RadSSH support?

Python 3.14 or newer, with Paramiko 4 or 5 — declared in `pyproject.toml` (`requires-python = ">=3.14"`, `paramiko>=4`) and refused at install time otherwise. The exact matrix, including what older interpreters do, is in [Install how-to](../how-to/install.md#supported-python-versions). Python 2 was dropped in 1.3.0; version 1.1.2 is the last release that runs on Python 2.

### Does RadSSH work on Windows?

Yes. Since 1.1.2, Windows is supported via `colorama`, which adapts the console formatting to Windows console output.

### What remote hosts can RadSSH connect to?

Linux, macOS, and other Unix hosts, plus Linux-based appliances and Cisco IOS switches. Switches and similar devices may need explicit configuration — add the SSH server version string to `force_tty` (see the next question), and some devices need `try_auth_none=on`.

### Can I use wildcard host names?

No direct expansion. Use bash expansion: `webfarm_{001..025}`, or pass a file with `cat hosts.txt`. Custom plugins can also translate names into hosts.

Connect arguments also accept a single IP address, a CIDR network, or a fourth-octet glob (`10.0.0.5`, `10.0.0.0/24`, `192.168.65.100-120`). Keep networks small: a CIDR expands to every address in the range and RadSSH attempts a connection to each one, so `10.0.0.0/8` means over 16 million connection attempts.

### Does RadSSH work with Cisco or force10 switches?

Yes. Switches needing a tty are detected by the `force_tty` setting (default: `Cisco,force10networks`). For other switches, add the SSH server version string to `force_tty`.

## Shell

### Why doesn't `exit` work?

`exit` is run as a remote command on every host. It does not exit the RadSSH session. To exit, use `*exit` or Ctrl-D. To see RadSSH report the remote return codes, try `exit 1` — with no arguments `exit` succeeds everywhere and reports nothing.

### Can I run `sudo`?

Yes. When a command line starts with `sudo`, the shell prompts once, locally, for the sudo password and feeds it to every host's stdin — `sudo -S` is inserted automatically when the line does not already use it. Press Enter instead of typing a password to feed nothing, for `NOPASSWD` setups. The password travels over each host's encrypted channel stdin: it never appears in the remote process list, in a file, or in the session log.

Two limits: a compound line with several `sudo` prompts gets only the first password answered (one prompt per command line), and hosts connected through a persistent `force_tty` session are skipped with a console message — their line discipline would echo the password back into the captured output; use `*tty` there. A `requiretty` rule in sudoers is sudo policy and still applies.

### How do I change my configuration settings?

All settings can be set in `~/.radssh_config` or on the command line (`--keyword=value`). A settings file is not mandatory: anything you can put in the file can also be passed on the command line, so keep a file only when you tire of repeating the same options. Print the template with `python -m radssh.config`.

### Can I change the username RadSSH uses for login?

Yes. The default is `$USER` (or `$SSH_USER` when set). Override it with `username=<name>` in `~/.radssh_config` or `--username=<name>` on the command line. RadSSH also honors `User` from `~/.ssh/config` for each connection.

### I keep getting "Unable to verify host key"

By default RadSSH prompts before trusting a host whose key is not in `~/.ssh/known_hosts` (it refuses only when `StrictHostKeyChecking yes` is set). Run `ssh <host>` once to record the key, or relax `StrictHostKeyChecking` in `~/.ssh/config` — that trades some security for convenience. For the full picture, see [Explanation → Host key verification](../explanation/host-key-verification.md) and [How-to → Secure credentials](../how-to/secure-credentials.md).

### Plugins failed to load

Plugins are optional. A load failure is a warning, not an error. Use `python -m radssh.plugins list` to see which failed and why. Most failures mean a plugin needs a Python module that is not installed — the bundled plugins need only the standard library, while third-party plugins can depend on anything. Install the missing dependency, or add the plugin name to `disable_plugins`.

## Authentication

### Can I use SSH keys instead of passwords?

Yes. RadSSH uses keys first (`~/.ssh/id_*`, `IdentityFile` in `~/.ssh/config`, and ssh-agent). It then falls back to a password.

### Can I use GSSAPI (Kerberos) authentication?

Only under specific, verifiable conditions — set `gssapi=on` and all of these must hold:

- **The installed Paramiko still has GSSAPI.** Paramiko 5.0.0 removed it outright (its implementation was SHA-1 based); Paramiko 4.x has it. RadSSH supports both lines, so on Paramiko 5 GSSAPI cannot work at all — RadSSH logs that and continues with the other authentication methods.
- **A GSSAPI provider is installed:** the python `gssapi` module (`pip install gssapi`) on POSIX; Windows SSPI needs no extra module.
- **The server offers `gssapi-with-mic`**, and the GSS target name resolves — set `HostName` in `~/.ssh/config` for aliased hosts, since paramiko expands it for the Kerberos lookup.

With `gssapi=on`, `gssapi-with-mic` is tried first where the server advertises it; every failure logs why and falls through to keys and passwords. **Not verified end-to-end:** the test suite covers feature detection, the opt-in gate, and the attempt itself against a fake transport — there is no KDC fixture, so an actual Kerberos exchange has not been run.

### Can I set a saved password in ~/.radssh_config?

No. Passwords must live in the AuthFile (`~/.radssh_auth`). Prefer PKCS-OAEP-encrypted passwords via the `radssh.pkcs` utility.

### Can I set a saved password in the AuthFile?

Yes. Use plaintext (insecure) or `PKCSOAEP` entries (recommended). Run `python -m radssh.pkcs "<password>"` to encrypt (quote the placeholder).
