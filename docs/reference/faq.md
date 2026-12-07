# FAQ

## Project

### What's RadSSH?

A Python package that builds on Paramiko to give you a parallel shell-like environment: connect to dozens or hundreds of hosts, run commands in parallel, and get combined output.

### How do I install RadSSH?

From a checkout, with a Python 3.14 or newer interpreter:

```bash
uv venv && uv pip install .
```

`uv` reads `.python-version`; plain `pip install .` works too. The distribution isn't published to PyPI. See [Install how-to](../how-to/install.md).

### What Python versions does RadSSH support?

Python 3.14 or newer, with Paramiko 4 or 5—installers refuse anything older at install time. The exact matrix, including what older interpreters do, is in [Install how-to](../how-to/install.md#supported-python-versions). Python 2 was dropped in the 1.3.0 baseline, which shipped as the 2.0.0 release; version 1.1.2 is the last published release that runs on Python 2.

### Does RadSSH work on Windows?

No. RadSSH targets Linux and macOS: the shell imports `readline`, `fcntl`, and `termios` at startup, and Windows Python doesn't ship them. Run RadSSH inside Windows Subsystem for Linux (WSL) if your workstation runs Windows.

### What remote hosts can RadSSH connect to?

Linux, macOS, and other Unix hosts, plus Linux-based appliances and Cisco switches running Internetwork Operating System (IOS). Switches and similar devices may need explicit configuration—add the SSH server version string to `force_tty` (see the next question), and some devices need `try_auth_none=on`.

### Can I use wildcards for host names?

No direct expansion. Use bash expansion: `webfarm_{001..025}`, or pass a file with `cat hosts.txt`. Custom plugins can also translate names into hosts.

Connect arguments also accept a single IP address, a Classless Inter-Domain Routing (CIDR) network, or a fourth-octet glob (`192.0.2.5`, `192.0.2.0/24`, `203.0.113.100-120`). Keep networks small: a CIDR expands to every address in the range and RadSSH connects to each one. Networks larger than 65536 addresses (anything below `/16`) are refused with a message instead of expanded, so `192.0.2.0/8` is rejected rather than turned into 16 million connections.

### Does RadSSH work with Cisco or force10 switches?

Yes. Switches needing a tty are detected by the `force_tty` setting (default: `Cisco,force10networks`). For other switches, add the SSH server version string to `force_tty`.

## Shell

### Why doesn't `exit` work?

`exit` is run as a remote command on every host. It doesn't exit the RadSSH session. To exit, use `*exit` or Ctrl-D. To see RadSSH report the remote return codes, try `exit 1`—with no arguments `exit` succeeds everywhere and reports nothing.

### Can I run `sudo`?

Yes. When a command line starts with `sudo`, the shell prompts once, locally, for the sudo password and feeds it to every host's stdin. `sudo -S` is inserted automatically when the line doesn't already use it. Press Enter instead of typing a password to feed nothing, for `NOPASSWD` setups. The password travels over each host's encrypted channel stdin: it never appears in the remote process list, in a file, or in the session log.

Two limits: a compound line with several `sudo` prompts gets only the first password answered (one prompt per command line). Hosts connected through a persistent `force_tty` session are skipped with a console message—their line discipline would echo the password back into the captured output. Use `*tty` there. A `requiretty` rule in sudoers is sudo policy and still applies.

### How do I change my configuration settings?

All settings can be set in `~/.radssh_config` or on the command line (`--keyword=value`). A settings file isn't mandatory: anything you can put in the file can also be passed on the command line. Keep a file only when you tire of repeating the same options. Print the template with `python -m radssh.config`, or edit the file interactively with `python -m radssh.setup`.

### Can I change the username RadSSH uses for login?

Yes. The default resolves `$SSH_USER` first, then `$USER` or `$USERNAME`, then the OS-reported login (`getpass`). Override it with `username=<name>` in `~/.radssh_config` or `--username=<name>` on the command line. RadSSH also honors `User` from `~/.ssh/config` for each connection.

### I keep getting "Host key verification failed"

By default RadSSH prompts before trusting a host whose key isn't in `~/.ssh/known_hosts` (it refuses only when `StrictHostKeyChecking yes` is set). Run `ssh <host>` once to record the key, or relax `StrictHostKeyChecking` in `~/.ssh/config`—that trades some security for convenience. For the full picture, see [Explanation → Host key verification](../explanation/host-key-verification.md) and [How-to → Secure credentials](../how-to/secure-credentials.md).

### Plugins didn't load

Plugins are optional. A load failure is a warning, not an error. Use `python -m radssh.plugins list` to see which failed and why. Most failures mean a plugin needs a Python module that's not installed—the bundled plugins need only the standard library, while third-party plugins can depend on anything. Install the missing dependency, or add the plugin name to `disable_plugins`.

## Authentication

### Can I use SSH keys instead of passwords?

Yes. RadSSH uses keys first (`~/.ssh/id_*`, `IdentityFile` in `~/.ssh/config`, and ssh-agent). It then falls back to a password.

### Can I use GSSAPI (Kerberos) authentication?

No. Paramiko 5.0.0 removed its GSSAPI support entirely (the implementation rested on the Secure Hash Algorithm (SHA), specifically SHA-1). RadSSH is verified on Paramiko 5.1.0—there is nothing to offer. The declared range (`paramiko>=4,<6`) still allows 4.x, where GSSAPI exists, but it's untested here (no Key Distribution Center (KDC) fixture) and was deliberately not wired up. Use SSH keys or passwords instead.

### Can I set a saved password in ~/.radssh_config?

No. Passwords must live in the AuthFile (`~/.radssh_auth`). Prefer passwords encrypted with Public Key Cryptography Standards (PKCS) Optimal Asymmetric Encryption Padding (OAEP), via the `radssh.pkcs` utility.

### Can I set a saved password in the AuthFile?

Yes. Use plaintext (insecure) or `PKCSOAEP256` entries (recommended). Run `python -m radssh.pkcs "<password>"` to encrypt (quote the placeholder). The legacy `PKCSOAEP` type still works for reading existing entries.
