# RadSSH To Do List

Or at least "To Consider". Updated during the documentation audit.

## Done

- [x] Make use of Paramiko SSH config handling
- [x] Command Translation via Plugins
- [x] ECDSA key support
- [x] Diátaxis documentation set (tutorials, how-to, reference, explanation) in `docs/` — see [docs/README.md](README.md)

## Pending

The audit ([audit.md](audit.md)) groups the remaining work into phases. The items below point at the phase that covers them.

- [x] **Pass-3 critical fixes (new in the third audit):** make `import radssh.authmgr` survive a stock OpenSSH-format key (`radssh/authmgr.py:50` + `radssh/pkcs.py:129` — the import dies today), stop the history-expansion session crashes (`radssh/core_plugins/alias.py:71,77`), pass the required `default_user` in `Cluster.__init__` (`radssh/ssh.py:433`), and replace the `raise StopIteration` in the dispatcher (`radssh/dispatcher.py:128-129`, a `RuntimeError` under PEP 479). See audit.md, pass-3 findings C1–C3 and M1.
- [x] **Phase 0 — import on a current Python:** replace `imp` with `importlib` (`radssh/core_plugins/__init__.py:89`), replace `paramiko.__version_info__` (`radssh/__main__.py:36`), gate `paramiko.DSSKey` (`radssh/authmgr.py:162,174`, `radssh/known_hosts.py:390`), add the missing `auto_tty` default (`radssh/config.py`, `radssh/shell.py:486`), and fix the `StarCommand` help-attribute typo (`radssh/core_plugins/__init__.py:110-118`).
- [x] **Phase 1 — declare and install:** `pyproject.toml` with `requires-python` and `paramiko<4`, `.python-version`, `uv.lock`, a `dev` group, and package-location-based plugin directory (`radssh/shell.py:348-349`) before any console script.
- [ ] **Phase 2 — security and compatibility:** ed25519 and the other host-key types in `radssh/known_hosts.py:386-395`, algorithm-name reconciliation with the installed Paramiko, `ast.literal_eval` in `radssh/core_plugins/vcr.py:120`, `subprocess.run` in `radssh/star_commands.py:194`, a restrictive mode on `KnownHosts.save()` (`radssh/known_hosts.py:267` writes today with no permission control), and a world-readable check before opening the auth file (`radssh/authmgr.py:230` — the file is read-only today; pass-2's claim that a `save_key_data` writer exists was false).
- [x] **Phase 3 — tests and CI:** pytest tests for each defect above, then GitHub Actions with a Python matrix (3.14, 3.15) and a Paramiko matrix (4.x, 5.x), run under `uv`.
- [ ] Make `mypy radssh/` clean (33 errors in 15 files at Phase 2); CI runs mypy as advisory (`continue-on-error`) until then.
- [ ] **Sphinx docs migration** — the Diátaxis markdown is the primary source of truth. Rebuild the Sphinx tree (or generate HTML from it via `myst-parser`) as a follow-up. See `docs/source/index.rst` for the deprecated tree. Remove `docs/source/index2.rst`.
- [ ] Reduce dependencies: port `netaddr` to the `ipaddress` module. **Corrected:** netaddr 1.3.0 provides every symbol RadSSH uses (`IPGlob`, `IPNetwork`, `IPAddress`, `IPSet`), so this is a licence and maintenance reduction, not a breakage fix.
- [ ] Preserve/restore Cluster object settings via context managers
- [ ] Only use ANSI escape sequences on platforms that support/want it (Windows handled via `colorama`)
- [ ] GSSAPI Authentication
- [ ] Interactive input support (or at least handle sudo via the `SUDO_ASKPASS` mechanism)
- [ ] Executor classes for most of the API
- [ ] Replace the `install` shell script with documented `uv` commands
- [ ] Add a `CHANGELOG.md` (the `Unreleased` section in `RELEASE_NOTES.md` now records the 1.3.0 documentation work; promote it when 1.3.0 ships)
