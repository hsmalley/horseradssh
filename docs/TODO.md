# RadSSH to-do list

Or at least "To Consider". Updated during the documentation audit.

## Done

- [x] Make use of Paramiko SSH config handling
- [x] Command Translation via Plugins
- [x] ECDSA key support
- [x] Diátaxis documentation set (tutorials, how-to, reference, explanation) in `docs/` — see [docs/README.md](README.md)
- [x] Third-audit critical fixes: `import radssh.authmgr` survives a stock OpenSSH-format key, history expansion (`!$`, `!999`) no longer kills a session, `Cluster.__init__` constructs `AuthManager` without arguments, and the dispatcher's `raise StopIteration` became a clean return (PEP 479)

## Pending

The audit ([audit.md](audit.md)) groups the remaining work into phases. The items below point at the phase that covers them.

- [x] **Phase 0 — import on a current Python:** replaced `imp` with `importlib` in the plugin loader, `paramiko.__version_info__` with `paramiko.__version__`, gated `paramiko.DSSKey` behind a shim in `radssh/authmgr.py` and `radssh/known_hosts.py`, added the missing `auto_tty` default to `radssh/config.py`, and fixed the `StarCommand` help-attribute fallback in `radssh/plugins/__init__.py`.
- [x] **Phase 1 — declare and install:** `pyproject.toml` with `requires-python` and the Paramiko floor, `.python-version`, `uv.lock`, a `dev` group, and package-location-based plugin discovery in `radssh/shell.py`, before any console script.
- [x] **Phase 2 — host keys and compatibility:** `ssh-ed25519`, all `ecdsa-sha2-nistp*` curves, and OpenSSH certificate lines in `HostKeyEntry.from_line` (`radssh/known_hosts.py`), algorithm-name reconciliation with the installed Paramiko (`limit_transport_algorithms` in `radssh/ssh.py`), and `ast.literal_eval` instead of `eval` for the VCR variable file (`radssh/plugins/vcr.py`).
- [x] **Phase 2 remainder — security hardening:** `*sh` runs `subprocess.run` on an explicit argument list (`$SHELL`, falling back to `bash`) instead of `os.system`, so no shell parses the line; `KnownHosts.save()` writes 0600 and tightens an existing file to it rather than keeping the process umask (`save_key_data` never existed — it is the only write path that lacked permission control); and `AuthManager.read_auth_file` refuses a group- or world-accessible authfile on POSIX — a warning naming the mode and the `chmod 600` fix, then the same non-fatal skip as a missing file.
- [x] **Phase 3 — tests and CI:** pytest tests for each defect above, then GitHub Actions with a Python matrix (3.14, 3.15) and a Paramiko matrix (4.x, 5.x), run under `uv`.
- [x] Make `mypy radssh/` clean — delivered; CI typecheck is blocking.
- [x] **Sphinx docs removal** — the Diátaxis markdown is the primary source of truth; the legacy `docs/source/` tree and its Makefile are removed.
- [x] Replace the `install` shell script with documented `uv` commands — removed in Phase 1; `docs/how-to/install.md` documents `uv venv && uv pip install .`, `uv sync`, and `uv tool install .`.
- [x] Reduce dependencies: port `netaddr` to the `ipaddress` module (done — stdlib `radssh/ipmatch.py` replaces it). **Corrected:** netaddr 1.3.0 provides every symbol RadSSH uses (`IPGlob`, `IPNetwork`, `IPAddress`, `IPSet`), so this is a licence and maintenance reduction, not a breakage fix.
- [x] Preserve/restore Cluster object settings via context managers — `Cluster.settings(**overrides)` in `radssh/ssh.py` validates every name before applying, restores saved values on exit even when the block raises, and reaches nested settings by dotted name (`**{"quota.time_limit": 5}`). `*get` now uses it instead of hand-rolled save/restore of `output_mode`.
- [x] Only use ANSI escape sequences on platforms that support/want it — `ansi_supported()` in `radssh/console.py` gates the default `color` formatter, the title-bar status escape, and the API console default on: stdout is a terminal, `TERM` is not `dumb`, `NO_COLOR` unset (Windows additionally requires colorama, initialized by `radssh.shell`). An explicit `shell.console=<module>.<function>` formatter is used as given.
- [x] GSSAPI Authentication — dropped, not built. **Verified:** Paramiko 5.0.0 removed its GSSAPI support entirely (the implementation was SHA-1 based). HorseradSSH is verified on Paramiko 5.1.0, so opt-in wiring would only ever run on the older Paramiko 4.x — half the support matrix — with no KDC fixture to test it against (the audit's own note; the item sits in [audit.md](audit.md) → Deferred). Use keys or passwords; see [FAQ](reference/faq.md#can-i-use-gssapi-kerberos-authentication).
- [x] Interactive input support (or at least handle sudo via the `SUDO_ASKPASS` mechanism) — delivered as stdin feeding instead of `SUDO_ASKPASS`: an askpass helper would have to exist on every remote host, while `Cluster.run_command(template, initial_input=...)` writes to the command's stdin as the channel opens, over the encrypted transport. The shell uses it for `sudo` command lines: one local password prompt, `-S` inserted automatically, empty answer feeds nothing (`NOPASSWD`), and `force_tty` hosts are skipped with a console message because their line discipline would echo the password. Multi-round prompts remain `*tty`'s job.
- [x] Executor classes for most of the API — resolved as superseded, not built. The only concrete reading of the line ("Executor classes to replace `Cluster.multiplex()`") sits in the audit's **Deferred** list, and [Planning → 03](planning/03-features-remediation-and-agents.md) supersedes it: command execution "exists; harden — no new design", and the executor that ships is the **runbook executor** (step 3 of that sequencing, schema in [05](planning/05-runbook-format.md)), after engine API hardening and `*push`. A speculative class hierarchy now would be an abstraction with no consumer. Reopen when the runbook executor's design needs per-operation executor classes.
- [x] Add a `CHANGELOG.md` — created as an index over `RELEASE_NOTES.md` (the detailed record stays single-sourced), covering the Unreleased fork work, the untagged 1.3.0 baseline, and the 1.1.2-and-earlier upstream releases. Promoting "Unreleased" — and choosing the first fork release's version number — happens when that release is tagged.
