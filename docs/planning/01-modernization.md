# Modernization plan

Status: delivered — every phase below shipped; `RELEASE_NOTES.md` carries the detailed record.

Phase 0-1 of the roadmap: make RadSSH run on a current Python, prove it with tests, and declare what actually works. This adopts the remediation plan from the repository audit rather than restating its evidence; exit tests are repeated here because they are the definition of done.

> **Note:** file paths in the tables are as originally planned. `radssh/core_plugins/…` is `radssh/plugins/…` in the current tree, and `setup.py` and the `install` script no longer exist (Phase 1 replaced them with `pyproject.toml`).

Prerequisite for everything below: nothing new gets built until the package imports on Python 3.14+ with current Paramiko.

## Phase 0 — Importable and runnable on a current Python

| #   | Change                                                                                                                                                    | Files                                                                             |
| --- | --------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------- |
| 0.1 | Replace `imp` with `importlib.util.spec_from_file_location` + `module_from_spec` + `exec_module`; keep `load_plugin()` and `discover_plugin()` signatures | `radssh/core_plugins/__init__.py:89,154-155`                                      |
| 0.2 | Replace `paramiko.__version_info__` with a release-tolerant version read                                                                                  | `radssh/__main__.py:36`                                                           |
| 0.3 | Gate DSA behind `getattr(paramiko, 'DSSKey', None)`; drop `ssh-dss` from default key preferences                                                          | `radssh/authmgr.py:156-177`, `radssh/known_hosts.py:386-395`, `radssh/ssh.py:258` |
| 0.4 | Fix `StarCommand` help attribute typo (`self.synopsis` to `self.help_text`)                                                                               | `radssh/core_plugins/__init__.py:117`                                             |
| 0.5 | Add `auto_tty` to embedded defaults; read with `.get()`                                                                                                   | `radssh/config.py`, `radssh/shell.py:486`                                         |
| 0.6 | Make `PKCS_OAEP` construction lazy; accept `BEGIN OPENSSH PRIVATE KEY` format                                                                             | `radssh/authmgr.py:50`, `radssh/pkcs.py:115-129`                                  |
| 0.7 | Guard history expansion against `IndexError` (`!$` empty history, `!nnn` past end)                                                                        | `radssh/core_plugins/alias.py:71,77-79`                                           |
| 0.8 | Default `AuthManager.default_user`; replace `raise StopIteration` with `return`                                                                           | `radssh/authmgr.py:203`, `radssh/ssh.py:433`, `radssh/dispatcher.py:128-129`      |
| 0.9 | Replace `eval()` with `ast.literal_eval`                                                                                                                  | `radssh/core_plugins/vcr.py:120`                                                  |

Exit test: on Python 3.14+, `python -m radssh` prints the diagnostic report instead of raising, and the shell loads the plugin list (`Loading plugin module:` lines) instead of `Plugins directory not found`.

## Phase 1 — Declare what works

| #   | Change                                                                                                                 | Files                           |
| --- | ---------------------------------------------------------------------------------------------------------------------- | ------------------------------- |
| 1.1 | `pyproject.toml` with `requires-python`, real Paramiko bounds, build metadata; `setup.py` becomes a shim or is deleted | new `pyproject.toml`            |
| 1.2 | Derive the system plugin directory from the package location, not `sys.argv[0]`                                        | `radssh/shell.py:347-350`       |
| 1.3 | Single package layout: one import path for plugins; remove the build-time copy into `radssh/plugins/`                  | `setup.py:23-33`                |
| 1.4 | Console script entry points, only after 1.2                                                                            | `pyproject.toml`                |
| 1.5 | Dev toolchain: `.python-version`, `uv.lock`, dev group with `pytest`, `ruff`, `mypy`                                   | new files                       |
| 1.6 | Known-hosts key types: `ssh-ed25519`, all `ecdsa-sha2-nistp*`, certificate types (pre-fork key-type gap)               | `radssh/known_hosts.py:383-400` |
| 1.7 | Remove the `install` script; remove the duplicate `README`                                                             | `install`, `README`             |

Exit test: `uv sync && uv run radssh *help` lists plugins in a fresh `uv` environment, and `uv pip install <checkout>` on Python 3.14 resolves a Paramiko version the code supports.

## Phase 2 — Tests, CI, and the scale baseline

| #   | Change                                                                                               | Why                                                                    |
| --- | ---------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------- |
| 2.1 | Convert `tests/dispatcher.py` and `tests/pkcs.py` to pytest; add one regression test per Phase 0 fix | The audit existed because nothing caught the pre-fork critical defects |
| 2.2 | CI matrix: Python 3.14-3.15, Paramiko 4.x and 5.x, `ruff`, `mypy`                                    | Latent failures are scheduled, not hypothetical                        |
| 2.3 | Packaging job: build sdist and wheel, assert the plugin tree ships                                   | Would have caught the pre-fork wheel missing the plugin tree           |
| 2.4 | **Scale baseline benchmark** (done: [baseline.md](baseline.md)) — see below                          | Gate on D4                                                             |

### Scale baseline benchmark (new work, not in the audit)

**Unknown today:** how many concurrent hosts the current dispatcher sustains, and the connection-time distribution. Session answer 2 asserts parity with Paramiko "depending on if the system can manage it," but no measurement exists in the repository.

The benchmark must record, for N in 10, 100, 500, 1000:

- wall time to establish all connections
- wall time for one short command (`hostname`) to complete on all hosts
- peak thread count, file-descriptor count, and RSS
- failure count and error classes at each N

Suggested harness: a containerized fleet of `sshd` containers on one host (loopback latency, so the numbers measure RadSSH overhead, not the network) plus one real-cluster run for external validity.

**Inference:** likely ceilings to watch are file-descriptor limits, one-thread-per-connection overhead in `dispatcher.py`, and Paramiko's per-transport thread footprint. Not verified until the benchmark runs.

Exit test: a recorded table of N-to-latency numbers for the Paramiko path, checked into `docs/planning/baseline.md`. No transport change (D4) is approved without it.

## Ordering and risk

- Phase 0 first, always. Every later phase assumes an importable package.
- Phase 1.3 (single package layout) touches how every plugin imports; land it before writing new plugins or back ends.
- Phase 2.4 is the only item that gates the transport decision; the rest gates feature work.

## Out of scope here

- Transport replacement — [02-transport-evaluation.md](02-transport-evaluation.md)
- Runbooks, MCP, script push — [03-features-remediation-and-agents.md](03-features-remediation-and-agents.md)
- Kubernetes — [04-kubernetes.md](04-kubernetes.md)
- Deferred audit items: `hostkey.py` removal, GSSAPI (Sphinx tree removal and `netaddr` to `ipaddress` delivered)
