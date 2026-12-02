# RadSSH To Do List

Or at least "To Consider". Updated during the documentation audit.

## Done

 - [x] Make use of Paramiko SSH config handling
 - [x] Command Translation via Plugins
 - [x] ECDSA key support
 - [x] Diátaxis documentation set (tutorials, how-to, reference, explanation) in `docs/` — see [docs/README.md](README.md)

## Pending

 - [ ] **Sphinx docs migration** — the Diátaxis markdown is the primary source of truth. Rebuild the Sphinx tree (or generate HTML from it via `myst-parser`) as a follow-up. See `docs/source/index.rst` for the deprecated tree.
 - [ ] Robust test suite — current `tests/` are ad-hoc scripts, not a runnable pytest suite. Needs fixtures and CI.
 - [ ] CI (GitHub Actions?) — none today.
 - [ ] Port from netaddr to the `ipaddress` module (Python 3 standard library). Unblocks one dependency.
 - [ ] Preserve/restore Cluster object settings via context managers
 - [ ] Executor classes for most of API
 - [ ] Only use ANSI escape sequences on platforms that support/want it (Windows handled via colorama)
 - [ ] GSSAPI Authentication
 - [ ] Interactive input support (or at least handle sudo via SUDO_ASKPASS mechanism)
 - [ ] Executor classes for most of API
