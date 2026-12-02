# Migration and roadmap

What has changed in 1.3.x, what is deprecated, and where RadSSH is headed.

## 1.3.0 (current)

- Dropped Python 2 support. 1.3.0 requires Python 3.5+.
- Added ed25519 key support.
- Single-host `auto_tty=on` to jump straight into `*tty` mode.
- `ordered_placeholder` option for ordered output mode.
- Removed RSA-1 known-hosts entries (long unsupported by OpenSSH).
- New `ssh_config` setting to override the OpenSSH config path.
- `*drop` with no arguments drops inactive hosts.
- `*add` handles URI-style `user@host:port`.
- `*result` supports `>` and `>>` for saving to a local file.

## 1.x → 2.0 (planned)

- `radssh.hostkey` module will be removed. Use `radssh.known_hosts` (already the default).
- `include_agent` and `include_userkeys` parameters to `AuthManager` will be removed. Use `~/.ssh/config` (`IdentitiesOnly`, `IdentityFile`).
- Sphinx documentation tree will be removed (legacy RST pages).
- `install` script will be removed.

## 1.1.x and earlier

- Python 2 support removed in 1.3.0. For Python 2, use version 1.1.2.
- `hostkey.verify` and `hostkey.known_hosts` are obsolete. Use OpenSSH config (`StrictHostKeyChecking`, `UserKnownHostsFile`).

## Pending modernization (see `docs/audit.md`)

- `setup.py` → `pyproject.toml`
- `netaddr` → `ipaddress`
- Real pytest suite + CI
- Mark `hostkey.py` deprecated
- Console script entry points

## Compatibility notes

- Verified on Python 3.10 and 3.11 with Paramiko 2.7 through 3.x.
- Python 3.12 and later: no plugin loads. `radssh/plugins/__init__.py:89` imports `imp`, which the standard library removed in 3.12.
- Paramiko 4 and 5: `python -m radssh` raises `AttributeError` (`paramiko.__version_info__` is gone), and DSA key paths raise `AttributeError` (`paramiko.DSSKey` is gone).
- The package metadata declares `python_requires=">=3.5"` and `paramiko>=2.7.0` with no upper bound, so installers pick combinations the code does not support. Declaring the real ceilings is the first packaging task.
- Older 1.x versions work on Python 3.3+ and should be considered unmaintained.

## Modernization plan

The phased plan, with the evidence for each item, is in [Audit](../audit.md). Summarized:

1. Make the package importable on a current Python (`imp` → `importlib`, `__version_info__`, DSA gate, `auto_tty` default, `StarCommand` help attribute).
2. Declare the real version ceilings in `pyproject.toml`, and derive the system plugin directory from the package location instead of `sys.argv[0]` before adding console scripts.
3. Close the host-key gap (ed25519 and the other key types), reconcile algorithm names with the installed Paramiko, and replace `eval()` in the `vcr` plugin.
4. Add pytest tests for each defect, then CI with a Python and Paramiko matrix. `uv` is the toolchain for environments, locks, and ad hoc tool runs (`uvx ruff`, `uvx mypy`, `uv run pytest`).
