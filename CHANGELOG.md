# Changelog

A concise index of what changed, in [Keep a Changelog](https://keepachangelog.com) shape. The detailed record — every entry with file references, evidence, and rationale — lives in [RELEASE_NOTES.md](RELEASE_NOTES.md); each section here links into it rather than duplicating it.

## Unreleased — HorseradSSH fork work

Work on top of the 1.3.0 baseline. Nothing here is tagged yet: `version_info` still reports 1.3.0, git tags stop at `v1.1.2`, and nothing has been published to PyPI — the version for the first fork release is the maintainer's call (the roadmap tracks the 2.0 candidates).

- **Security and trust:** the deprecated `radssh.hostkey` module removed; `known_hosts` reads ed25519, all ecdsa curves, and OpenSSH certificate lines under test; `*sh` runs without a shell; `KnownHosts.save()` writes 0600; group/world-reachable auth files refused; VCR variable files parsed with `ast.literal_eval`; ANSI only where a terminal renders it.
- **Security review (PoC-verified, P0–P2 fixed):** `@revoked` keys were **accepted** and are now refused under any `StrictHostKeyChecking`; `@cert-authority` refuses outright (paramiko cannot validate CAs — verified live, in the record); `*push`/`*run` can no longer execute unverified bytes at a predictable path — random destination suffix, failed puts never execute. Follow-ups: descriptor-based `save()` (symlinks still followed, pinned by test), 0700/0600 session artifacts, `ssh-rsa` dropped from the host-key fallback, trust-boundary language in the docs, fleet script labeled test-only. Detail: [RELEASE_NOTES → Security review](RELEASE_NOTES.md#security-review).
- **No controlling terminal:** `*pushkey`'s comment tag and `LocalCommand`'s `%u` used `os.getlogin()`, which raises `ENOTTY` on CI runners, cron, and containers — it failed all four CI matrix legs. Both use `getpass.getuser()` now, pinned by a regression test.
- **Connect retry:** bounded, jittered retries for transient connect failures (`connect.retries`, `connect.retry_delay`); host-key and credential failures are never retried, only named. New `*retry` reconnects hosts dropped mid-session; `Cluster.failure_reasons()` backs a `Reasons:` line in the connect summary.
- **Reliability and review fixes:** failed jobs no longer take down their readers; plugin leaks, alias deadlocks, and console/dispatcher nits fixed. A line-by-line pass closed a re-authentication loop, a raw-terminal leak on Ctrl-C in `*tty`, an index race in `known_hosts`, an infinite poll loop, `%mux%` skipping every mux host, half-applied `*quota`, and a CIDR expansion footgun; sixteen drifted documentation claims were corrected across four passes; the suite was reorganized by module and `test_config.py` grown to pin the settings contract.
- **New behavior:** `Cluster.settings()` context managers restore temporary overrides; `run_command(..., initial_input=)` feeds command stdin, which makes `sudo` work without a remote tty.
- **Result model and `*push`:** frozen per-host `HostResult` plus `Cluster.results()`; `*push` (alias `*run`) hardened on the sftp plugin with per-host reporting, sha256 header, session logging, and cleanup by default.
- **Fleet-scale testing (podman, 10/100/1000 hosts):** three defects found and fixed — `KnownHosts.save()` fchmod'd a `/dev/null` known_hosts and killed every connection; the harness declared readiness before sshd could handshake, making a cold 1000-host run look like 915 dropped products; the fixed-size console queue silently discarded 76% of output at 1000 hosts (now 4 items per host, with a dropped-lines notice). Post-fix: 100% connect at all three scales, 100,000/100,000 lines delivered.
- **All 43 star commands proven:** 23 gained unit tests; `make sweep` drives the suite over real SSH with per-command effect assertions — **43 PASS / 0 FAIL / 1 SKIP / 3 WARN** at 10 and 50 hosts, `*tty` included under a real pty. The sweep found three defects: `*propagate` split `user@host:port:/path` on the wrong colon, `*banner` read the auth banner OpenSSH never sends (starving `*grep`/`*match` of content), and `*push`/`*run` wrapped scripts in `bash -c` on bash-less hosts (now `sh -c`). The `*sftp` false-failures are a shared-filesystem test-topology race, not a product bug — control experiments in the record.
- **Tooling and CI:** `pyproject.toml` + `uv` + lockfile; pytest at **225 passed / 1 skipped** across a Python 3.14/3.15 × Paramiko 4/5 matrix; blocking mypy; the full pre-commit suite **plus actionlint**; `make coverage` (branch-aware, currently 57% — a map of gaps, deliberately ungated); a packaging job that asserts the plugin tree, install-smoke-tests the wheel, and uploads dists as artifacts; `v*` tag builds guarded to the built version (both paths exercised with throwaway tags); action majors bumped to current (Node 24 era).
- **Documentation:** the full Diátaxis set under `docs/`, a second-pass audit with verified findings, planning documents for transport, features, runbooks, and Kubernetes, and one consolidated FAQ.

Detail: [RELEASE_NOTES.md → Unreleased](RELEASE_NOTES.md#unreleased).

## 1.3.0 — the baseline this fork builds on

Never tagged (git tags stop at `v1.1.2`) and never published to PyPI. Dropped Python 2 upstream, added ed25519 user authentication, single-host `auto_tty`, `ordered_placeholder`, the `ssh_config` setting, `*drop` with no arguments, URI-style `*add`, and `*result` redirection.

Detail: [RELEASE_NOTES.md](RELEASE_NOTES.md) (the pre-fork Features/Enhancements sections) and [Migration and roadmap](docs/explanation/migration-and-roadmap.md).

## 1.1.2 and earlier

The last releases of upstream RadSSH on PyPI — unmaintained, and the floor for Python 2 users (1.1.2 works on Python 3.3+; treat anything from this era as unmaintained).

Detail: [Migration and roadmap](docs/explanation/migration-and-roadmap.md).
