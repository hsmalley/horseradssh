# Changelog

A concise index of what changed, in [Keep a Changelog](https://keepachangelog.com) shape. The detailed record — every entry with file references, evidence, and rationale — lives in [RELEASE_NOTES.md](RELEASE_NOTES.md); each section here links into it rather than duplicating it.

## Unreleased — HorseradSSH fork work

Work on top of the 1.3.0 baseline. Nothing here is tagged yet: `version_info` still reports 1.3.0, git tags stop at `v1.1.2`, and nothing has been published to PyPI. The version number for the first fork release is the maintainer's call (the roadmap tracks the 2.0 candidates).

- **Security and trust:** the deprecated `radssh.hostkey` module is removed; `known_hosts` reads ed25519, all ecdsa curves, and OpenSSH certificate lines, with verification test coverage; `*sh` runs without a shell (`subprocess.run` on an explicit argument list); `KnownHosts.save()` writes 0600; the auth file is refused when group- or world-reachable; the VCR variable file is read with `ast.literal_eval`; ANSI escapes are only written where a terminal renders them.
- **Reliability:** failed jobs no longer take down their readers (ordered output, `*grep`/`*match`/`*lines`/`*words`, the jumpbox path, the API sample); plugin resource leaks, tab-completion cleanup, alias-loading crashes and deadlocks, console/dispatcher thread nits, and unbound-variable crashes are fixed; partial `Cluster` defaults are filled from built-ins.
- **Code review:** a line-by-line pass fixed a missing `break` that could re-authenticate a live transport, a raw-terminal leak on Ctrl-C in `*tty`, an index-before-append race in `known_hosts`, an infinite loop when result polling fails, `%mux%` substitution that skipped every mux host, half-applied `*quota` values, and a CIDR expansion footgun; `exec_command` gained direct test coverage, sixteen drifted documentation claims were corrected across the four passes, the scale benchmark's authfile was chmod'd so the fork's own permission check accepts it, and the planning documents were realigned with the shipped tree. The test suite was reorganized by module (`test_phase0` dissolved into per-module files) with six redundant tests cut, and `test_config.py` grew from one test to eleven to pin the settings-loading contract (146 total).
- **New behavior:** `Cluster.settings()` context managers restore temporary overrides; `run_command(..., initial_input=)` feeds command stdin, which makes `sudo` work without a remote tty.
- **Result model:** `radssh.results.HostResult` — a frozen per-host record (`ok`/`failed`/`unreachable` with output, timings, and error text as fields) derived from `JobSummary`, plus `Cluster.results()` to map `last_result`; the base for `*push` and runbooks (feature-plan sequencing step 1, shipped).
- **`*push`:** script push-and-run hardened on the existing `sftp` plugin — per-host `ok`/`failed`/`unreachable` report on the result model, sha256 header, session-log output, cleanup by default (`--keep` retains); `*push` primary, `*run` alias (feature-plan sequencing step 2, shipped).
- **Tooling and CI:** `pyproject.toml` + `uv` with a lockfile, a pytest suite (with a Python 3.14/3.15 × Paramiko 4/5 matrix in GitHub Actions), blocking `mypy`, and the full pre-commit suite in CI.
- **Documentation:** the full Diátaxis set under `docs/`, a second-pass audit with verified findings, planning documents for transport, features, runbooks, and Kubernetes, and one consolidated FAQ.

Detail: [RELEASE_NOTES.md → Unreleased](RELEASE_NOTES.md#unreleased).

## 1.3.0 — the baseline this fork builds on

Never tagged (git tags stop at `v1.1.2`) and never published to PyPI. Dropped Python 2 upstream, added ed25519 user authentication, single-host `auto_tty`, `ordered_placeholder`, the `ssh_config` setting, `*drop` with no arguments, URI-style `*add`, and `*result` redirection.

Detail: [RELEASE_NOTES.md](RELEASE_NOTES.md) (the pre-fork Features/Enhancements sections) and [Migration and roadmap](docs/explanation/migration-and-roadmap.md).

## 1.1.2 and earlier

The last releases of upstream RadSSH on PyPI — unmaintained, and the floor for Python 2 users (1.1.2 works on Python 3.3+; treat anything from this era as unmaintained).

Detail: [Migration and roadmap](docs/explanation/migration-and-roadmap.md).
