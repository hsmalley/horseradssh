# RadSSH To Do List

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
- [ ] **Phase 2 remainder — security hardening:** `subprocess.run` instead of `os.system` for `*sh` (`radssh/star_commands.py`), a restrictive file mode on `KnownHosts.save()` (it writes with default permissions today), and a world-readable check before opening the auth file (`AuthManager.read_auth_file` reads it unconditionally; pass 2's claim that a `save_key_data` writer exists was false).
- [x] **Phase 3 — tests and CI:** pytest tests for each defect above, then GitHub Actions with a Python matrix (3.14, 3.15) and a Paramiko matrix (4.x, 5.x), run under `uv`.
- [x] Make `mypy radssh/` clean — delivered; CI typecheck is blocking.
- [x] **Sphinx docs removal** — the Diátaxis markdown is the primary source of truth; the legacy `docs/source/` tree and its Makefile are removed.
- [x] Reduce dependencies: port `netaddr` to the `ipaddress` module (done — stdlib `radssh/ipmatch.py` replaces it). **Corrected:** netaddr 1.3.0 provides every symbol RadSSH uses (`IPGlob`, `IPNetwork`, `IPAddress`, `IPSet`), so this is a licence and maintenance reduction, not a breakage fix.
- [ ] Preserve/restore Cluster object settings via context managers
- [ ] Only use ANSI escape sequences on platforms that support/want it (Windows handled via `colorama`)
- [ ] GSSAPI Authentication
- [ ] Interactive input support (or at least handle sudo via the `SUDO_ASKPASS` mechanism)
- [ ] Executor classes for most of the API
- [ ] Replace the `install` shell script with documented `uv` commands
- [ ] Add a `CHANGELOG.md` (the `Unreleased` section in `RELEASE_NOTES.md` now records the 1.3.0 documentation work; promote it when 1.3.0 ships)
