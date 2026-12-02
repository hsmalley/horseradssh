# RadSSH To Do List

Or at least "To Consider". Updated during the documentation audit.

## Done

 - [x] Make use of Paramiko SSH config handling
 - [x] Command Translation via Plugins
 - [x] ECDSA key support
 - [x] Diátaxis documentation set (tutorials, how-to, reference, explanation) in `docs/` — see [docs/README.md](README.md)

## Pending

The second-pass audit ([audit.md](audit.md)) groups the remaining work into phases. The items below point at the phase that covers them.

 - [ ] **Phase 0 — import on a current Python:** replace `imp` with `importlib` (`radssh/core_plugins/__init__.py:89`), replace `paramiko.__version_info__` (`radssh/__main__.py:36`), gate `paramiko.DSSKey` (`radssh/authmgr.py:162,174`, `radssh/known_hosts.py:390`), add the missing `auto_tty` default (`radssh/config.py`, `radssh/shell.py:486`), and fix the `StarCommand` help-attribute typo (`radssh/core_plugins/__init__.py:117`).
 - [ ] **Phase 1 — declare and install:** `pyproject.toml` with `requires-python` and `paramiko<4`, `.python-version`, `uv.lock`, a `dev` group, and package-location-based plugin directory (`radssh/shell.py:347-350`) before any console script.
 - [ ] **Phase 2 — security and compatibility:** ed25519 and the other host-key types in `radssh/known_hosts.py:386-395`, algorithm-name reconciliation with the installed Paramiko, `ast.literal_eval` in `radssh/core_plugins/vcr.py:120`, `subprocess.run` in `radssh/star_commands.py:194`, and 0600 on the auth file.
 - [ ] **Phase 3 — tests and CI:** pytest tests for each defect above, then GitHub Actions with a Python matrix (3.11, 3.12, 3.13) and a Paramiko matrix (3.x, 5.x), run under `uv`.
 - [ ] **Sphinx docs migration** — the Diátaxis markdown is the primary source of truth. Rebuild the Sphinx tree (or generate HTML from it via `myst-parser`) as a follow-up. See `docs/source/index.rst` for the deprecated tree. Remove `docs/source/index2.rst`.
 - [ ] Reduce dependencies: port `netaddr` to the `ipaddress` module. **Corrected:** netaddr 1.3.0 provides every symbol RadSSH uses (`IPGlob`, `IPNetwork`, `IPAddress`, `IPSet`), so this is a licence and maintenance reduction, not a breakage fix.
 - [ ] Preserve/restore Cluster object settings via context managers
 - [ ] Only use ANSI escape sequences on platforms that support/want it (Windows handled via `colorama`)
 - [ ] GSSAPI Authentication
 - [ ] Interactive input support (or at least handle sudo via the `SUDO_ASKPASS` mechanism)
 - [ ] Executor classes for most of the API
 - [ ] Replace the `install` shell script with documented `uv` commands
 - [ ] Add a `CHANGELOG.md`; `RELEASE_NOTES.md` has no entry for the unreleased 1.3.0 work in this checkout
