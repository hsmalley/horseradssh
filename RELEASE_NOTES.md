# Unreleased

Code and documentation work on top of the 1.3.0 baseline. The documentation pass came first; the code changes below accumulated with it.

## Code changes

- **Host keys:** the deprecated `radssh.hostkey` module is removed, and `radssh.known_hosts` now reads `ssh-ed25519`, every `ecdsa-sha2-nistp*` curve, and OpenSSH certificate lines. The verification path is covered by tests for accept, conflict, strict-refusal, prompt decline, prompt accept, and the `CheckHostIP` branch.
- **Private key loading:** `_importKey` is one key-type loop instead of four copies. Encrypted non-RSA keys (ed25519, ECDSA) now unlock — the old code handed the passphrase only to `RSAKey` — and failures name the key type that produced them.
- **Failed jobs no longer take down their readers:** ordered output, `*grep`, `*match`, `*lines`, `*words`, the jumpbox connect path, and the API sample all handle a job whose result is the exception rather than a `CommandResult`.
- **`*cd` accepts paths with spaces:** the line is rejoined, and only the whitespace tail is quoted so the remote shell still expands a leading `~` or `$VAR`.
- **Alias loading:** stray output from a sourced shell file no longer disables the plugin, aliases apply after `!!`/`!nnn` expansion, and startup can no longer deadlock on a full output pipe.
- **Plugin and thread hygiene:** `*add` shares the session console and shuts down its temporary thread pool, `*tunnel` keeps the session settings, tab completion closes its SFTP client, `*propagate` cleans up its temp file, `*sftp`/`*run` validate their arguments, and `KnownHosts.conditional_add` no longer holds the module lock while prompting.
- **Cluster API:** partial or omitted `defaults` are filled from the built-in settings, `ssh_config` loads for API callers the same way it does for the shell, the thread pool is floored at one, and `AuthManager(auth_file="~/...")` expands the path instead of silently loading nothing.
- **Temporary settings:** `Cluster.settings(**overrides)` is a context manager that applies overrides and restores the previous values on exit, including on exceptions; unknown names raise before anything is applied. `*get` uses it instead of saving and restoring `output_mode` by hand.
- **Console and dispatcher:** deprecated threading APIs are replaced, the console thread pairs `task_done` with a successful `get`, and the host-key prompt path was extracted for testing.
- **ANSI gating:** escapes are written only where they render. The default `color` formatter, the title-bar status sequence, and the API console default check `NO_COLOR`, `TERM=dumb`, whether stdout is a terminal, and (on Windows) that colorama is up — so redirected output and `dumb` terminals get plain text instead of literal escape codes. An explicit `shell.console=<module>.<function>` formatter is used as given.
- **Auth file permissions:** `AuthManager.read_auth_file` refuses to load an auth file that group or others can reach (POSIX only — Windows ACLs do not surface as permission bits), warning with the mode and the `chmod 600` fix before skipping it, the same non-fatal path as a missing file.
- **`KnownHosts.save()` writes 0600:** known_hosts decides which host keys are trusted, so an existing file is tightened to 0600 instead of keeping the mode it was created with.
- **`*sh` drops `os.system`:** the subshell is `$SHELL` (falling back to `bash`) spawned by `subprocess.run` on an explicit argument list, and `RADSSH_CONNECTIONS` is scoped to that child instead of leaking into RadSSH's own environment through `os.putenv`.
- **Interactive input:** `run_command(template, initial_input=...)` writes to each command's stdin as the session opens. The shell uses it for `sudo`: one local password prompt per command line, `sudo -S` inserted automatically (an empty answer feeds nothing, for `NOPASSWD` setups), so the password crosses the encrypted channel stdin — never argv, a file, or the log. `force_tty` hosts are skipped with a console message; their line discipline would echo the input back.
- **GSSAPI (Kerberos) authentication, opt-in:** `gssapi=on` (or `AuthManager(gssapi=True)`) tries `gssapi-with-mic` first where the server offers it, using ssh_config's `HostName` as the GSS target. Availability is feature-detected: Paramiko 5.0.0 removed GSSAPI entirely, so on Paramiko 5 — or without the python `gssapi` provider — RadSSH logs why and continues with the other methods. Every attempt failure also falls through.
- **Diagnostic:** `python -m radssh` survives a `distro` release that drops `linux_distribution()`.
- **CI:** the full pre-commit suite (markdownlint, prettier, bandit, shellcheck, editorconfig-checker) runs in CI, and pull requests no longer build twice.

## Known limitations

- Not published to PyPI: install from a source checkout (`uv pip install .`). PyPI's `radssh` package is the unmaintained upstream, frozen at 1.1.2.
- Host-key verification reads `ssh-ed25519`, `ecdsa-sha2-nistp256/384/521`, `ssh-rsa`, and OpenSSH certificate lines (`*-cert-v01@openssh.com`: the embedded key loads, so a cert-pinned host compares on the same name and fingerprint as its plain key) from `known_hosts` (`ssh-dss` only on Paramiko builds that still ship `DSSKey`). `@cert-authority` entries load but are not consulted — paramiko exposes no CA-signature API, so CA-chain trust is upstream-blocked. Ed25519 works for client authentication.
- Supported range: Python 3.14+ with Paramiko 4 or 5, declared in `pyproject.toml` (`requires-python`, `paramiko>=4`) and verified on Python 3.14.10 with Paramiko 5.1.0. CI runs the test suite across Python 3.14 and 3.15 with Paramiko 4 and 5.
- GSSAPI authentication is **not verified end-to-end**: there is no KDC test fixture (the audit's own note). Tests cover feature detection against both Paramiko lines, the `gssapi=on` gate, the attempt against a fake transport, and fall-through on failure. On Paramiko 5 GSSAPI is impossible (removed upstream in 5.0.0); `gssapi=on` there logs why and uses the remaining methods.

## Documentation changes

- Replaced `docs/audit.md` with a second-pass audit. Each defect carries a file and line reference, a severity, a **Verified** / **Inference** / **Opinion** label, and a reproduction command. The plan is phased and uses `uv` for environments, locks, and tool runs.
- `docs/how-to/install.md`: added a supported-version matrix, `uv` install instructions, an interpreter pin (`.python-version`), and an install check (`python -c "import radssh.plugins"`) that replaces the diagnostic module as the primary verification.
- `docs/how-to/write-a-plugin.md`: documented the `radssh.plugins` import path, the semicolon separator for the `plugins` setting, the system plugin directory derivation, and the docstring requirement for `*help`.
- `docs/explanation/host-key-verification.md`: added a "Known limitations" section naming the supported key types and the per-mode failure behavior.
- `docs/reference/api.md`: corrected the `KnownHosts` signature (`filename=None`) and the `mux` argument description.
- `docs/reference/star-commands.md`: corrected `*error` to the registered name `*err`, and added `*propagate`, `*genders`, `*chef`, and the `*?` alias.
- `docs/reference/config-settings.md`: documented the `;` separator for `plugins` and the `auto_tty` implementation gap.
- `docs/reference/cli-modules.md`: documented the six CLI modules, the `horseradssh` console script, and the supported-version statement (an earlier per-module status table described pre-modernization failures and was removed).
- `docs/explanation/migration-and-roadmap.md`, `docs/reference/faq.md`, `FAQ.md`, `README.md`: replaced the "Python 3.5+" and "Paramiko 2.7+" claims with the verified compatibility window.
- `docs/TODO.md`: reorganized the pending list by audit phase, and reclassified the `netaddr` migration — netaddr 1.3.0 provides every symbol RadSSH uses, so it is a dependency reduction, not a breakage fix.
- `docs/TODO.md`: the "executor classes" line (inherited from the pre-fork SVN TODO, never specified) is resolved as superseded by the sequenced plan in `docs/planning/03-features-remediation-and-agents.md` — command execution needs no new design, and the executor that ships is the runbook executor.
- Consolidated the two FAQs: the root `FAQ.md` is deleted, and its questions (remote host types, username override, the optional settings file, the `exit 1` return-code demo, standard-library-only bundled plugins) now live in `docs/reference/faq.md`, which is the single FAQ.
- `CHANGELOG.md`: added as a concise index over `RELEASE_NOTES.md` — Unreleased fork work, the untagged 1.3.0 baseline, and the upstream 1.1.2-and-earlier releases — so the conventional file exists without a second copy of the detail to drift.

## Features

- Starting with the 1.3.0 release, RadSSH has dropped support for all versions of Python 2. Users who still require a Python 2 runtime should install version 1.1.2. In the HorseradSSH tree the floor is Python 3.14 with Paramiko 4 or 5, declared in `pyproject.toml` (`requires-python`, `paramiko>=4`) and verified on Python 3.14.10 with Paramiko 5.1.0; see Known limitations above.

- Added support for ed25519 keys for user authentication (1.3.0)

- Windows platform is now supported as of 1.1.2

- Plugins can now supply custom console formatters. Set config option to `<plugin>.<formatter>` to enable it within radssh.shell. See `radssh/plugins/formatters.py` for examples. (Thanks to Mark Kelly for inspiration) [ Added in 1.1.2 ]

- New plugin: **\*cd** to mimic a persistent change of current working directory [ Added in 1.1.2 ]

- New module for host key handling and validation, closer to the functionality of OpenSSH. Significantly improved performance when operating with very large known_hosts files.

- Now relies on standard OpenSSH config file settings for options related to connection, host key validation, and user authentication. Many, but not all options are supported.

  ### Connection Options Supported

  Hostname, Port, LogLevel, ConnectTimeout, Ciphers, KexAlgorithms, Macs, ProxyCommand, LocalCommand, PermitLocalCommand

  ### Hostkey Validation Options Supported

  GlobalKnownHostsFile, UserKnownHostsFile, StrictHostKeyChecking, HostKeyAlias, HostKeyAlgorithms, HashKnownHosts, CheckHostIP

  ### User Authentication Options Supported

  User, PreferredAuthentications, KbdInteractiveAuthentiction, PasswordAuthentication, PubkeyAuthentication, NumberOfPasswordPrompts, IdentityFile, IdentitiesOnly, BatchMode

- Added support for ECDSA key files for user authentication.

- Now supports Paramiko version 2.0, and cryptography.io. Installations using Paramiko 1.X can continue to be used along with the unmaintained PyCrypto module. [Historical: the HorseradSSH fork requires Paramiko 4 or 5 — see Known limitations]

- Improved support for specifying explicit port and username with URI style formatting (user@host:port).

## Issues fixed

- #49 Runtime information no longer calls `platform.linux_distribution()` which was removed from the standard library. Now it will use `distro.linux_distribution()`, if available, or just `platform.platform()` if distro module is not available.
- #45 Ctrl-C in the time window between input parsing and command invocation is handled gracefully (1.3.0)
- #47 Fix TypeError under Python3 in regular expression filtering (1.3.0) [Eduardo Orochena]
- A missing _plugins_ directory is no longer a fatal runtime error.
- StreamBuffer closing is no longer vulnerable to **Queue.Full** exception.
- Fix thread contention issue when prompting user for passwords and accepting new host keys concurrently.
- Ordered output mode fixed under Python3. [ Fixed in 1.1.1 ]
- Improve behavior when connection is dropped by server during authentication. [ Fixed in 1.1.1 ]
- Fix CPU usage when using **\*tty** (#25 Thanks to Mark Kelly for report & fix) [ Fixed in 1.1.2 ]
- Fix crash during saving of session command history (#32 Thanks to Russell Wagner for report)

## Enhancements

- New configuration option `auto_tty` to enable launching directly into `*tty` mode when the connected cluster consists of a single host. [Mark Kelly] (1.3.0)
- New configuration option `ordered_placeholder` to control whether or not "[No Output]" is printed for ordered output when the command for that host contained no output. [Mark Kelly] (1.3.0)
- Dropped support for RSA-1 entries in `known_hosts` file. This format has not been supported by OpenSSH for quite some time.
- Reworded user prompt when encountering a restricted command.
- Command result summary explicitly lists return codes and hosts when any host returns a non-zero status.
- Formerly deprecated configuration options are now categorized as "obsolete", since attempts to use them are ignored.
- New "obsolete" configuration options, and their corresponding SSH Config option names:

  | Obsolete RadSSH Option | Current SSH Option    |
  | ---------------------- | --------------------- |
  | hostkey.verify         | StrictHostKeyChecking |
  | hostkey.known_hosts    | UserKnownHostsFile    |
  | ssh-identity           | IdentityFile          |
  | ssh-agent              | IdentitiesOnly        |

- Added new config option **ssh_config** to allow overriding the default location of the user SSH Config file (~/.ssh/config).
- `~/.ssh` directory will be created at startup, if it does not exist. [ Fixed in 1.1.2 ]
- Added new config option **show_altered_commands** (default: off)

## Plugin enhancements

- Plugin loading will now update plugin settings from the user configuration file prior to calling the plugin's `init()` function. (1.3.0)
- **\*cd** allows configuration settings for initial `curr_dir` (default: ~) and new option `paths` allowing dynamic appending to the remote side `$PATH` environment variable prior to command execution. [Mark Kelly] (1.3.0)
- **\*tty** allows configuration setting for the time delay value, via `plugin.star_tty.prompt_delay`. Default value updated to 5 seconds [Inspired by Mark Kelly] (1.3.0)
- **\*tty** allows configuration setting for `plugin.star_tty.rc_file`, specifying a filename with commands to invoke at the start of a `*tty` session, similar to having commands in a .bashrc file. [ Mark Kelly] (1.3.0)
- Console formatter will safely revert back to one of the built-in formatters, if the specified plugin fails to load. (1.3.0)
- Sample formatter ansi256_rj fixed call for Python3
- **\*enable** now includes explicit count of hosts when all hosts enabled.
- **\*drop** with no arguments will now drop hosts that are not connected/authenticated.
- **\*add** now handles URI style (user@host:port) format; lists summary of connections added to cluster.
- Shell alias definitions now support escaped single quotes.
- **\*result** can include > and >> to save/append to local file [ Added in 1.1.1 ]
- **\*history** added to alias plugin, with support for `!nnn` replay of command by history number [ Added in 1.1.1 ]
- **\*tty** no longer raises "Resource temporarily unavailable" exceptions. [ Fixed in 1.1.1 ]
- **\*sftp** now silently ignores `chown` errors

## API changes

- hostkey module removed in favor of the new known_hosts module (it was scheduled for removal in 2.0; the fork removed it earlier).
- AuthManager will no longer support parameters **include_agent** or **include_userkeys**. Settings are now controlled by the OpenSSH configuration options.

## Known issues

- ~~Paramiko ProxyCommand may not function correctly under Python 3 (<https://github.com/paramiko/paramiko/issues/673>)~~ Fixed in Paramiko 1.16 (the issue closed in July 2016). The test suite does not exercise ProxyCommand, so regressions there would reach you first.
- ~~Ability to mix & match hostnames and IP addresses leads to many sorting issues under Python3 (#21)~~ [ Fixed in 1.1.1 ]

## Additional notes

- **PyCrypto** is not supported. The fork requires **cryptography** (installed as a Paramiko dependency) together with Paramiko 4 or 5; the PyCrypto fallback and its migrate-away warning were removed with the fork. Upstream RadSSH 1.x worked with PyCrypto and Paramiko 1.X.
- **Paramiko** library does not include support for OpenSSH configuration _Match_ blocks, so currently these are not supported for RadSSH configuration options as well.
- Upstream RadSSH 1.1.0 supported Python 2.6 and 3.2, both long end-of-life. That support ended with 1.3.0, which dropped Python 2 entirely (see Features above).
