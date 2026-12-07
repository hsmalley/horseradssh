# Migration and roadmap

HorseradSSH is a fork of RadSSH because upstream stopped receiving updates; this page records the 1.3.0 baseline the fork was built on, what's deprecated, and where HorseradSSH is headed. The current release is 2.2.2: `CHANGELOG.md` carries the itemized record and `RELEASE_NOTES.md` the highlights.

## 1.3.0 baseline (never released)

Never tagged and never published. The fork shipped this baseline as the 2.0.0 release, so the changes below reached users there.

- Dropped Python 2 support. That release declared a Python 3.5+ floor. The pre-fork code ran on Python 3.10 and 3.11, while the HorseradSSH tree requires Python 3.14+ (see [Compatibility notes](#compatibility-notes)).
- Added ed25519 key support.
- Single-host `auto_tty=on` to jump straight into `*tty` mode.
- `ordered_placeholder` option for ordered output mode.
- Removed RSA-1 known-hosts entries (long unsupported by OpenSSH).
- New `ssh_config` setting to override the OpenSSH config path.
- `*drop` with no arguments drops inactive hosts.
- `*add` handles URI-style `user@host:port`.
- `*result` supports `>` and `>>` for saving to a local file.

## 1.x → 2.0 (landed)

- ~~`radssh.hostkey` module will be removed.~~ Removed in the HorseradSSH fork. Use `radssh.known_hosts` (already the default).
- ~~`include_agent` and `include_userkeys` parameters to `AuthManager` will be removed.~~ Removed after 2.0.0. Use `~/.ssh/config` (`IdentitiesOnly`, `IdentityFile`).
- ~~Sphinx documentation tree will be removed (legacy reStructuredText pages).~~ Removed in the HorseradSSH fork.
- ~~`install` script will be removed.~~ Removed in the HorseradSSH fork.

## 1.1.x and earlier

- Python 2 support was dropped in the 1.3.0 baseline, which shipped as the 2.0.0 release. For Python 2, use version 1.1.2.
- `hostkey.verify` and `hostkey.known_hosts` are obsolete. Use OpenSSH config (`StrictHostKeyChecking`, `UserKnownHostsFile`).

## Modernization status

- ~~`netaddr` → `ipaddress`~~ Replaced by the stdlib `ipaddress` module.
- ~~CI pipeline~~ Delivered: GitHub Actions runs ruff, mypy, and the pytest suite across a Python 3.14/3.15 x Paramiko 4/5 matrix. A packaging check and the full pre-commit hook suite run on every pull request.
- ~~Mark `hostkey.py` deprecated~~ Warned since 1.1, removed in the fork.
- ~~Remaining modernization items~~ Delivered: `*sh` runs `subprocess.run` on an explicit argument list (`$SHELL`, falling back to `bash`), and `KnownHosts.save()` writes 0600. `AuthManager.read_auth_file` refuses a group- or world-accessible authfile on Portable Operating System Interface (POSIX) systems—warning, then the non-fatal skip a missing file gets.
- All modernization items are closed; `CHANGELOG.md` carries the itemized record and `RELEASE_NOTES.md` the release highlights.

## Optional transport back end (decided 2026-12-07)

Paramiko stays the default and the floor. Mitogen becomes an explicit per-session opt-in for workloads past the measured crossover: ~21-22 commands per session, flat from N=1000 to N=2000, with per-host fallback by pre-flight `command -v python3`. What it costs and buys per host on the spike: ~6 PID and ~18.4 MB. The envelope stays N=1000—where the 4 MiB `quota.bytes` default bounds a session at 4 GiB—so this path claims nothing above N=2000, and the spike's N=5000 target-memory run is retired with that claim. Scope landed as exec + streaming first, both measured and gated. File transfer landed as a per-host `paramiko` dial—`paramiko` stays the transfer floor whatever the setting—and Mitogen's own `sudo`/`via`/`kubectl` Router methods stayed unused: local sudo doesn't apply to remote fleet targets, jumping is RadSSH's own `paramiko` jumpbox, and kubectl was the deferred Kubernetes item. The seam is `TransportBackend` in `radssh/ssh.py`; the acceptance criteria all closed and are recorded in `CHANGELOG.md`, and `benchmarks/mitogen_spike.py` is the harness behind every number here.

Teardown: the back end owes every target's interpreter a deterministic exit path—the broker's ssh children would otherwise depend on noticing their dead master, which they didn't in the spike's SIGTERM kill (79 orphaned python3 processes left behind). Construction arms both `atexit` for every interpreter exit and SIGTERM/SIGHUP—whose default action skips `atexit`—as an exit that reaches it. A SIGKILL can't be handled: cleanup then rides entirely on the orphaned children. Measured by `benchmarks/mitogen_spike.py --mode lifetime`, which sends SIGTERM to a connected control node over a live fleet and counts the fleet's live interpreters against their baseline.

## Deferred work and known gaps

The open-work list (`docs/TODO.md`) holds work in flight. Items that are neither open nor closed live here instead, so a reader sent by a reference page finds a record rather than a dead end.

- **Missing host-key types.** `sk-ecdsa-*` and `sk-ssh-ed25519@openssh.com` lines stay unreadable, and an `@cert-authority` line can't be validated: paramiko ships no key classes for the security-key variants and no CA-signature API. Support waits on paramiko, so nothing is scheduled. [Host key verification](host-key-verification.md) records what each mode does with such a line today.
- **MCP server.** Wish-listed and deferred (recorded 2026-12-02; the planning page that carried it left the tree 2026-12-07, history in git): it isn't scheduled, and whether it ships in-tree or as a separate package stays undecided. `radssh.results.HostResult` is the result model such an agent front end would read.

## Compatibility notes

- Verified on Python 3.14 and 3.15 with Paramiko 5.1.0; the supported range is Python 3.14+ with Paramiko 4 or 5, declared in `pyproject.toml` (`requires-python`, `paramiko>=4,<6`).
- Pre-modernization checkouts (the audit's subject) don't run on Python 3.12+ or Paramiko 4/5: they import `imp` and read `paramiko.__version_info__`/`DSSKey`. Those fixes were the first modernization work in this fork.
- Older 1.x versions work on Python 3.3+ and should be considered unmaintained.
