# Host key verification

How RadSSH verifies remote host keys, and why it does not auto-accept.

## Standard OpenSSH behavior

RadSSH follows the same model as the OpenSSH client:

- The OpenSSH config file (default `~/.ssh/config`) is read.
- `StrictHostKeyChecking` controls the verification mode.
- `UserKnownHostsFile` (or the global `GlobalKnownHostsFile`) provides the file to use.
- The `known_hosts` file is the trust record of every host RadSSH has connected to.

## Modes

| Mode | Behavior |
|------|----------|
| `yes` / `ask` | Accept known keys; prompt on unknown. Prompts are queued (not interactive in non-tty mode). |
| `no` / `accept-new` | Accept new keys, reject modified known keys. |
| `off` / `accept-new` (equivalent) | Accept everything (equivalent to OpenSSH `accept-new`). |

The exact mode is controlled by `StrictHostKeyChecking` in the OpenSSH config, not by a RadSSH setting. The 1.x `hostkey.verify` setting is **obsolete** and ignored.

## Why RadSSH does not auto-accept

Host key trust is the foundation of SSH security. Auto-accepting a new key makes it indistinguishable from a man-in-the-middle attack. RadSSH defaults to `StrictHostKeyChecking yes` (or `ask`) rather than `no`.

## The `accept_new` mode

Setting `StrictHostKeyChecking accept-new` is a reasonable choice for development:

- New keys are accepted automatically (with a warning in the session summary).
- Modified keys are rejected.
- Known-key mismatches are fatal.

This is the only safe mode for unattended clusters.

## The `hostkey.verify` setting

This is obsolete. Passing `hostkey.verify=accept_new` prints a warning and is ignored. The replacement is `StrictHostKeyChecking` in `~/.ssh/config`.

## Known limitations

The parser in `radssh/known_hosts.py:386-395` reads three key types: `ssh-rsa`, `ssh-dss`, and `ecdsa-sha2-nistp256`. Every other line in `~/.ssh/known_hosts` is unreadable, including:

- `ssh-ed25519` and the security-key variants `sk-ecdsa-*` / `sk-ssh-ed25519@openssh.com`
- `ecdsa-sha2-nistp384` and `ecdsa-sha2-nistp521`
- Certificate key types (`*-cert-v01@openssh.com`)
- `ssh-dss` on Paramiko 4 and 5, where the DSA key class no longer exists

`KnownHosts.load()` logs one line per unreadable entry — `Skipping unloadable key line (<file>:<line>): <type> ...` — at the `DEBUG` level, so the message is invisible at the default log level.

What happens to a host whose only pinned key is unreadable:

| `StrictHostKeyChecking` | Behaviour |
|-------------------------|-----------|
| `yes` | `verify_transport_key` raises `Missing known_hosts entry for: <host>`, `radssh/ssh.py:264-272` logs `Unable to verify host key for <host>`, and the connection fails. |
| `ask` (default) | RadSSH prompts you to accept the key, and `KnownHosts.add()` appends a new entry. The pinned entry stays unreadable, so the prompt repeats on the next session and the file grows a duplicate line. |
| `no` / `accept-new` / `off` | No verification, so no symptom. |

RadSSH also replaces the negotiated key-type preference list with `ecdsa-sha2-nistp256,ssh-rsa,ssh-dss` (or your `HostKeyAlgorithms` setting) when a host yields no readable entries (`radssh/ssh.py:253-260`). The server therefore offers a key type other than the one you pinned.

To verify a file's parseable entries:

```bash
python -c "from radssh.known_hosts import KnownHosts, logging; logging.basicConfig(level='DEBUG'); print(len(KnownHosts('$HOME/.ssh/known_hosts').host_keys))"
```

Ed25519 works for *client* authentication (`radssh/authmgr.py:132-158`). The limitation applies to host keys only. Adding the missing key types is tracked in [Explanation → Migration and roadmap](migration-and-roadmap.md).

## The `known_hosts.py` module

The supported host-key handling code lives in `radssh/known_hosts.py`. It reads and writes OpenSSH-compatible known_hosts files with per-host matching and wildcard support. The older `radssh/hostkey.py` module is legacy and is not used in current versions.
