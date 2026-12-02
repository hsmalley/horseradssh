# RadSSH repository audit

**Scope:** the whole repository as of `bce39f9` (branch: `master`, forked from `upstream` at `github.com/radssh/radssh`). Covers packaging, code quality, documentation, tests, security, and hygiene.

**Method:** read the source, docs, packaging, and tests; verified current state against the Python 3.15 interpreter and `colorama` available on this machine. Where a claim could not be checked by reading code alone, it is marked **Unknown**.

---

## 1. Headline findings

| ID | Severity | Finding |
|----|----------|---------|
| A1 | High | Documentation is stale and duplicated; the front door (README.md) contains Python 2.6-era instructions that contradict the 1.3.0 release notes. |
| A2 | High | Packaging is legacy: `setup.py` with a build-time plugin-merge step; no `pyproject.toml`; no entry points; classifiers list Python 3.5–3.8 only. |
| A3 | Medium | `tests/` are demonstration scripts, not a test suite. `tests/pkcs.py` requires a private key; `tests/dispatcher.py` is a live demo with prints. No CI. |
| A4 | Medium | `netaddr` is used for IP/subnet matching that the Python 3 standard library (`ipaddress`) replaces — flagged in `docs/TODO.md` but unfinished. |
| A5 | Medium | Two competing top-level READMEs (`README` and `README.md`), both outdated; `docs/source/index2.rst` is an orphan duplicate of `index.rst`. |
| A6 | Low | Mutable default arguments (`defaults={}`, `cmdline_args=[]`, `mux={}`) appear throughout `radssh/ssh.py` and `radssh/config.py`. |
| A7 | Low | `hostkey.py` is deprecated (superseded by `known_hosts.py`, per RELEASE_NOTES) yet still shipped and undocumented in the new structure. |
| A8 | Low | `colorama.initialise.init()` works but is not the documented public API (`colorama.init()`). |
| A9 | Low | `install` script runs `sudo python setup.py install`, which is deprecated and bypasses pip/virtual environments. |
| A10 | Info | `FAQ.md` answers are stale (Python 2.6/2to3, ReadTheDocs links). |

---

## 2. Packaging & build

- **Legacy build path.** `setup.py` walks `radssh/*` and copies `extra_plugins` and `core_plugins` into `radssh/plugins/` at build time, then lists only non-`.py` files as `package_data`. This makes `pip install .` work only because the copy happens as a side effect of importing the module — it is not reproducible metadata. Move to a `pyproject.toml` (PEP 621 metadata, setuptools backend) and either bundle plugins as package data or drop the merge step entirely.
- **Version duplication.** `radssh/__init__.py` hardcodes `version_info = (1, 3, 0)`; `setup.py` reads it via import. Keep the single source in `__init__.py` or the `pyproject.toml`, not both.
- **`long_description`** in `setup.py` is a hand-maintained copy of `README.md` with drifted content (the embedded copy still says "Python 2.6/3.3+"-era framing in places). Derive it from the README instead.
- **Classifiers** list Python 3.5–3.8 and `Environment :: Console` with no `Operating System :: POSIX` nuance; stale.
- **No console scripts.** All entry points are `python -m radssh.*`. Adding `[project.scripts]` (e.g. `radssh`, `radssh-config`, `radssh-pkcs`) would modernize the CLI.
- **`install`** uses `sudo python setup.py install` — deprecate or remove in favor of `pip install .` / `pipx`.

## 3. Code quality

- `netaddr` dependency (`radssh/authmgr.py`, `radssh/core_plugins/ip.py`, `radssh/__main__.py`) — replace with `ipaddress` from the stdlib. `docs/TODO.md` already tracks this.
- `hostkey.py` — legacy module kept for backward compatibility; should be explicitly marked deprecated in-code or removed in 2.0 (RELEASE_NOTES confirms it is slated for removal).
- Mutable default arguments (`radssh/ssh.py` `Cluster.__init__` `mux={}`, `defaults={}`, `commandline_options={}`; `Quota.__init__` `defaults={}`; `CommandResult` etc., `radssh/config.py` `command_line_settings(cmdline_args=[])`). Not immediately harmful here but a latent bug source.
- `radssh/shell.py:56` calls `colorama.initialise.init()`. `colorama.initialise` is a submodule whose `init()` function exists, so it works, but the public documented API is `colorama.init()`; call that instead.
- `tests/pkcs.py` needs `~/.ssh/id_rsa`; `tests/dispatcher.py` is an interactive demo. Neither is runnable in CI.
- `docs/source/index2.rst` duplicates `index.rst` and would be built as a duplicate page.

## 4. Documentation findings

- **Front door is misleading.** `README.md` describes the tool correctly at a high level but its install and usage sections (`README` and the embedded `long_description` copy) still say Python 2.6-era commands (`python -m radssh.shell`, `sudo python setup.py install`, 2to3). `FAQ.md` repeats the misinformation ("developed and tested under Python 2.6/2.7").
- **No Diátaxis structure.** Existing RST docs mix tutorials (`shell_quickstart`), how-tos (`installation`), reference (`star_commands`), and explanation (`programmers_guide`) without separating them. The new `docs/` tree in this audit fixes that.
- **Stale links.** `README.md` points to `readthedocs.org` and `pypi.python.org` (both long-moved); `docs/TODO.md` references Travis CI. Use the live PyPI project page and the repository's own docs.
- **`docs/TODO.md`** — outdated checklist; contains unchecked items (`test suite`, `CI`, `executor classes`, `netaddr` port) that are now the top priorities.
- **`FAQ.md`** — answers reference Python 2.6/2to3 and obsolete `--hostkey.verify` style settings that no longer exist; needs a fact-check pass.
- **`RELEASE_NOTES.md`** — historically accurate; keep, but it should be framed as history in the new docs.
- **`docs/source/index2.rst`** — orphan duplicate; do not link it from the new structure.

## 5. Tests

- `tests/pkcs.py` requires `~/.ssh/id_rsa` and `~/.ssh/id_rsa.pub`; it is a self-test, not a pytest test, and cannot run in CI.
- `tests/dispatcher.py` is a script that prints output and relies on timing; not an assertion-driven test.
- No `pytest.ini`, no coverage config, no CI workflow.

## 6. Security notes

- Plaintext passwords in `~/.radssh_auth` are supported by design; the safer path (PKCS-OAEP encrypted passwords) is documented in `docs/source/pkcs.rst` but never promoted in the front door. The new docs lead with it.
- `hostkey.verify=accept_new` (now obsoleted in favor of SSH config `StrictHostKeyChecking`) auto-accepts new host keys — document the security tradeoff clearly.
- `known_hosts.py` (not `hostkey.py`) is the supported verification path; docs should treat `hostkey.py` as deprecated.
- `netaddr`-era IP filtering (`authmgr.py` filter matching, `core_plugins/ip.py`) — when the `ipaddress` port lands, verify subnet matching semantics are unchanged (`IPNetwork` vs `ip_network`).

## 7. Modernization backlog (priority order)

**P0 — docs & packaging groundwork**
1. Adopt the new Diátaxis `docs/` tree as the single documentation source; redirect or mark the legacy RST tree deprecated. ✅ done in this pass (`docs/`).
2. Replace `setup.py` with `pyproject.toml`; derive `long_description` from `README.md`; drop the build-time plugin-merge step (or move to a proper `plugins` package with package-data declaration).
3. Add `[project.scripts]` console entry points (`radssh`, `radssh-config`, `radssh-pkcs`, `radssh-authmgr`, `radssh-plugins`).
4. Delete or replace the `install` script; document `pip install .` / `pipx`.

**P1 — dependency & code modernization**
5. Port `netaddr` → `ipaddress` (`radssh/authmgr.py`, `radssh/core_plugins/ip.py`, `radssh/__main__.py`). ~40 lines of changes.
6. Add a real pytest suite (`tests/` → `pytest`) with coverage for `dispatcher`, `streambuffer`, `known_hosts`, `config`, `authmgr`, `pkcs`.
7. Fix mutable default arguments across `radssh/ssh.py` and `radssh/config.py`.
8. Replace `colorama.initialise.init()` with `colorama.init()` (1-line fix).
9. Mark `hostkey.py` deprecated in-code; keep it only for 1.x backward compatibility.

**P2 — ecosystem**
10. GitHub Actions CI: lint (`ruff`), `pytest`, build (`python -m build`), publish (`pipx`/PyPI on tag).
11. Add `ruff` + `mypy` (or `pyright`) config; target Python 3.10+.
12. Remove `index2.rst`; rewrite `docs/TODO.md` as a tracked backlog.
13. Refresh classifiers and `long_description` in the new build.

**P3 — architectural (larger, not in this audit)**
- Finish the `netaddr` → `ipaddress` port.
- Re-examine the build-time plugin merge in `setup.py` (see P0-2).
- Revisit `Cluster` for a context-manager API (`with Cluster(...) as c:`) to make `close_connections()` ergonomic.

---

## 8. Explicitly not in this audit

- Code-level performance/memory work. Nothing was benchmarked; `quota.*` semantics, thread pool sizing, and output-mode behavior are documented from code reading only. **Unknown** whether the defaults are optimal under load.
- A full review of the plugin system against Python 3.15 runtime behavior. Plugin loading is exercised only by reading code. **Unknown** whether all core plugins still load under 3.15 — worth a smoke test in CI.
