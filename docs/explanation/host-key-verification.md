# Host key verification

How RadSSH verifies remote host keys, and why it doesn't accept keys automatically.

## Standard OpenSSH behavior

RadSSH follows the same model as the OpenSSH client:

- The OpenSSH config file (default `~/.ssh/config`) is read.
- `StrictHostKeyChecking` controls the verification mode.
- `UserKnownHostsFile` (or the global `GlobalKnownHostsFile`) provides the file to use.
- The `known_hosts` file is the trust record of every host RadSSH has connected to.

RadSSH reads that file and applies the mode; it doesn't maintain a separate trust database of its own.

## Modes

Four values get their own branch - `yes`, `accept-new`, `no`, and `off` - and every other value (the default is `ask`) falls through to the prompt path:

| Mode                                 | Behavior                                                                                                                                                                                                                                                                                                                                           |
| ------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `yes`                                | Refuse any host whose key isn't already recorded. Never prompts—an unknown key raises `Missing known_hosts entry for: <host>` and the connection fails.                                                                                                                                                                                            |
| `accept-new`                         | Record a key for a host with **no** `known_hosts` entry, without prompting - OpenSSH's accept-new. A host already pinned under a _different_ key type is refused: the offered key is a changed key, not a new host, so an attacker who forces a different host-key algorithm can't extend a pin.                                                   |
| `no`, `off`                          | Record new keys without prompting, including a new key type for a pinned host (changed keys proceed, matching OpenSSH's `no`). Known-key same-type mismatches still fail validation: RadSSH is deliberately stricter than OpenSSH here, where `off` skips checks entirely.                                                                         |
| Anything else (the default is `ask`) | Prompt you to accept a key that has no record of its type—including a different type for an already-pinned host. OpenSSH treats that case as a changed key and refuses instead of prompting; RadSSH asks. A same-type line that exists but doesn't match is rejected as a conflict, not offered for acceptance. Unrecognized values land here too. |

The exact mode is controlled by `StrictHostKeyChecking` in the OpenSSH config, not by a RadSSH setting. The 1.x `hostkey.verify` setting is **obsolete** and ignored.

A host can carry more than one line of the same key type (a rotation leftover, an `ssh-keyscan` append). Every same-type entry is checked before a conflict is declared: the offered key verifies if any recorded line matches it, whatever the order the lines sit in. `conflicting entry` means a same-type line exists but none matched—the changed-key case.

## Why RadSSH prompts instead of accepting automatically

Host key trust is the foundation of SSH security: a key accepted automatically is indistinguishable from a man-in-the-middle attack. For that reason, RadSSH defaults to `StrictHostKeyChecking ask`, which prompts before recording a new key.

Answering `a` (accept every key after this one) sets a process-wide flag: every later host key in the same process is recorded without asking. A new shell session resets it at startup (`radssh_shell_main`), so the scope is one session for the shell. API users who embed `Cluster` share one flag for the life of the process - don't leave `a` armed across connects to hosts you haven't verified.

## The `hostkey.verify` setting

This is obsolete. Passing `hostkey.verify=accept_new` prints a warning and is ignored. The replacement is `StrictHostKeyChecking` in `~/.ssh/config`.

## Known limitations

The parser in `radssh/known_hosts.py` reads `ssh-rsa`, `ssh-ed25519`, every `ecdsa-sha2-nistp*` curve, and OpenSSH certificate lines (`*-cert-v01@openssh.com`—the embedded key loads, so a cert-pinned host compares on the same name and fingerprint as its plain key).

ECDSA lines load with paramiko's `validate_point=False`: curve-point validation is skipped as a load-time speed trade-off for local trust files. At the load site, the comment records the same reason.

Lines that remain unreadable:

- `ssh-dss` on Paramiko 4 and 5, where the Digital Signature Algorithm (DSA) key class no longer exists
- Security-key variants `sk-ecdsa-*` / `sk-ssh-ed25519@openssh.com` (paramiko has no key classes for them)
- `@cert-authority` entries load, but certificate authority (CA) chains can't be validated: paramiko exposes no CA-signature API. A connection matching such an entry is refused outright—fail-closed, with an error naming the marker. No fingerprint fallback ever consults the CA

`@revoked` entries are honored: the key they name is refused under any `StrictHostKeyChecking`, matching OpenSSH.

`KnownHosts.load()` logs one line per unreadable entry—`Skipping unloadable key line (<file>:<line>): <line> [<reason>]`—at the `ERROR` level, so the message shows at the default log level. The reason is what `from_line` worked out (`Unsupported key type`, `ssh-dss host keys require Paramiko with DSSKey support`, and others).

What happens to a host whose only pinned key is unreadable:

| `StrictHostKeyChecking`   | Behavior                                                                                                                                                                                            |
| ------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `yes`                     | `verify_transport_key` raises `Missing known_hosts entry for: <host>`, `connection_worker` logs `Host key verification failed for <host>: <reason>`, and the connection fails.                      |
| `ask` (default)           | RadSSH prompts you to accept the key, and `KnownHosts.add()` appends a new entry. The pinned entry stays unreadable, so the prompt repeats on the next session and the file grows a duplicate line. |
| `no`, `off`, `accept-new` | The unreadable line is invisible, so the host looks new: the offered key is recorded **without** prompting, and the file grows a duplicate line - the unreadable one stays.                         |

RadSSH also replaces the negotiated key-type preference list with `ssh-ed25519,ecdsa-sha2-nistp256` (or your `HostKeyAlgorithms` setting) when a host yields no readable entries. `ssh-rsa` is no longer offered, matching OpenSSH 8.8, which disabled host signatures based on the Secure Hash Algorithm (SHA), specifically SHA-1. A legacy host with only RSA keys needs an explicit `HostKeyAlgorithms`. As a result, the server offers a key type other than the one you pinned.

To check what a file parses, use the entry point the shell uses: the module-level `load()`. It substitutes an empty table when the file doesn't exist, and reloads when size or mtime changes. A key added by another tool mid-session then reaches the next verification. (`matching_keys` yields one `HostKeyEntry` per matching line, never tuples; the `KnownHosts(...)` constructor itself raises `FileNotFoundError` on a missing file.)

```bash
python -c "from radssh.known_hosts import load; print(list(load('$HOME/.ssh/known_hosts').matching_keys('web1.example.org')))"
```

Ed25519 works for _client_ authentication (see `radssh/authmgr.py`). The limitation applies to host keys only. Adding the missing host-key types is tracked in [Explanation → Migration and roadmap](migration-and-roadmap.md).

## The `known_hosts.py` module

The supported host-key handling code lives in `radssh/known_hosts.py`. It reads and writes OpenSSH-compatible known_hosts files with per-host matching and wildcard support. The older `radssh/hostkey.py` module was removed; it had been deprecated since 1.1 and nothing imported it.
