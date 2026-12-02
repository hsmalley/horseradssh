# RadSSH repository audit (third pass)

<!-- Findings are numbered continuously across sections and cross-referenced
     ("Findings 1-16", "finding 2"); one code span intentionally ends with a
     space to illustrate the ssh-rsa field separator. -->
<!-- markdownlint-disable-file MD029 MD038 -->

| Field                             | Value                                                                                                                                                                                                  |
| --------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Date                              | 2026-12-02                                                                                                                                                                                             |
| Scope                             | Full repository at HEAD `ad52bf4` on branch `horseradssh`                                                                                                                                              |
| Supersedes                        | The second-pass audit (scope HEAD `33bbd70`, fixes landed in `ad52bf4`) and the first-pass audit (commit `bce39f9`)                                                                                    |
| Method                            | Static reading of every module in `radssh/`, three parallel delegate reviews (code, documentation accuracy, style/Diátaxis), and dynamic verification of every critical claim in the local environment |
| Environment used for verification | CPython 3.15.2, Paramiko 5.1.0, netaddr absent locally (import order noted per probe)                                                                                                                  |

## How to read this report

This is a point-in-time audit of the repository at the commit in the table above, written as a report of what was broken then. Three things have moved since:

- **The findings are written in the present tense on purpose.** “The import dies today” means “at the audited commit”, and every `file.py:NNN` citation in this report points at that commit, not the current tree. Fixes landed afterward are tracked in [Third-pass corrections](#third-pass-corrections-to-this-document) and in [TODO](TODO.md).
- **`radssh/core_plugins/…` paths refer to the pre-rebrand layout.** The plugin tree is `radssh/plugins/` in the current tree; `setup.py` and `MANIFEST.in`, also cited below, no longer exist (packaging moved to `pyproject.toml`).
- **The platform claims below describe the audited tree.** The shipped tree requires Python 3.14+ with Paramiko 4 or 5; see [How-to → Install](how-to/install.md#supported-python-versions) for the current window.

For anything still open, [TODO](TODO.md) is the live list; this document is the evidence behind it.

Every claim in this document is marked **Verified** (reproduced in a running interpreter), **Inference** (reasoned from code you can read at the cited line), or **Opinion** (a recommendation). Line references are to this checkout. Findings 1-16 are the second pass, re-verified still present at `ad52bf4`; the third-pass findings follow them, and [Third-pass corrections](#third-pass-corrections-to-this-document) amends this document's own earlier claims.

## Executive summary

RadSSH runs correctly on Python 3.11 and older. It does not run on Python 3.12 or newer. Two independent defects each break a core path, and neither was recorded in the first-pass audit:

1. **`imp` was removed from the standard library in Python 3.12.** `radssh/core_plugins/__init__.py:89` imports it. Every plugin therefore fails to load, and `radssh/shell.py:38-47` converts that failure into a stub object that prints `Plugins directory not found - *commands disabled` in place of every `*` command. **Verified.**
2. **Paramiko 4 and 5 removed `paramiko.DSSKey` and `paramiko.__version_info__`.** `radssh/__main__.py:36` raises `AttributeError` on import, so `python -m radssh` — the command `docs/how-to/install.md:47` tells users to run to verify their install — crashes. **Verified.**

The `setup.py` metadata declares no upper bound on Python and no upper bound on Paramiko, so a modern installer such as `uv` resolves the newest of both and produces an install that looks clean and is broken. **Verified.**

The documentation set produced by the first pass is well structured, links cleanly, and matches the code closely. It is also, in several places, factually wrong in the same direction as the metadata: it describes a package that works on a modern Python and verifies itself. Those statements are listed in [Documentation accuracy](#findings-11-16-minor-and-latent) and are corrected in this pass.

**Opinion:** the modernization goal should start with the runtime breakage, not with packaging polish. Packaging changes are mechanical and low-risk; the `imp` replacement, the Paramiko compatibility surface, and the host-key gap change behavior and need tests first.

### Third-pass summary

The third pass verified every second-pass finding against HEAD `ad52bf4` (all 16 still present), re-probed the runtime behavior, and added three critical and one major defect the earlier passes missed, plus a packaging finding, plus 38 documentation defects that were corrected as part of this pass. **Verified:**

- `import radssh.authmgr` fails on a stock modern key: `PKCS_OAEP()` runs at class definition (`radssh/authmgr.py:50`) and `radssh/pkcs.py:129` rejects every format except legacy PEM, so a default `ssh-keygen` key aborts the import (finding 17).
- History expansion can kill an interactive session: `echo !$` on the first command and `!999` past history raise `IndexError` outside the session loop's protection (finding 18).
- `Cluster()` without an explicit `auth` argument raises `TypeError` at construction (finding 19), and an exhausted dispatcher raises `RuntimeError: generator raised StopIteration` (finding 20).
- The second-pass audit itself contained four false claims, corrected in [Third-pass corrections](#third-pass-corrections-to-this-document) below.

## Findings

### Severity definitions

| Severity | Meaning                                                                            |
| -------- | ---------------------------------------------------------------------------------- |
| Critical | The package cannot be used as documented on a supported platform.                  |
| Major    | A documented feature, safety property, or code path fails under normal conditions. |
| Minor    | Friction, misleading output, or stale documentation.                               |
| Latent   | Works today and fails on a known future event (interpreter or dependency release). |

### Findings 1-5 (critical)

1. **Plugin loading dies on Python 3.12+.** `radssh/core_plugins/__init__.py:89` (`import imp`), used at lines 96-101 inside `load_plugin()` (`imp.find_module`, `imp.load_module`). **Verified:** on 3.11.18 the shell logs `Loading plugin module:` 18 times; on 3.12.16 and 3.15.2 the import raises `ModuleNotFoundError: No module named 'imp'`. **Verified:** with a clean `HOME`, the shell prints `Plugins directory not found - *commands disabled` for `*help` and `*exit`, because `radssh/shell.py:36-47` catches the `ImportError` and installs `NullStarCommands`. A user on a current Python gets an interactive shell with no working `*` commands and a message that blames a missing directory.

2. **The install has no version ceiling.** `setup.py` sets `python_requires=">=3.5"` and `install_requires=['paramiko>=2.7.0','netaddr']`. **Verified:** `uv pip install <this checkout>` on CPython 3.15.2 resolves Paramiko 5.1.0 and installs without a warning. **Inference:** the installer cannot warn, because the metadata states no constraint that the resolved versions violate.

3. **`python -m radssh` crashes on Paramiko 4+.** `radssh/__main__.py:36`: `if paramiko.__version_info__ >= (2, 0):`. **Verified:** `AttributeError: module 'paramiko' has no attribute '__version_info__'` with Paramiko 5.1.0. This is the diagnostic module, the install-verification command in `docs/how-to/install.md:47`, and the capacity-report feature described in `docs/reference/cli-modules.md:12-17`.

4. **DSA keys crash, and DSA is in the defaults.** `radssh/authmgr.py:162,174` and `radssh/known_hosts.py:390` call `paramiko.DSSKey`, which no longer exists. **Verified:** `hasattr(paramiko, 'DSSKey')` is `False` in 5.1.0. The attribute probe in `radssh/authmgr.py:167` is wrapped in `try:`, so DSA at a private-key _file_ level degrades to a warning. The `ssh-dss` _host-key_ line in `radssh/known_hosts.py:390` is not guarded in the same way for every input shape; `KnownHosts.load()` at `radssh/known_hosts.py:243-246` catches `(UnreadableKey, TypeError)` and skips the line, which is why the failure is quiet rather than fatal. **Inference:** the code was written for Paramiko 1.x, where `DSSKey` was the DSA type.

5. **Host-key verification cannot read modern key types.** `radssh/known_hosts.py:386-395` (`HostKeyEntry.from_line`) accepts exactly three types: `ssh-rsa`, `ssh-dss`, `ecdsa-sha2-nistp256`. `Ed25519Key` is imported at `radssh/known_hosts.py:24` and never used. **Verified** in a synthetic `known_hosts` file: `ssh-ed25519`, `ecdsa-sha2-nistp384`, `ssh-dss`, `ssh-rsa-cert-v01@openssh.com`, and `sk-ssh-ed25519@openssh.com` all raise `UnreadableKey`, and `KnownHosts('/tmp/kh_test').matching_keys('web1.example.org')` returns `[]`. `KnownHosts.load` logs `Skipping unloadable key line (<file>:<line>): <type> ...` per line. The consequence chain is:
   - `radssh/ssh.py:253` gets an empty `keys` list, so `radssh/ssh.py:256-260` replaces the Paramiko key-type preference with `sshconfig.get('hostkeyalgorithms', 'ecdsa-sha2-nistp256,ssh-rsa,ssh-dss')` — the server is steered away from the key the operator pinned.
   - `verify_transport_key` at `radssh/known_hosts.py:88-132` then finds no matching entry. With `stricthostkeychecking=yes` it raises `Missing known_hosts entry for: %s`; `radssh/ssh.py:264-272` logs `Unable to verify host key for %s`, closes the transport, and the connection fails.
   - With `ask` (the default at `radssh/known_hosts.py:111`) you are prompted to accept the key, and `KnownHosts.add()` at `radssh/known_hosts.py:196-217` appends a new line. The pinned entry is still unreadable, so the prompt repeats each session and the file accumulates duplicates.
   - Ed25519 works for _client_ authentication (`radssh/authmgr.py:132-158`). The gap is host-key parsing only.
   - **Inference:** the 1.3.0 release notes state "Initial support for ed25519 keys"; the support is client-side. `docs/explanation/host-key-verification.md` documents the policy modes and describes `known_hosts.py` as reading "an OpenSSH-compatible known_hosts file". It does not state the key-type gap. This is the most consequential documentation omission found.

### Findings 6-10 (major)

6. **`auto_tty` raises `KeyError` on the success path.** `radssh/shell.py:486` reads `defaults['auto_tty']` directly, and `auto_tty` is not a key in the embedded `default_config` in `radssh/config.py`. **Verified:** `load_default_settings()['auto_tty']` raises `KeyError: 'auto_tty'`. Reached when exactly one host connected and nothing failed, at `radssh/shell.py:484`. `auto_tty` is documented in five places, including `docs/reference/config-settings.md:19`, so it is a supported key that is not implemented. **Inference:** the read was written against a config file that set the key.

7. **`StarCommand` writes help text to the wrong attribute.** `radssh/core_plugins/__init__.py:110-118`: the `if help_text` and `elif handler.__doc__` branches set `self.help_text`; the `else` branch sets `self.synopsis`. A plugin whose handler has no docstring and that passes no `help_text` therefore has no `help_text` attribute, and `*help` raises `AttributeError`. **Inference** from the code path; no built-in plugin triggers it, so plugin authors are the victims.

8. **The system plugin directory is derived from `sys.argv[0]`.** `radssh/shell.py:347-350`: `exe_dir = os.path.dirname(os.path.realpath(sys.argv[0]))`, `system_plugin_dir = os.path.join(exe_dir, 'plugins')`. **Verified:** `python -m radssh.shell` resolves to `site-packages/radssh/plugins`. **Inference:** a `console_scripts` entry point named `radssh` puts `sys.argv[0]` at `<venv>/bin/radssh`, so `system_plugin_dir` becomes `<venv>/bin/plugins`, which never exists, and the bundled plugins become invisible. The first-pass plan (`docs/audit.md` P0, "Add console scripts") is not safe until this derivation changes to the package directory.

9. **`vcr.py` evaluates the playback variable file with `eval()`.** `radssh/core_plugins/vcr.py:120`: `cluster.user_vars.update(eval(var_file.read()))`. The input is `<playbackfile>.vars`, written by the recorder at `radssh/core_plugins/vcr.py:100-104` as `pprint.pformat(self._vars)`. **Verified** as a code fact. **Opinion:** the recorder writes a Python literal, so `ast.literal_eval` is a drop-in replacement; `eval()` gives any party who can write that file arbitrary code execution as the operator.

10. **Cipher, MAC, and KEX preferences are written to Paramiko private attributes.** `radssh/ssh.py:190-220` assigns `t._preferred_ciphers`, `t._preferred_kex`, `t._preferred_macs`, and `radssh/ssh.py:256-260` assigns `t._preferred_keys`. **Verified:** those attribute names exist on `paramiko.Transport` in 5.1.0. Paramiko 4 and 5 renamed the public-facing algorithm API (for example the KEX name `ecdh-sha2-nistp256` became `ecdh-sha2-nistp256@libssh.org`-style naming in preference lists), so the names in `docs/reference/config-settings.md:39` are stale on a modern Paramiko. **Inference:** an operator who follows the documented name gets a silently ignored setting.

### Findings 11-16 (minor and latent)

11. **Deprecated threading call.** `radssh/console.py:77` and `radssh/dispatcher.py:99` call `setDaemon(True)`. **Verified:** emits `DeprecationWarning: setDaemon() is deprecated` on CPython 3.15.2. The replacement is the `daemon` property.

12. **SyntaxWarnings that are scheduled to become errors.** **Verified** on CPython 3.15.2: `radssh/ssh.py:45` (`re.compile(b"\x1b\\[(\d)+(;(\d+))*m")`), `radssh/core_plugins/__init__.py:36` and `:98` (`\*\*kwargs` in docstrings). Python flags invalid escapes as `SyntaxWarning` now and as `SyntaxError` in a future release.

13. **Documentation accuracy.**

    | Location                                       | Statement                                       | Reality (verified)                                                                                                                                                                                                   |
    | ---------------------------------------------- | ----------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
    | `docs/how-to/install.md:7`                     | "Python 3.10 or later"                          | Fails on 3.12+ (finding 1). Works on 3.11 and older.                                                                                                                                                                 |
    | `docs/how-to/install.md:47`                    | "Run `python -m radssh`" to verify              | Raises `AttributeError` on Paramiko 4+ (finding 3).                                                                                                                                                                  |
    | `docs/how-to/write-a-plugin.md:39`             | `from radssh.core_plugins import StarCommand`   | The installed distribution has no `radssh.core_plugins`; it is `radssh.plugins`. **Verified:** `ModuleNotFoundError: No module named 'radssh.core_plugins'`. The documented example works only in a source checkout. |
    | `docs/reference/api.md:88`                     | `KnownHosts(filename='~/.ssh/known_hosts')`     | The signature is `KnownHosts(self, filename=None)`. **Verified.**                                                                                                                                                    |
    | `docs/reference/api.md`                        | "`mux` ... (unused in current builds)"          | `mux` is used by `Cluster.multiplex()` at `radssh/ssh.py:652-662` and by `radssh/ssh.py:486-490`.                                                                                                                    |
    | `docs/reference/star-commands.md:41`           | `*error` (grep plugin)                          | The registered name is `*err` (`radssh/core_plugins/grep.py:88`).                                                                                                                                                    |
    | `docs/reference/star-commands.md`              | 14 plugin commands listed                       | The code registers 29, including `*?`, `*propagate`, `*genders`, `*chef`.                                                                                                                                            |
    | `docs/reference/config-settings.md:29`         | "`plugins`: Comma-separated list"               | `radssh/shell.py:346` splits on `;`.                                                                                                                                                                                 |
    | `docs/explanation/host-key-verification.md`    | "reads an OpenSSH-compatible known_hosts file"  | Three key types only (finding 5). The gap is not stated.                                                                                                                                                             |
    | `docs/explanation/migration-and-roadmap.md:38` | "compatible with Python 3.5+ and Paramiko 2.7+" | Compatible window: Python ≤3.11, Paramiko ≤3.x.                                                                                                                                                                      |
    | `docs/reference/cli-modules.md:24`             | "`python -m radssh.plugins list`"               | Broken on Python 3.12+ (finding 1). **Verified.**                                                                                                                                                                    |

14. **Two package layouts, one source tree.** `setup.py:23-33` copies `radssh/core_plugins/*.py` and `radssh/extra_plugins/*.py` into `radssh/plugins/` at build time, and `setup.py:14` runs `os.mkdir('radssh/plugins')` at import. **Verified:** `uv pip install <checkout>` wrote `radssh/plugins/` and `__pycache__/` into the working tree (both gitignored, removed after the probe). `MANIFEST.in` excludes `core_plugins` and `extra_plugins` from the sdist, and `package_data` ships only non-`.py` files, so a plugin's `.rc` file ships and its `.py` ships by a different mechanism. Import paths differ between a checkout (`radssh.core_plugins`) and an install (`radssh.plugins`), which is the root cause of the `write-a-plugin.md` defect.

15. **No runnable tests and no CI.** `tests/dispatcher.py` and `tests/pkcs.py` are scripts (shebang plus `if __name__ == '__main__'`), not pytest functions, and `tests/__init__.py` is empty. `pytest` collects nothing. No `.github/workflows`, no `pyproject.toml`, no `tox.ini`. **Inference:** nothing in the repository can detect findings 1-6, which is why they survived a release cycle.

16. **Repository hygiene.** `README` (8 lines) duplicates `README.md`. `docs/source/index2.rst` is an undocumented legacy file. `RELEASE_NOTES.md` gained an `Unreleased` documentation section in `ad52bf4`, so the 1.3.0 work is recorded there; `CHANGELOG.md` is still absent. `setup.py:78` `long_description` duplicates RST-era README text. Git tags stop at `v1.1.2`, and PyPI's latest `radssh` release is 1.1.2 while this checkout reports 1.3.0 (finding 21). The `install` script runs `sudo python setup.py install`, and `setup.py` chdir's at module scope, so an in-place build mutates the source tree.

### Findings 17-21 (third pass)

17. **`import radssh.authmgr` fails on a stock modern private key. (Critical)** `radssh/authmgr.py:50` constructs `PKCS_OAEP()` at class definition time, and the constructor (`radssh/pkcs.py:115`) defaults to `~/.ssh/id_rsa`. `radssh/pkcs.py:124-129` accepts only `-----BEGIN RSA PRIVATE KEY-----` (legacy PEM) or a base64 `ssh-rsa ` blob header, then raises `PKCSError('Key format not recognized', keyfile)` for anything else. **Verified:** with `HOME` pointed at a directory containing a key written by current `ssh-keygen` (which emits `-----BEGIN OPENSSH PRIVATE KEY-----`), importing `radssh.pkcs` raises `PKCSError ('Key format not recognized', '~/.ssh/id_rsa')`. `ssh-keygen` has produced this format by default since OpenSSH 7.8 (2018). The second pass's probe used a legacy PEM key and missed this path. Consequence: every entry point that imports `radssh.authmgr` (the shell, `python -m radssh.authmgr`) fails before argument parsing on any machine with a default-format key. **Inference:** the PKCS layer predates the OpenSSH format change.

18. **History expansion can kill an interactive session. (Critical)** Two paths raise `IndexError`:

- `radssh/core_plugins/alias.py:71`: `last_command.split()[-1]` on `!$` when no command has run yet. **Verified:** `command_listener('echo !$')` on a fresh history raises `IndexError: list index out of range`.
- `radssh/core_plugins/alias.py:77`: `hist[n - 1]` for `!999`; the `except` catches only `ValueError` (`radssh/core_plugins/alias.py:78-79`), not `IndexError`. **Verified:** `command_listener('!999')` raises `IndexError`.
  Listeners are consumed at `radssh/shell.py:92-95` inside a `try` that handles only `KeyboardInterrupt` (`radssh/shell.py:87-88`) and `EOFError` (`radssh/shell.py:154-157`), so either `IndexError` propagates out of the session loop and the session ends without `close_connections()` cleanup. **Verified by code path**; not exercised end-to-end.

19. **`Cluster()` cannot be constructed with defaults. (Major)** `radssh/ssh.py:433` calls `self.auth = AuthManager()` in the `else` branch, but `radssh/authmgr.py:203` requires a positional `default_user`. **Verified:** `AuthManager()` raises `TypeError: AuthManager.__init__() missing 1 required positional argument: 'default_user'`. The zero-argument construction in `docs/reference/api.md` only works when callers pass `auth` explicitly. **Inference:** written before `default_user` became required.

20. **Dispatcher raises `RuntimeError` instead of stopping cleanly. (Major)** `radssh/dispatcher.py:128-129` does `raise StopIteration` inside a generator; under PEP 479 (Python 3.7+) the interpreter converts that to `RuntimeError: generator raised StopIteration`. **Verified:** `Dispatcher(outQ=None, threadpool_size=1)` followed by `list(d.async_results(0.1))` raises the `RuntimeError`. Reached whenever the result queue is exhausted (default-constructed dispatcher, or after `terminate()`), not a normal interactive path. **Inference:** code predates PEP 479.

21. **PyPI serves a two-minor-old release. (Major)** `radssh.__init__` reports `version_info = (1, 3, 0)`; git tags stop at `v1.1.2`. **Verified:** the PyPI JSON API lists latest `radssh` as 1.1.2, with unbounded `Requires-Dist: paramiko` and `netaddr`. **Verified:** `https://radssh.readthedocs.org` returns HTTP 200. Consequence: `pip install radssh` (recommended at `README.md:59` before this pass) installs 1.1.2, which predates every 1.3.0 feature the current docs describe. `README.md` now states this and points to a checkout install; `docs/how-to/install.md` is the linked guide.

## Third-pass corrections to this document

The second pass contained four claims that the third pass disproved. This section records the corrections; where the original text above conflicts with this section, this section governs.

| Second-pass claim                                                                                                | Correction                                                                                                                                                                                                                                                                     |
| ---------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Finding 2: `setup.py` sets `python_requires=">=3.5"`                                                             | `setup.py` contains no `python_requires` at all. The installer states no Python constraint. The reality is weaker, not stronger, than pass 2 recorded.                                                                                                                         |
| Finding 14: "`MANIFEST.in` excludes `core_plugins` and `extra_plugins` from the sdist"                           | No `MANIFEST.in` exists and none has ever existed in git history. The egg-info `SOURCES.txt` ships only `radssh/plugins/*.py`, which reproduces the substance of the finding by a different mechanism (setuptools' default file discovery), but the cited file does not exist. |
| Phase 2.5: "Set restrictive permissions (0600) when writing the auth file (`radssh/authmgr.py` `save_key_data`)" | No `save_key_data` function exists; RadSSH never writes the auth file (only `open(auth_file, 'r')` at `radssh/authmgr.py:230`). The real write path lacking permission control is `KnownHosts.save()` at `radssh/known_hosts.py:267`. Corrected in Phase 2.5 above.            |
| Finding 13 rows: the 11 documentation defects                                                                    | All 11 are fixed at `ad52bf4`; the row descriptions refer to pre-fix line numbers. A fresh list of 38 documentation defects was found in pass 3 and corrected during this pass (see below).                                                                                    |

## Documentation work completed in this pass

**Verified by file diff.** This pass corrected the documentation defects found by the accuracy and style reviews across the four Diátaxis quadrants and the root-level pages:

- **Accuracy:** the Python version claims (`getting-started.md`, `install.md`, `migration-and-roadmap.md`), the duplicate `pip install .` block, the Paramiko 4+ caveat, the default `ask` behavior, the `auto_tty` caveat, the false `python_requires` claim, the `radssh.version` command, the self-contradictory failure-mode bullet, the `three sources` count, the plaintext-password disclosure (`secure-credentials.md`, `cli-modules.md`), the `*enable`/`*lines`/`*words`/`*tty` descriptions, the `shell.console` values, the `prompt_delay` default, the authfile format spec, the host-key log level and Modes table, the listener-exception claim, the formatter description, the `lookup` tuple shape, the FAQ obsolete-key advice, the missing `id_ed25519` default, the PyPI version bullet in `README.md`, and the release-notes key names.
- **Coverage:** `docs/reference/api.md` gained entries for `CommandResult`, `JobSummary`, `UnfinishedJobs`, the `Cluster` methods, `KnownHosts.matching_keys`/`save`, `PKCS_OAEP.encrypt_binary`/`decrypt_binary`, and the console methods.
- **Style:** labeled code fences, active voice, second-person instructions, sentence-case headings, filler-word removal, `Enter` not `Type`, `Ctrl-D`, `behavior` spelling, and the `#.`-to-`1.` numbered-list conversion in `FAQ.md` (the root `FAQ.md` has since been consolidated into `docs/reference/faq.md`).
- **Structure:** the duplicate Sphinx sections in `docs/README.md` merged into one; the roadmap plan section in `migration-and-roadmap.md` replaced with a link to this document; the "File format" section moved from `docs/explanation/configuration-precedence.md` to `docs/reference/config-settings.md`; lateral links added to pages that had none; the `*output` table row's unescaped pipes fixed.

## Verified evidence

Run these to reproduce. All probes used isolated environments; none touched the source tree except the recorded `radssh/plugins/` write in finding 14.

```bash
# 1. Plugin loading boundary (findings 1, 2)
uv venv /tmp/py311 && uv pip install --python /tmp/py311/bin/python .
/tmp/py311/bin/python -c "import radssh.plugins"       # 3.11.18: imports
uv venv /tmp/py312 && uv pip install --python /tmp/py312/bin/python .
/tmp/py312/bin/python -c "import radssh.plugins"       # 3.12.16: ModuleNotFoundError: No module named 'imp'

# 2. Shell behavior on a modern Python (finding 1)
mkdir -p /tmp/radhome && cd /tmp/radhome
echo "nonexistent-host.invalid
*help
*exit" | HOME=/tmp/radhome python -m radssh.shell
# -> Plugins directory not found - *commands disabled   (twice)

# 3. Diagnostic module (finding 3)
python -m radssh          # -> AttributeError: module 'paramiko' has no attribute '__version_info__'

# 4. Host-key gap (finding 5)
printf '%s\n' 'web1.example.org ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGFrbWV5b25seWtleWtleWtleWtleWtleWtleWtleWtleWtle' \
  'web1.example.org ecdsa-sha2-nistp384 AAAAE2VjZHNhLXNoYTItbmlzdHAzODQAAAAIbmlzdHAzODQ=' > /tmp/kh_test
python -c "from radssh.known_hosts import KnownHosts; print(KnownHosts('/tmp/kh_test').matching_keys('web1.example.org'))"
# -> []

# 5. auto_tty (finding 6)
python -c "from radssh.config import load_default_settings; load_default_settings()['auto_tty']"
# -> KeyError: 'auto_tty'

# 6. Paramiko surface (findings 3, 4, 10)
python -c "import paramiko; print(hasattr(paramiko,'DSSKey'), hasattr(paramiko,'__version_info__'))"
# -> False False
```

```bash
# 7. Import abort on a stock modern key (finding 17)
ssh-keygen -t rsa -b 2048 -f /tmp/h4/id_rsa -N '' -q
HOME=/tmp/h4 python -c "import radssh.pkcs"
# -> PKCSError: ('Key format not recognized', '~/.ssh/id_rsa')

# 8. History expansion crashes (finding 18)
python -c "from radssh.core_plugins import alias; alias.command_listener('echo !\$')"
# -> IndexError: list index out of range   (empty history)
python -c "from radssh.core_plugins import alias; alias.command_listener('!999')"
# -> IndexError: list index out of range   (past end of history)

# 9. Cluster/Dispatcher construction (findings 19, 20)
python -c "from radssh.authmgr import AuthManager; AuthManager()"
# -> TypeError: AuthManager.__init__() missing 1 required positional argument: 'default_user'
python -c "from radssh.dispatcher import Dispatcher; d=Dispatcher(outQ=None,threadpool_size=1); list(d.async_results(0.1))"
# -> RuntimeError: generator raised StopIteration
```

## Remediation plan

The plan is ordered so that each phase ends with something you can run. It uses `uv` for every Python and dependency action, per the tooling decision.

### Phase 0 — Make the package importable on a current Python

| #   | Change                                                                                                                                                                                                                                                                              | Files                                                                             |
| --- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------- |
| 0.1 | Replace `imp` with `importlib.util.spec_from_file_location` + `module_from_spec` + `exec_module`, keeping `load_plugin(module_file)` and `discover_plugin(module)` signatures. Guard `sys.modules` the way `radssh/plugins/__init__.py` does today.                                 | `radssh/core_plugins/__init__.py`                                                 |
| 0.2 | Replace `paramiko.__version_info__` with a release-tolerant read (`getattr(paramiko, '__version__', '0')` parsed, or `importlib.metadata.version('paramiko')`).                                                                                                                     | `radssh/__main__.py:36`                                                           |
| 0.3 | Gate DSA behind `getattr(paramiko, 'DSSKey', None)` and drop `ssh-dss` from the default key-algorithm string.                                                                                                                                                                       | `radssh/authmgr.py:156-177`, `radssh/known_hosts.py:386-395`, `radssh/ssh.py:258` |
| 0.4 | Fix the help-attribute typo (`self.synopsis` → `self.help_text`).                                                                                                                                                                                                                   | `radssh/core_plugins/__init__.py:117`                                             |
| 0.5 | Add `auto_tty` to the embedded defaults, and read it with `defaults.get('auto_tty','off')`.                                                                                                                                                                                         | `radssh/config.py`, `radssh/shell.py:486`                                         |
| 0.6 | Make `PKCS_OAEP` lazy: move the `decoder_ring = PKCS_OAEP()` construction out of class-body scope, and parse OpenSSH-format keys (`BEGIN OPENSSH PRIVATE KEY`) in `radssh/pkcs.py` — or defer the format check to first use — so `import radssh.authmgr` cannot abort (finding 17). | `radssh/authmgr.py:50`, `radssh/pkcs.py:115-129`                                  |
| 0.7 | Guard history expansion: handle `IndexError` for `!$` with an empty history and for `!nnn` past the end of history (finding 18).                                                                                                                                                    | `radssh/core_plugins/alias.py:71,77-79`                                           |
| 0.8 | Give `AuthManager` a default `default_user` (or pass one at `radssh/ssh.py:433`); replace `raise StopIteration` with `return` (findings 19, 20).                                                                                                                                    | `radssh/authmgr.py:203`, `radssh/ssh.py:433`, `radssh/dispatcher.py:128-129`      |

Exit test: `uv run --python 3.12 python -m radssh` and the shell run in evidence block 2 print a plugin list instead of an error.

### Phase 1 — Declare what actually works

| #   | Change                                                                                                                                                                                                                                              | Files                                                 |
| --- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------- |
| 1.1 | Add `pyproject.toml` with `[build-system]`, `[project]`, `requires-python = ">=3.10"`, and upper bounds that match reality (`paramiko>=2.7,<4` until Phase 2 lands). Move `setup.py` data into it and keep `setup.py` as a thin shim, or delete it. | new `pyproject.toml`, `setup.py`                      |
| 1.2 | Derive the system plugin directory from the package location, not `sys.argv[0]`.                                                                                                                                                                    | `radssh/shell.py:347-350`                             |
| 1.3 | Add console scripts (`radssh`, `radssh-config`, `radssh-pkcs`, `radssh-authmgr`, `radssh-plugins`) after 1.2.                                                                                                                                       | `pyproject.toml`, `radssh/shell.py:radssh_shell_main` |
| 1.4 | Commit a source layout with a single import path (`radssh.plugins`, subpackages for `core`/`extra`), removing the build-time copy. Update `MANIFEST.in`, `package_data`, `radssh/core_plugins/__main__.py`.                                         | `setup.py:23-33`, `MANIFEST.in`                       |
| 1.5 | Pin the interpreter and lockfile for development: `.python-version` (3.11 until Phase 2, then 3.13), `uv.lock`, and a `dev` dependency group containing `pytest`, `ruff`, `mypy`, `bandit`.                                                         | new files                                             |
| 1.6 | Remove the `install` script; document `uv tool install .` and `uv sync`. Update `docs/how-to/install.md`.                                                                                                                                           | `install`, `docs/how-to/install.md`                   |

Exit test: `uv sync && uv run radssh --help` works, and `uv run radssh *help` lists plugins in a `uv`-created venv.

### Phase 2 — Close the security and compatibility gaps

| #   | Change                                                                                                                                                                                                                        | Files                                                                                                          |
| --- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| 2.1 | Add `ssh-ed25519`, `ecdsa-sha2-nistp384/521`, `sk-*`, and certificate key types to `HostKeyEntry.from_line`, driven by a lookup table over Paramiko's key classes. Keep the `UnreadableKey` path for genuinely unknown types. | `radssh/known_hosts.py:383-400`                                                                                |
| 2.2 | Reconcile default algorithm names with the Paramiko version in the environment; stop writing private attributes when a public API exists.                                                                                     | `radssh/ssh.py:190-220,256-260`                                                                                |
| 2.3 | Replace `eval()` with `ast.literal_eval`.                                                                                                                                                                                     | `radssh/core_plugins/vcr.py:120`                                                                               |
| 2.4 | Replace `os.system('PS1="..." bash')` with `subprocess.run` on an explicit argument list and a configurable shell.                                                                                                            | `radssh/star_commands.py:194`                                                                                  |
| 2.5 | Add a world-readable permission check before opening the auth file (`radssh/authmgr.py:230`), and set 0600 in `KnownHosts.save()` (`radssh/known_hosts.py:267`), the only write path that lacks permission control.           | `radssh/authmgr.py:230`, `radssh/known_hosts.py:267`                                                           |
| 2.6 | Fix latent items: `daemon=True`, raw strings for regex bytes, raw strings for docstrings with backslashes.                                                                                                                    | `radssh/console.py:77`, `radssh/dispatcher.py:99`, `radssh/ssh.py:45`, `radssh/core_plugins/__init__.py:36,98` |

Exit test: the evidence-block-4 probe returns a matching key, and `ruff check` reports no `B` (bugbear) findings in the touched files.

### Phase 3 — Make the guarantees keep

| #   | Change                                                                                                                                                                                                                                                                                                                             | Files                 |
| --- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------- |
| 3.1 | Convert `tests/dispatcher.py` and `tests/pkcs.py` to pytest test functions with a `pkcs` fixture.                                                                                                                                                                                                                                  | `tests/`              |
| 3.2 | Add regression tests for each critical finding: plugin import on the supported Python range, `python -m radssh` with a Paramiko stub, `KnownHosts` parsing for each key type, `load_default_settings()` key completeness against every `defaults[...]` read in `radssh/shell.py`, `StarCommand` help for a docstring-less handler. | new `tests/test_*.py` |
| 3.3 | Add `.github/workflows/ci.yml`: `uv sync`, `ruff check`, `mypy`, `pytest` on a matrix of `3.11`, `3.12`, `3.13`, and a Paramiko matrix (`3.x`, `5.x`) once 2.2 lands.                                                                                                                                                              | new file              |
| 3.4 | Add a packaging job that builds the sdist and wheel and asserts the plugin tree is present, which is the test that would have caught finding 14.                                                                                                                                                                                   | `ci.yml`              |

### Phase 4 — Documentation and hygiene

| #   | Change                                                                                                                                                                                       | Files                                                                                       |
| --- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------- |
| 4.1 | Correct the 11 documentation defects in finding 13, and the 38 accuracy/style defects found in pass 3.                                                                                       | See [Documentation work completed in this pass](#documentation-work-completed-in-this-pass) |
| 4.2 | Add a "Known limitations" section to `docs/explanation/host-key-verification.md` stating the supported key types and the failure behavior per `StrictHostKeyChecking` mode.                  | `docs/explanation/host-key-verification.md`                                                 |
| 4.3 | Add uv-based install, develop, and run instructions.                                                                                                                                         | `docs/how-to/install.md`, `README.md`                                                       |
| 4.4 | Delete `README` (8-line duplicate); add a `CHANGELOG.md` entry for the unreleased 1.3.0/2.0 work; delete `docs/source/index2.rst`; replace `setup.py` `long_description` with a README read. | as listed                                                                                   |
| 4.5 | Adopt the style rules listed in [Style conformance](#style-conformance) as the writing baseline for new docs.                                                                                | `docs/README.md`                                                                            |

### Deferred

Keep on the roadmap; not needed to unblock the above.

- ~~Remove the deprecated `radssh/hostkey.py` module~~ Removed in the HorseradSSH fork. Remove the `include_agent`/`include_userkeys` parameters (planned for 2.0).
- GSSAPI/Kerberos authentication (needs `python3-gssapi` and a test fixture).
- Executor classes to replace `Cluster.multiplex()`.
- Remove the legacy Sphinx tree in `docs/source/` (planned for 2.0).
- `netaddr` → `ipaddress`: **Verified** that netaddr 1.3.0 still provides `IPGlob`, `IPNetwork`, `IPAddress`, and `IPSet` at every call site in `radssh/authmgr.py:413-423`, `radssh/core_plugins/ip.py:23-35`, `radssh/ssh.py:685-694`. `IPStd` is gone and is not used. The migration is a dependency reduction, not a breakage fix, and it drops a licence-encumbered dependency.

## First-pass audit: carried forward, corrected, closed

| First-pass finding                                                               | Status after this pass                                                                                                                         |
| -------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| A1 Stale README/FAQ                                                              | Confirmed. Not corrected.                                                                                                                      |
| A2 `setup.py` only, no `pyproject.toml`                                          | Confirmed, and elevated: the missing constraints are the mechanism behind findings 1-3.                                                        |
| A3 Tests are demo scripts                                                        | Confirmed. Elevated: absence of tests is why findings 1-6 shipped.                                                                             |
| A4 `netaddr` is dead upstream                                                    | Partly corrected: the dependency is **not** broken (netaddr 1.3.0 satisfies every call site). Reclassified as a licence/maintenance reduction. |
| A5 Duplicate README, orphan `index2.rst`                                         | Confirmed.                                                                                                                                     |
| A6 Mutable default arguments                                                     | Confirmed at `radssh/authmgr.py:285`, `radssh/config.py:183`, `radssh/core_plugins/vcr.py:33`, `radssh/ssh.py:69,169,428`.                     |
| A7 `hostkey.py` deprecation warning                                              | Confirmed at `radssh/hostkey.py:21` (`FutureWarning`, removal in 2.0).                                                                         |
| A8 `colorama.initialise.init()`                                                  | Confirmed at `radssh/shell.py:56`.                                                                                                             |
| A9 `install` script                                                              | Confirmed.                                                                                                                                     |
| A10 FAQ is stale                                                                 | Confirmed.                                                                                                                                     |
| P0 "Add console scripts"                                                         | **Challenged:** unsafe as written. See finding 8 and Phase 1.2.                                                                                |
| P1 "Port `netaddr` → `ipaddress`"                                                | Descoped from P1 (see Deferred).                                                                                                               |
| P1 "Fix mutable defaults", "Fix `colorama.initialise`", "Deprecate `hostkey.py`" | Carried into Phase 2.6 and Deferred.                                                                                                           |
| P2 CI, ruff, mypy, remove `index2.rst`                                           | Carried into Phase 3.3 and 4.4.                                                                                                                |
| P3 `Cluster` context manager                                                     | Carried to Deferred. **Verified** `Cluster` has no `__enter__`/`__exit__`.                                                                     |

New in this pass, absent from the first: findings 1, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, and the 11 documentation corrections.

New in the third pass: findings 17-21, the corrections to this document's own claims, and the documentation work recorded above.

## Style conformance

Guidance applied to this document and to the `docs/` tree, for future writing.

- **Voice.** Address the reader as `you`. Use the present tense and the active voice. Prefer short sentences; aim for one idea per sentence.
- **Terminology.** Use consistent names: `host`, `cluster`, `command`, `*command`, `plugin`, `known_hosts`, `key type`, `virtual environment`. Do not alternate with synonyms.
- **No filler.** Do not use `simply`, `easily`, `just`, `simply put`, `obviously`, `of course`, `in order to`, `leverage` (use `use`), or `utilize` (use `use`).
- **No Latin.** Use `for example`, `that is`, `versus`, `etc.`, not `e.g.`, `i.e.`, `vs.`, `et al.`.
- **Serial comma.** Use it.
- **Headings.** Sentence case. No punctuation at the end.
- **Code.** Wrap file names, module paths, settings keys, command names, and code identifiers in backticks. Use fenced blocks with a language label for commands and code. Put the literal command in the block, not in prose.
- **Placeholders.** Angle brackets in commands (`<venv>`, `<host>`), and say what they mean.
- **Verbs for instructions.** `Run`, not `Execute`. `Enter`, not `Type`. `Install`, not `Get`.
- **Normative keywords.** `must` (requirement), `may` (permission), `should` (recommendation), `can` (capability). Use them only with that meaning.
- **Numbers.** Spell out one through nine in prose; use numerals for versions, counts, and measurements.
- **Sentence-case headings for tables**, and put the noun first in table rows so rows scan.
- **Diátaxis placement.** A tutorial teaches a first success. A how-to guide achieves a named goal. Reference is a description of what exists. Explanation builds a mental model. Keep the audit out of those four quadrants and record it as an internal report; put user-visible consequences in the matching quadrant.
- **Label uncertainty in engineering docs.** Mark **Verified**, **Inference**, and **Opinion** where a reader would otherwise guess. Do not present an inference as a verified fact.
