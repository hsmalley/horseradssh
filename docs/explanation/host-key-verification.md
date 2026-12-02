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

## The `known_hosts.py` module

The supported host-key handling code lives in `radssh/known_hosts.py`. It reads and writes OpenSSH-compatible known_hosts files with per-host matching and wildcard support. The older `radssh/hostkey.py` module is legacy and is not used in current versions.
