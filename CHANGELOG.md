# Changelog

The itemized record of work done between releases, in [Keep a Changelog](https://keepachangelog.com) shape: every fix and change as it lands, grouped under the release that shipped it. For the skim instead of the list—breaking changes, security fixes, and major features per release—see [RELEASE_NOTES.md](RELEASE_NOTES.md).

## [Unreleased]

- **File transfer crosses to a `mitogen` session:** `Cluster.sftp` used to
  skip every non-paramiko session silently, so `*sftp`/`*push`/`*tar` on a
  `mitogen` cluster moved zero files and said nothing (the characterization
  test even called those hosts unreachable). A live session without SFTP now
  dials paramiko per host - the same per-host fallback a tunneled socket
  takes - through the normal connect path (host keys, `ssh_config`,
  authfile), closing the one-shot transport after the put, and a failed dial
  lands as that host's job failure in the report instead of silence; parked
  failures and sockets keep skipping. `*propagate`'s source fetch takes the
  same dial (its old guard called a live `mitogen` host "has no authenticated
  connection" - the wrong condition) and closes what it dialed, never what
  it borrowed. Remote path completion names the real condition too:
  "needs a paramiko session (`transport_backend=mitogen`)" instead of "No
  authenticated connections" against a fully connected cluster, and `*tty`
  skips a live one with "needs a paramiko session" where "(not
  connected)" was meant for a parked failure. The config comment and the
  settings row now say what happens:
  transfer dials paramiko
  per host. The design went to the System One classifier (`clef:cloud`): the
  per-host dial beat building Mitogen's FileService transfer at 0.96, reuse
  over new surface with no measured case for bulk bytes. Seven tests pin
  the three session shapes, the dial failure, the completion and `*tty`
  messages, and the three `*propagate` paths. Live evidence: a `transport_backend=mitogen`
  shell against a 2-host `WITH_PYTHON` fleet landed identical content on
  both hosts through `*sftp` and `*propagate`, with the exec marker after;
  the one EXCEPTION was the fixture's documented shared-filesystem
  confirm-stat race (one container behind every port), which plain paramiko
  hits too. `star_sweep`: 45 passed, 0 failed, 1 skipped. Suite: 831 passed.

- **The optional Mitogen back end item closes:** exec + streaming, the
  session-introspection seam, the exit-path teardown with all four
  acceptance criteria ticked, and now file transfer. The last open scope
  retires instead of queues: Mitogen's own `sudo`/`via`/`kubectl` Router
  methods stay unused - local `sudo` doesn't apply to remote fleet targets,
  jumping is RadSSH's own jumpbox, and kubectl was the retired planning
  tree's deferred Kubernetes item (the classifier agreed at 0.97).
  `docs/TODO.md` keeps only the second-round mutation survivors; the
  decision record stays on the migration and roadmap page.

- **The session-introspection seam opens at its one paramiko-shaped step:**
  the sixth `TransportBackend` operation is `apply_force_tty`.
  `update_connections` used to run the force_tty arm inline against every
  authenticated session - the `remote_version` match, then
  `open_session`/`get_pty`/`invoke_shell` and the signon - the raw paramiko
  channel API on whatever session it held. A session without channels raised
  `AttributeError` and the host was filed as a failed connect while it was in
  fact connected; only the Mitogen sentinel `remote_version="Mitogen"` kept
  that from happening, a contract nothing enforced. The arm moved verbatim
  to `ssh.apply_force_tty`, late-bound by `ParamikoBackend` - tests that
  replace the module function drive the same path - and `MitogenBackend`'s
  method is an explicit no-op - its `remote_version` is now a truthful
  `%ssh_version%` value instead of a sentinel dodging an inline match. What
  stayed outside the seam, and why, is in the protocol's docstring: `status`,
  `connection_summary` and keepalive read only the session surface
  `is_session()` checks, and retry classification reads the shared exception
  vocabulary `translate_connect_error` already writes into - both pinned by
  test, neither needing a hook. The name and the scope were put to the
  System One classifier (`clef:cloud`): `apply_force_tty` scored 0.90 over
  three alternatives, the force_tty-only scope 0.88. Pinned by the
  delegation list gaining `force_tty`, a dispatch test through
  `update_connections` (defaults and console identity included), and a
  Mitogen no-op test fed `force_tty="Mitogen"` - the id that matched under
  the inline arm. Suite: 824 passed.

- **An abrupt exit now tears the Mitogen back end down:** the open item's
  first acceptance criterion. A `MitogenBackend` arms both exit paths when
  it's constructed: `atexit` covers every interpreter exit (normal,
  exception, Ctrl-C), and SIGTERM/SIGHUP - whose default action ends the
  process without `atexit` - become `SystemExit(128+N)` that reaches it.
  What that buys is determinism: the broker's ssh children die through
  Mitogen's reaper instead of depending on orphaned children noticing a
  dead master - the spike's SIGTERM kill left 79 orphaned python3
  processes on the targets. A handler someone else installed keeps the
  signal (armed only over `SIG_DFL`), and a worker-thread construction -
  connections run on worker threads - skips installing and keeps the
  `atexit` cover. A SIGKILL stays unhandled, stated plainly in the
  docstring and the decision record. Pinned by four tests that invoke the
  recorded hooks as interpreter shutdown would. Delivered by
  `benchmarks/mitogen_spike.py --mode lifetime`, which sends SIGTERM to a
  connected control node over a live fleet and counts the fleet's live interpreters against their baseline: N=5, 5/5 connected, exit
  143, 0 interpreters after against 0 before, pass. The fleet's PID 1 is
  `tail -f /dev/null` and never reaps, so exited targets show as zombies -
  the probe counts live states, where a pgrep-style count would have read
  every reaped-but-unclaimed process as a leak.

- **A filed `BatchMode` can no longer refuse accept mode:** the `-F` file
  RadSSH points ssh at is its own resolved `ssh_config`, where `BatchMode yes`
  pairs naturally with `StrictHostKeyChecking no` - and BatchMode killed
  Mitogen's acceptance prompt before ssh could ask it, so every accept-mode
  host failed with "Host key verification failed" (found by the lifetime
  run: criterion 4's defect arriving through `-F` instead of `ssh_args`).
  `ssh_options` now passes `-o BatchMode=no` for accept mode only: command
  line beats the file, Mitogen answers the prompt over its pty, and enforce
  mode - which never prompts - keeps the file as written. The same pass
  corrected two comments that explained the old hardening by "ssh keeps the
  LAST value": `ssh -G` shows it keeps the first, so Mitogen's own options
  win conflicts and RadSSH's posture rides on its `check_host_keys` argument.
  Pinned by the accept/enforce pair test and the exact-order slice in the
  settings test; verified live by the same lifetime run (5/5 connected
  through the scripted config pair).

- **The Mitogen item's four acceptance criteria close:** all ticked,
  each against its test - the error mapping and the `ssh_args`
  hardening carried theirs already (re-verified), the abrupt-exit one rides
  the lifetime mode, and the footprint now sits where users look: the
  `transport_backend` row of the settings reference carries the ~6 PID /
  ~18.4 MB per host a held session costs its targets. The item itself stays
  open for the next seam (session introspection) and the transfer and
  `sudo`/`via`/`kubectl` methods, each with its own tests.

- **Workflows split by purpose; the duplicate release run removed:** shipping a release used to run the full CI matrix twice—the main push and the tag push built the same commit twice over and discarded one set of binaries. `ci.yml` (now named **Verify**) runs verification only, on pushes, pull requests, and manual dispatch, with per-ref concurrency so a burst of PR pushes cancels superseded runs; the artifact jobs moved to a new tag-only **Release** workflow (`release.yml`) whose first step refuses to ship a commit Verify hasn't green-lit—the API check replaces the duplicated matrix instead of rerunning it. **Pages** (now **Docs site**) deploys only when `docs/` or `mkdocs.yml` change, and every job carries a human-readable check name (Style & security hooks, Ruff lint & format, mypy strict type check, Tests, Changed-line coverage, Package & release, Linux binary, macOS binary, Attach binaries to release). A release went from 23 job runs to 12; a code-only push from 11 to 8.

- **Deferred work retired from the open list:** runbooks (wish-listed 2026-12-04) and the session-wide output budget that 2.2.1 deferred behind an N=10,000 baseline are dropped rather than queued—the documented envelope stays N=1000, where the 4 MiB `quota.bytes` default bounds a session at 4 GiB, and the Mitogen path claims nothing above N=2000, so its N=5000 target-memory spike run is retired with the claim. The runbook schema proposal and the rest of `docs/planning` leave the working tree with their history in git. What remains on the open-work list is the optional Mitogen back end and the second-round mutation survivors recorded below; `docs/reference/api.md` and `radssh/results.py` no longer describe results in runbook vocabulary.

- **The mutation survivors triaged at 2.2.2 are closed:** each named gap died to a test that asserts the exact message, row, or file line—substring asserts pass mutmut's XX-marker mutants, so every log and error oracle here compares whole messages. `run_local_command`'s never-traversed `PermitLocalCommand` body: 0 of 94 killed → 86, the 8 left equivalent (default-value variants that all still read `!= "yes"`, `usedforsecurity` on/off, `UTF8`/`utf8`); `_resolve_hostname`'s `gaierror`/search-suffix branches: 23/23; `conditional_add`'s unobserved `hash_hostname` default: 45 of 53 plus 7 prompt-loop timeouts and 1 equivalent, with ask-mode + `hashknownhosts` now pinned end to end; the blind `limit_transport_algorithms` oracle, which initialized the transport to the tuple it then asserted, now starts outside the config's answer: 56/56. The map-of-gaps closed beside them: `dump_auth` 90/91 (1 equivalent), `_importKey` 87/87 with a logger oracle per path, `_dsa_key` 7/7, `Cluster.status` 26/26 (every state row exact), and `setup.py`'s untested TUI behind a scripted-screen harness—module no-tests 569 → 0, kill rate 32% → 72%, `run_tui` 20/20, `setup.py` coverage 56% → 94%. Full rerun: 10,135 mutants, 6,891 killed (61% → 68%), no-tests 681 → 112, security modules `authmgr` 73% → 86%, `ssh` 67% → 75%, `known_hosts` 70% → 73%; suite 729 passed (+45 since 2.2.2), combined coverage 86% → 90%. One gate fix rode along: the audit could no longer collect, because `tests/test_mutant_histogram.py` reads `scripts/mutant_histogram.py` beside itself and `scripts/` was never in mutmut's `also_copy` (added after the last full audit).

- **Transport calls route through a back end seam:** the optional Mitogen back end had nowhere to plug in—`Cluster` called the paramiko module functions directly at its connect, exec, persistent-session, and close dispatch sites, so a second transport meant editing every site, and the connect/exec flow couldn't be driven without a live paramiko `Transport`. A `TransportBackend` protocol now owns those four dispatch-job operations; `ParamikoBackend` delegates to the unchanged functions (late-bound, so tests that replace them still drive the same path), and `Cluster` takes an optional `backend=`. Session introspection outside the seam (`update_connections`, `status`, retry classification) stays paramiko-shaped—that item's next seam. Pinned by `tests/test_transport_seam.py`: a real `Cluster` against a recording back end (connect/adopt, exec/collection, initial-input withholding, signoff/close), the facade's delegation, and the shell loop's line-to-transport path. Suite: 743 passed.

- **The authfile line formats land as tests:** `read_auth_file`'s surviving mutants concentrate in line formats beyond the paths the dump tests reach (`docs/TODO.md`'s second-round item). Tests now pin the parses where a mistake changes authentication outcomes: a two-field `PKCSOAEP256` line registers as the default password (not a scoped one), a three-field `keyfile` line scopes the key to its filter, the documented wrong split of `password|p@ss|word` stays exactly as documented, a non-UTF-8 authfile is skipped whole so its good first line never loads, and a mistyped type on a scoped line warns instead of landing in a password slot. `RSAES_OAEP_Text.__str__` rides along: bytes decode to str, and the decrypt caches on `is None` so an empty decrypted password decrypts once, not on every call. Suite: 750 passed.

- **Bandit's B110 exemption is scoped inline:** the blanket `--skip B110` in the pre-commit config exempted every current and future `try/except/pass` in the package to cover two intentional fallback chains (`star_tty`'s `rc_file` read, `Cluster.enable`'s peer match). Both now carry `# nosec B110` with their reason inline, so a new except-pass lands flagged instead of silently exempt. The `enable` chain's except arm was also untested; it's now pinned (one unreadable peer address neither matches nor aborts the scan). Suite: 751 passed.

- **`make mutmut` scopes to one module:** the mutation audit was whole-tree only (about 10k mutants) even when the open question was one module's survivors (`docs/TODO.md`'s second-round item). `make mutmut MODULE=authmgr` now runs the `radssh.authmgr.*` mutant id pattern (the pinned mutmut accepts wildcard patterns) and tails the histogram to that module's functions. mutmut's cache rule rides along: the first run after a test edit also re-runs every mutant those tests affect, filter or not.

- **The open-work list is criteria only:** the Mitogen decision record (measured crossover, N=1000 envelope, per-host footprint) moved to `docs/explanation/migration-and-roadmap.md` (section "Optional transport back end"), and `docs/TODO.md` now carries acceptance criteria and pointers where it carried narration. The closed triage numbers it repeated were already recorded in this file, and its "Feature status" paragraph duplicated them a second time.

- **The developer loop gets its gaps named:** `benchmarks/sshd_fleet.sh` exits up front with a clear message when podman is missing instead of dying mid-setup, and `make quick` offers a fast inner loop (ruff plus `pytest TESTS=...`) beside the full hook suite. The project `AGENTS.md` now carries a definition of done and the rule that a gate that can't run is named in the commit body rather than silently skipped.

## [2.2.2] - 2026-12-07

The code-review round: the 41 findings from a line-by-line read of 2.2.1 landed across the output quotas, the host-key trust path, the connection lifecycle, and the star commands—40 fixed, one closed as already documented—and two defects the fix work itself found (a seventh bare prompt the review's enumeration missed, and a dropped doc fix caught by re-checking the plan against the tree). The one major was a broken contract: `quota.bytes` documented as bounding stdout and stderr counted stdout alone. Every item is pinned by a regression test, most proven red against the pre-fix code before the fix landed. A simplicity pass closed the round: each comment reduced to its reason, and nothing in the tree references a review document this repository doesn't ship.

- **The output quotas count both streams:** `quota.bytes` and `quota.lines` counted stdout alone while the config reference promises the caps bound a host's captured stdout and stderr—a command spewing to stderr grew session memory without bound, the exact runaway the byte cap exists to prevent, and the lines cap missed stderr floods entirely. Both now count the two streams together, the documented contract chosen over re-documenting the narrower behavior. Pinned by tests that flood stderr alone past each cap and assert the `*** Byte Limit ***` and `*** Line Limit ***` markers.
- **Host keys compare as keys, not digests:** accept and `@revoked` decisions matched on paramiko's `get_fingerprint()`—the MD5 of the key blob—so trust rested on a 128-bit digest instead of the key material; both sites now compare key type and blob. Refusal messages print 1-based known_hosts line numbers (they printed the 0-based storage index, misdirecting a spoofing investigation), the accept prompt shows a SHA256 fingerprint beside the legacy MD5 so out-of-band comparison matches `ssh-keygen -lf`, a non-UTF-8 byte in a comment no longer crashes verification mid-connect (OpenSSH reads the file byte-oriented), a known_hosts that exists but can't load logs at error while a merely missing file stays quiet (accept-new would otherwise trust on first use across the fleet on one permission-broken file), and `save()` to a second filename no longer poisons the load cache for that name.
- **Connection lifecycle leaks closed:** an exception during authentication leaked its socket and transport thread—only the handshake phase was guarded, and the leak hit exactly the mid-connection resets a fleet-retry fights. `ConnectTimeout 0` now means no timeout as OpenSSH reads it, instead of a non-blocking connect that failed every non-loopback dial instantly. A cluster built from transports handed to it (the `multiplex()` shape) no longer closes the giver's live sessions on exit. The shell closes its cluster on every exit path, including the playback fail-fast re-raises that used to leave transports and dispatcher threads until interpreter exit. Console state now exists before its background thread starts, so a queue item consumed during construction keeps its recent-history entry.
- **Star commands and plugins:** `*tty` relays stdin with `sendall`—paramiko's `send` may write fewer bytes than given and the count was discarded, so pastes and fast typing truncated silently. `*lines` and `*words` lost the phantom empty final row that a byte-split over the trailing newline always produced (`*words` now pins repeated-word counts). `*get` suffixes colliding file names (`name`, `name.2`) instead of silently overwriting collected evidence. `*pushkey` quotes its `user@hostname` comment for the remote shell (a quote, `$`, or backtick in either was evaluated fleet-wide). `*err` no longer raises `AttributeError` at the dispatcher over a non-`CommandResult` result. The alias plugin's `!!` and `!$` detection matches its substitution scope (whole-word tests against substring replacement disagreed). The `pkcs` CLI reports failed operands and continues instead of dying on a bare traceback.
- **Credential and prompt hygiene:** all seven interactive prompts now hold the console mutex—six sites used bare `input()` or `getpass` (the `%var%` prompt, `*vars`, `*pushkey`, the jumpbox reauth loop, the restricted-command confirm, the connect-list prompt) along with the main command prompt the review's list missed, so a prompt could interleave with console output. The debug log prints a constant instead of a password mask whose length was the password's length. Session IDs use `uuid4` (uuid1 embeds the host MAC). The API sample prefers `RADSSH_PASSWORD` or a no-echo prompt over a password on the command line; `--password=` stays as a documented convenience that leaks to `ps`. An unreadable authfile logs an error instead of failing silently into later auth failures.
- **Small correctness fixes:** `stalled_job_buffer` parses through `config.parse_int` like every other numeric setting (warn and fall back instead of a startup traceback); EOF names the end of input instead of printing `print(e)`'s empty line; the merged `out.log`/`err.log` keeps the first line's indentation that `strip()` ate while per-host logs kept raw bytes; the authfile dump no longer reports the authfile's file name as the login username; `filter` no longer shadows the builtin in the loader and dump; `StreamBuffer`'s queue parameter no longer shadows the `queue` module in its own annotation; a dead `__main__` guard is gone.
- **Documentation:** the authfile format reference now states the one thing the parser can't recover—a password containing `|` is silently re-split, and the wrong split is indistinguishable from a scoped entry. The host-key explanation page's compare-on wording and the network-ceiling comment beside `MAX_NETWORK_HOSTS` now match the code. The command-safeguard bypasses were already documented in the config reference; that review item closed as already satisfied.
- **Suite:** 684 passed (+45 since 2.2.1), 86% combined coverage, `mypy --strict`, ruff, and the full pre-commit suite clean; `make diffcov` at 100% changed-line coverage across the round. `star_sweep` against a live podman fleet: 45 passed, 0 failed, 1 skipped (`*tty` included under a real pty). Two gates join the round: `make smoketest` builds and boots every release artifact (wheel install, standalone binary, air-gapped bundle), and the mutation audit now prints a per-function survivor histogram so the pre-release triage reads security modules first.

Highlights: [RELEASE_NOTES.md → 2.2.2](RELEASE_NOTES.md#horseradssh-222)

## [2.2.1] - 2026-12-06

The distribution round, cut partly to exercise the new release pipeline for the first time: standalone binaries and a CycloneDX SBOM now ride every release, every CLI module runs as `horseradssh <tool>` without an interpreter, and the per-host output quota defaults to 4 MiB instead of unlimited.

- **Releases carry standalone binaries:** a `v*` tag now attaches `horseradssh-<version>-linux-x86_64` and `horseradssh-<version>-macos-arm64` to the GitHub Release beside the wheels, so a target with no Python—or an unsupported one—downloads one executable and runs it: PyInstaller bundles CPython 3.14 with paramiko and cryptography inside. `horseradssh.spec` is committed as the build definition, and two things in it are load-bearing rather than incidental: `pathex` compensates for the editable install PyInstaller's module graph can't see (without it the bundle boots an empty namespace package and dies on `import radssh.shell`), and the plugin trees ride as data files because the shell discovers them by listing `.py` sources at runtime—omit them and the binary starts with zero `*commands` with no error to say why. Both build jobs smoke-test the bundle on every push (`--help` proves the interpreter and crypto stack start; the no-args run must list the loaded plugins), Linux builds inside an `ubuntu:22.04` container for glibc 2.35 compatibility instead of whatever `ubuntu-latest` carries, and a single job attaches binaries on tags so `SHA256SUMS` has one writer. `make binary` builds it locally; `pyinstaller` joins the `release` group (6.15.0 is the floor: first with Python 3.14 support).
- **Every release carries a CycloneDX SBOM:** `horseradssh-<version>-sbom.cdx.json` inventories the shipped component set—the locked runtime tree (paramiko, cryptography, bcrypt, PyNaCl, cffi) plus the CPython runtime as a platform component. It's generated from the package job's check venv, which now installs `uv.lock` first and the wheel `--no-deps`: the previous install floated to whatever PyPI resolved that day, already a patch ahead of the lock when this landed (cryptography 51.0.1 vs the bundled 51.0.0), which would have made the SBOM describe binaries that never shipped. The root component's version is stamped from the wheel because `dynamic = ["version"]` can't be read statically, and the file joins `SHA256SUMS` with the dists. Scope, stated plainly: the Python layer and the interpreter—native libraries inside the frozen bundle aren't broken out.
- **`horseradssh <tool>` runs the CLI modules everywhere:** the console script and the frozen binary dispatch their first argument to the same module `python -m` would run—`horseradssh setup`, `horseradssh config`, `horseradssh shell`, all seven from the CLI-modules reference—through runpy, so guards, argument slicing, and exit codes match (`--help` output is byte-identical across `python -m radssh.shell`, the console script, and both binary spellings). Dispatch lives in `radssh.cli`, shared by `[project.scripts]` and the PyInstaller entry; the tool modules ride as spec `hiddenimports` because static analysis can't follow runpy's string arguments. The tradeoff, stated plainly: a host whose name equals a tool word (`shell`, `config`, ...) can't come first on the command line—give another host first, or answer the connection prompt. Pinned by `tests/test_cli.py` (word list against the docs, config output against the module's own) and by `config`/`plugins list`/`shell --help` smoke runs inside the frozen bundle on both build OSes.
- **`quota.bytes` defaults to 4 MiB per host:** the per-host cap on captured stdout/stderr was `0`, so every host's complete output stayed in memory for the whole command and N chatty hosts was N times their output—the failure mode at fleet scale being the kernel's OOM killer with no diagnostic. The default is now `4194304`: a host over the cap ends with `*** Byte Limit (4194304) Reached ***` while every other host completes, bounding a 1,000-host session at 4 GiB (the fleet size the defaults assume; N times the cap is the arithmetic, documented in the config reference). A non-numeric value now falls back to the default rather than to unlimited, so a typo can't silently disable the bound. `*get` and `*tar`/`*tgz`/`*tbz` suspend the cap around their `run_command`: file bytes travel through the same captured stdout, and for `*get` a byte abort leaves the exit code unset, which gates the disk write—a large fetch would have been silently skipped. The aggregate budget that would bound 10,000 hosts is deferred behind extending `benchmarks/scale_baseline.py` to N=10,000 loopback with RSS recording. Pinned by tests: the shipped default, the bad-value fallback, and both exemption paths (cap suspended during the transfer, restored after).
- **The scale harness survives N=10,000; the documented envelope stays at N=1000:** two harness defects, not product bugs, capped every baseline attempt above 1000. The fleet ran a fixed `--pids-limit 16384` against N listener processes, so at N=10000 each session had two PIDs left to live for and connects died at exactly 3188 (10009 idle + 2×3188 = 16385, fork failures at the limit); `benchmarks/sshd_fleet.sh` now scales the limit as `3×count+1024` and scales the readiness deadline with count (10000 handshakes ≈75 s at `-P 64` against a fixed 120 s). The readiness loop also inherited the operator's `~/.ssh/config` (`ControlMaster auto`, `ControlPersist yes`): every check forked a permanent `[mux]` master holding its connection open, the fleet's `sshd-session` processes never saw EOF, idle PIDs climbed to 30002, and the next burst died at `free_pids/2` = 511; the loop now passes `ControlMaster=no`/`ControlPath=none`. Evidence: the ladder re-runs clean and within noise of the 2026-12-02 table (1000/1000 at N=1000, 2.765 s connect, 149 MB), one further run reached N=5000 clean (5000/5000, 5123 threads, 557 MB), and `star_sweep` against a live fleet reports 45 passed, 0 failed, 1 skipped. N=10000 has no clean row: after the harness fixes what remains is the control node's one thread per connection (~10000 threads), an input to the transport decision rather than a harness gap.

- **Suite:** 639 passed, 85% branch coverage, `mypy --strict`, ruff, and the full pre-commit suite clean.

Highlights: [RELEASE_NOTES.md → 2.2.1](RELEASE_NOTES.md#horseradssh-221)

## [2.2.0] - 2026-12-04

The settings-file round: a curses editor with a scripted mode over every value in force, shell aliases opt-in instead of sourcing themselves at startup, CI gating changed lines rather than only the total, and `make offline` for air-gapped installs.

- **`python -m radssh.setup` edits the settings file:** a curses editor over every setting—your override, the system file's value, or the built-in default, each marked with its source—where fixed-choice settings (`on`/`off`, `loglevel`, `output_mode`, `shell.console`) open a picker listing their valid values (the 256-color console formatters among them) instead of a blank prompt, with validation on every free-text edit, `r` to drop an override back to its default, and a scripted mode (`--list`/`--get`/`--set`/`--unset`/`--check`/`--dump`) for pipes and CI. Every save copies the previous file to `<file>.bak`, writes only the overrides (unset keys keep their defaults, so a saved file diffs cleanly against a future release's), and sets the file to `0600`. The schema driving it (`config.settings_schema` + `validate_setting`) is pinned to the embedded defaults and the config reference by test, so a new setting can't skip the editor. `python -m radssh.config` still prints the annotated template unchanged.
- **Local shell aliases are no longer imported by default:** the alias plugin sourced your shell rc file in an interactive subprocess at every startup, then rewrote the first word of typed commands through alias substitution—a shell spawned behind the operator's back, and a surprising mutation of what gets sent to the fleet. Loading is now opt-in via `plugin.alias.source=on`; `*alias` names the setting when nothing is loaded. History expansion (`!!`, `!n`, `!nnn`) is unaffected.

- **CI gates changed lines, not only the total:** a `diff-coverage` job runs `diff-cover` against the merge base (the PR's base, or the previous push head) and fails unless 100% of the changed `radssh/` lines are covered; `make diffcov` runs the same check locally against `DIFF_BASE` (default `origin/main`). The 80% total floor stops the number drifting down; this stops new code landing uncovered under old strength, without touching legacy lines or file layout. `diff-cover` joins the dev group.
- **`make offline` builds an air-gapped install bundle:** `dist/horseradssh-offline-<version>-<platform>.tar.gz` holds every runtime wheel pinned by `uv.lock` (published wheels downloaded, anything without one built from its sdist where a compiler exists), the horseradssh wheel, a pip wheel for bootstrapping, and an `INSTALL.txt` with the `pip install --no-index --find-links wheels horseradssh` steps for a target machine with no network, including the run-pip-from-the-wheel fallback for hosts where Debian split out `ensurepip`. `PYVER=` (default CPython 3.14, the project floor) and `PLAT=` (default: this machine) set the bundle's target; a foreign platform tag is necessarily download-only, since pip can't compile for a platform it isn't running on. Verified by installing the bundle `--no-index` into a fresh 3.14 venv both with pip and from the bundled wheel under `--without-pip`, and by an aarch64 cross build.

- **Suite:** 636 passed (+116 since 2.1.3), 85% branch coverage, `mypy --strict`, ruff, and the full pre-commit suite clean. mutmut: 10,037 mutants run, 6,154 killed, 3,135 surviving, 56 timed out (`vcr` playback dominates the survivors; a human reads `mutmut results` before release). `star_sweep` against a live podman fleet: 45 passed, 0 failed, 1 skipped, 3 warnings.

Highlights: [RELEASE_NOTES.md → 2.2.0](RELEASE_NOTES.md#horseradssh-220).

## [2.1.3] - 2026-12-04

Cut the day after 2.1.2: a hardening pass over the assumptions that round didn't reach. Numeric settings and `LogLevel` names parse defensively instead of raising mid-session, `known_hosts` writes are atomic against a concurrent reader, a zero-match `*match` warns instead of disabling the fleet, `*auth` stops leaking a manager per call, the `pkcs` CLI keeps decrypted secrets out of scrollback, and `Cluster` closes on context-manager exit. Each item is pinned by a regression test.

- **Numeric config values can no longer crash the session:** `quota.time`, `max_threads`, `keepalive`, `connect.retries`, and `connect.retry_delay` were coerced with bare `int()`/`float()`, so one bad line—`quota.time=0.9`, or any non-numeric value—raised inside `Cluster` construction before the first connection was attempted. All numeric settings now parse through `config.parse_int`/`parse_float`, which warn, name the offending key, and fall back to the default. `quota.time` accepts fractional seconds, matching what `*quota` has always set at runtime, and the time-limit message formats accordingly.
- **`loglevel=INFO` means INFO on the transport log again:** the RadSSH-native loglevel shared the `LogLevel` table `ssh_config` uses, where `INFO` maps to Python `WARNING` (faithful to sshd's chatty INFO, wrong for the Python-level name), so anyone debugging with `loglevel=INFO` found paramiko silent. The native value now resolves to its Python level where `get_ssh_config` injects it; ssh_config-origin names keep their OpenSSH mapping; `QUIET` sits above `CRITICAL` instead of mapping to `NOTSET`, which meant "inherit," not "silence."
- **A zero-match `*match` warns instead of silently disabling the fleet:** `*match` with no hits built an empty enable list, and `enable([])` disables every host—the only feedback was "0 hosts currently enabled." It now prints "No hosts matched. No change to *enable was made," the contract `*err` already had, and `Cluster.enable()` warns when a non-empty pattern list matches nothing (the API path). `*nomatch` keeps its complement semantics: no hosts left in the complement means every host matched, and it enables none.
- **known_hosts saves are atomic:** `save()` truncated and rewrote in place, so a concurrent reader—a parallel `ssh`, `ssh-keyscan`, or second radssh—could observe an empty or partial file, and with `StrictHostKeyChecking=yes` a truncated file makes legitimate hosts look unknown. The rewrite goes to a 0600 temp file beside the target and renames over it; symlinks still resolve to their target (the link itself survives), `UserKnownHostsFile /dev/null` still records nothing, and the ownership check still runs before anything is replaced. The directory, not only the file, must now be writable.
- **`reauth()` no longer leaks a replacement AuthManager:** each call built a fresh manager—possibly opening its own ssh-agent connection—that nothing ever closed; repeated `*auth` calls accumulated one abandoned manager each. Replacements are tracked and closed by `close_connections()`; the cluster's own manager is deliberately left in place, since later `*retry` rounds authenticate with its credentials.
- **`Cluster` works as a context manager:** `with Cluster(...) as cluster:` closes on the way out. The API how-to now also states the consequence of skipping `close_connections()`: daemon output threads writing to stdout during interpreter finalization can crash Python at exit.
- **`pkcs` decrypt output is masked by default:** the diagnostic CLI printed every stored password in plaintext—into scrollback, shell logs, and captured terminals. It now prints the value's length unless `--show` is passed.
- **Paramiko private-attribute usage is pinned by a test:** a rename of `_channels`, `_preferred_*`, `_send_user_message`, `completion_event`, or `Channel.status_event` in a Paramiko upgrade now fails a test that names the attribute, instead of surfacing as an AttributeError mid-connection.

- **Suite:** 520 passed, `mypy --strict`, ruff, and the full pre-commit suite clean: 15 new tests this round, one per fixed defect wherever a test could pin it.

Highlights: [RELEASE_NOTES.md → 2.1.3](RELEASE_NOTES.md#horseradssh-213).

## [2.1.2] - 2026-12-03

Cut the same day as 2.1.1: the full-repo code review round plus the work queued behind it. Host keys are the theme (match before conflict, `accept-new` refuses a pinned host's new key type, auth files read as UTF-8, RSA entries that negotiate again), the session survives bad commands and broken configs, and `close_connections` can no longer hang on one stuck worker. The host-key docs describe the code again. Each item is pinned by a regression test.

- **Known-host keys match before they conflict:** verification judged known_hosts lines in file order and raised `conflicting entry` on the first same-type mismatch, so a key rotation (or an `ssh-keyscan` append) that leaves the old and new line for one host refused the current key whenever the stale line came first. Every same-type entry is now read before a conflict is declared, matching OpenSSH: an offered key verifies if any recorded line matches it, whatever the order, and `conflicting entry` means no line matched at all.
- **Auth files load as UTF-8, or not at all:** `read_auth_file` read through the process locale codec and caught only `OSError`, so one non-UTF-8 byte anywhere in the file raised `UnicodeDecodeError` past the loader—on a C-locale host that ended shell startup. The file is read as bytes and decoded before the first line parses: invalid content skips the whole file with a warning, never a prefix of its credentials, and never depends on the locale. Every other text-mode read and write in the package (settings files, `ssh_config`, `known_hosts`, VCR tapes, the session command log) is pinned to UTF-8 for the same reason.
- **A malformed `ssh_config` no longer kills the session:** `Cluster.__init__` caught only `OSError` around `SSHConfig.parse`, but paramiko raises `ConfigParseError` (an `SSHException`) on any unparsable line—one stray line in `~/.ssh/config` or `/etc/ssh/ssh_config` escaped as a raw traceback before a single host was contacted. Both `parse()` calls now catch `(OSError, SSHException)`, log the offending file and line, and degrade to a partial or empty config instead of ending the session.
- **`accept-new` refuses a new key type for a pinned host:** `check_record` compared only same-type entries, so a host pinned under one key type that offered another fell through to "no record of this key type"—and `accept-new` recorded and trusted the fresh key with no prompt, the algorithm-confusion shape of a MITM. OpenSSH adds under `accept-new` only for hosts with **no** entry and refuses changed keys; `no`/`off` still let changed keys proceed, and a brand-new host still records without prompting. A mode-by-scenario contract test pins every mode's behavior (new host, pinned host + new type, same-type conflict, exact match), and the host-key docs (`host-key-verification.md`, `troubleshoot.md`) now describe the real table instead of the pre-2.1.1 prompt behavior.
- **known_hosts RSA entries connect again:** `connection_worker` advertised exactly the key types found in known_hosts; an `ssh-rsa` line narrowed the host-key list to SHA-1-only `ssh-rsa`, which OpenSSH 8.8+ servers and Paramiko's own defaults no longer offer—negotiation died before verification ran. RSA entries now widen to `rsa-sha2-512`/`rsa-sha2-256` (same key blob) with `ssh-rsa` last as the pre-7.2 fallback.
- **The interactive shell survives a bad command:** an unexpected exception in the REPL loop ended the whole session and skipped `close_connections()`, leaving transports to linger until interpreter shutdown. The loop now logs the traceback to radssh.log, reports the failure, and continues; `sys.exit()` mid-command still ends the session but leaves through the closing tail. Playback stays fail-fast: a diverging tape surfaces its error instead of skipping ahead.
- **Dispatcher error reporting can't kill workers:** both failure handlers referenced `job_id` before it was bound when the exception came from unpacking a malformed queue item, raising `UnboundLocalError` inside the handler and silently shrinking the pool. `job_id` is now bound up front and the no-job case is logged instead of reported.
- **Space-separated command-line settings apply instead of dialing home:** `--loglevel DEBUG` used to drop the setting with a warning and leave `DEBUG` in the connect list. A bare `--keyword value` is now accepted for keywords that name real settings (with a hint toward the `=` form); an unknown bare flag still warns and never swallows its neighbor.
- **API reference documents Cluster concurrency:** one execution call at a time; `Dispatcher.submit`, `AuthManager`, `known_hosts.load`, and the console queue are the thread-safe surfaces.
- **Tunnels and jump routes honor `host:port`:** `direct-tcpip` targets were hardcoded to port 22 in both `Cluster.tunnel_connections` and the `jump:` plugin, so a `web1:2200` destination silently connected elsewhere. Targets split through `split_host_port` (bare IPv6 literals keep the default port; bracketed form unsupported); the jump-host how-to documents the form.
- **The console outlives a dead stdout:** a formatter or stream failure in the console thread could take the reporter down with it, and every later `q.join()` (`quiet()`, `join()`, the shell's per-command drain) then hung forever. The reporter falls back to `os.write(2, ...)`, and `BaseException` from a formatter is contained—console threads never receive signals, so nothing swallows a Ctrl-C.
- **jumpbox reauth releases the transport it abandons:** the failed attempt is closed _before_ redialing, and a raising redial leaves no stale entry for the finally block to store.
- **Worker-thread auth messages interleave safely:** passphrase notices and "Password incorrect" print under `console_mutex`, the same lock that serializes concurrent secret prompts.
- **A garbage `NumberOfPasswordPrompts` falls back to 3** instead of raising `ValueError` out of `authenticate()` as an opaque connect failure.
- **`!0` (and negative indexes) stay literal in history expansion:** `!0` used to select `hist[-1]`—the _most recent_ entry—instead of being the usage error bash treats it as. One-based indexing is unchanged.
- **Tagged logs strip cursor and title escapes, not only colors:** `filter_tty_attrs` now covers CSI (cursor moves, erasure) and OSC (window titles, BEL- or ST-terminated) sequences from force_tty sessions.
- **KeepAlive warns when `completion_event` is already claimed** by a rekey, a wait=True global request, or a concurrent command—two waiters on the slot consume each other's wake-ups.
- **`HostResult.from_job` tolerates odd result shapes:** `.status`/`.return_code`/`.command` read through `getattr`, matching the bytes normalization `_as_bytes` already promised for the same plugin-parked payloads.
- **LocalCommand's pre-auth timing is documented** in `run_local_command` and the config reference: HorseradSSH runs it right after the socket opens; OpenSSH runs it after the session is established.

- **A plugin lookup that matches nothing no longer drops the host:** plugin `lookup()` functions return generators, and a generator is always truthy: `if cluster:` counted a comment-only hosts file as a hit, broke out of the plugin loop, and skipped the literal-dial fallback. The host vanished from the connect list (`Connecting to 0 hosts`) with no explanation. Results are materialized before the truthiness test; a claim that yields nothing logs `matched no hosts`, and the name is then dialed as typed.

- **The identity-file placeholder can't clobber a loaded key:** the deferred-key placeholder was a check-then-set (`if k not in ... : [k] = None`), so a thread preempted between the test and the write could overwrite a key another thread had already imported. `setdefault()` inserts atomically and never overwrites. The import path itself was already double-checked under `import_lock` and needed no change.

- **Shutdown can't be held open by a stuck close:** `close_connections` waited on the unbounded input queue, so one dispatch job parked on an interactive password prompt or a timeout-less socket (API callers who never set `socket.setdefaulttimeout`) blocked teardown indefinitely. The drain is bounded at 30 seconds; stragglers are abandoned with a warning naming the count, then the pool is shut down.

- **`StreamBuffer.close()` can't stall on a full console queue:** `push()` handles backpressure with `put_nowait` and a discard count, but the final flush in `close()` used a bare blocking `put`. A full queue while the console thread waits on `console_mutex` (held during a write to a full stdout pipe) stalled the worker mid-close. The tail now takes the same path as every other chunk: counted as a discard when dropped, and the line still counts toward `quota.lines` because the remote produced it.

- **One ssh-agent connection per AuthManager, none without an agent:** the agent branch tested the connection property for truthiness (`bool(paramiko.Agent())` is `True` even with `SSH_AUTH_SOCK` unset, so the test always passed and always opened a socket), then constructed a _second_ `paramiko.Agent()` per host to read keys and close it: two sockets per host per connect cycle at `max_threads=120`, on machines with no agent included. The branch now gates on `agent_available`, reads keys from the shared cached connection under a lock (concurrent `get_keys()` on one socket would interleave request and reply), and `close()` takes the same lock.

- **`*sftp` Ctrl-C does what it says:** the handler printed `<Ctrl-C> SFTP Transfer ignored.` and looped back into the wait, so the transfer kept running and the message described the opposite of the behavior. It now mirrors `run_command`'s two-press abort: the first press lists the transfers still running and how to stop waiting, the second stops the wait, reports the count honestly (the transfers themselves finish in the background - `sftp_thread` has no abort point mid-put), and swaps in a fresh dispatcher so the abandoned jobs' late results can't surface in a later batch.

- **Host colors are stable across sessions:** `colorizer`, `ansi256`, and `ansi256_rj` picked colors with `hash(label)`, and `str.__hash__` is randomized per process (`PYTHONHASHSEED`), so the same host drew a new color every session and an operator's color-to-tier mapping died on restart. All three now hash with `zlib.crc32` (`ip_hash`, the digit-based palette for IP labels, is unchanged). Two subprocess runs under different seeds pin the contract.

- **`%var%` names agree between `*vars` and the expander:** `*vars` accepted any name starting and ending with `%`, but `prep_command` scanned only `%[a-zA-Z_]+%` - digits were never found, so a defined `%host1%` was sent to the remote host as a literal. One shared `USER_VAR_PATTERN` (letters, digits, underscore) now backs both: `*vars` accepts digit names and rejects names the expander could never substitute, with the message updated to say why.

- **A save-time parse failure can't take the connection down:** `_save_locked` re-parses its own appended lines when an external writer changed `known_hosts`, and `from_line` raises `UnreadableKey` on a line it can't parse. The lines are self-written so it shouldn't happen - but when it did, the exception escaped `save()` -> `add()` -> `verify_transport_key` and failed the connection with an unrelated-looking error. Same handling as `load()` now: log the reason, skip the index entry, still write the line.

- **The alias plugin keeps the shell startup file's stderr out of the session:** `subprocess.run` captured stdout only, so whatever `~/.bashrc` printed to stderr (a broken prompt, a missing command) landed unprefixed in the middle of the shell's output, unattributed to its source. Stderr goes to `DEVNULL`; the stdout alias pipeline is unchanged.

- **Suite:** 505 passed, `mypy --strict`, ruff, and the full pre-commit suite clean: 38 new tests this round, one per fixed defect wherever a test could pin it.

Highlights: [RELEASE_NOTES.md → 2.1.2](RELEASE_NOTES.md#horseradssh-212).

## [2.1.1] - 2026-12-03

Cut the same day as 2.1.0: hardening fixes across the shell, auth, `known_hosts`, and plugins, each pinned by a regression test.

- **`*get`/`*tar` payloads arrive byte-exact:** `StreamBuffer.close()` trimmed a trailing delimiter out of the raw buffer that `CommandResult.stdout` carries verbatim to disk—every fetched text file lost its final newline and any payload whose last byte happened to be `0x0a` (a gzip stream, a tar archive) arrived corrupted by one byte. The buffer stays raw; the final console queue chunk drops its delimiter instead, `log_result` adds a newline only when one is missing, and `*grep` iterates `splitlines()`.

- **Per-host log files can't escape the logdir:** `log_result` built `logdir/<label>.log` straight from `str(k)`: a refused-CIDR label (the shell's fallback for `10.0.0.0/8`) opened inside a nonexistent subdirectory and killed the session on the first logged command, and a traversal-shaped label wrote outside `logdir`. `safe_host_component()` (now in `results`, shared with `*get`/`*tar`) guards every per-host file.

- **`quota.lines` works in every output mode:** line counting only ran at the console queue's flush, and ordered/off modes pass no queue at all—the line quota never fired outside stream mode. Lines count on arrival now.

- **Aborts stop where they should:** the two-press Ctrl-C in chunk mode no longer sleeps `chunk_delay` and submits the next chunk's remote commands anyway (the hosts ran a command the operator had aborted). `exec_command`'s stderr output now stops the idle clock and drains at full speed—previously one 4096-byte chunk per pacing wait after stdout closed, with `quota.time` firing mid-transfer.

- **known_hosts decisions match the setting:** `StrictHostKeyChecking` `accept-new` and `off` no longer behave as `ask`; `CheckHostIP` ignores non-IP peers (`unknown`, DNS names) instead of demanding a known_hosts entry for the literal `unknown`; a line matching by name and wildcard yields once, not twice.

- **`*auth` retries keep their keys and skip tunneled labels:** the blank-prompt branch reuses the existing options, so `IdentityFile` stays—only a typed password takes the keyless path. Tunneled specs (`jump:`, `tunnel_connections`) skip the impossible direct redial with a message instead of dialing `bastion--target`.

- **Auth locking and prompts:** `import_lock` no longer wraps network I/O (one slow host stalled every other thread's key import), the `password` + `keyboard-interactive` pair prompts once instead of twice, the multi-stage password loop is capped, and the ssh-agent socket opens lazily and closes on cluster teardown.

- **Plugin robustness batch:** bare `*tar` prints its synopsis instead of broadcasting `tar -cv` with no path; `*tty` closes its session on interrupt, skips failed-connect entries cleanly, drains `rc_commands` output without blocking, and keeps `ISIG` on so Ctrl-C works during the skip prompt; `*pushkey` creates `~/.ssh` and matches options-prefixed entries; `*result` redirects can't crash on a second `>` or an empty target; `*chunk` validates before applying; `*propagate` checks its source transport; a dropped jumpbox redials; `ansi256_rj` takes `ipaddress` labels and console replay snapshots its history.

- **Shell and config:** comma-separated lists strip their entries (`"vi, reboot"` matches `reboot`), a listener returning `""` swallows the line, playback lines lose their trailing newline, duplicate labels connect once (first spec wins), an empty `socket.timeout` warns instead of stopping startup, alias sourcing has a timeout and reads `~/.zshrc` when zsh is present, the local/remote boundary of the `*sftp` completer matches its arguments, `PKCS#8` key headers load, `domains` is documented and defaulted, and the discards status gained its missing space and counts stderr drops.

- **Suite:** 438 passed / 1 skipped across the same 3.14/3.15 × Paramiko 4/5 matrix, `mypy --strict` and the full pre-commit suite clean—37 new tests since 2.1.0, one per fixed defect wherever a test could pin it.

Highlights: [RELEASE_NOTES.md → 2.1.1](RELEASE_NOTES.md#horseradssh-211).

## [2.1.0] - 2026-12-03

Second fork release, cut the same day as 2.0.0: thirteen fixes, each with a regression test behind it, plus three that missed the first cut. It also carries the removal of the long-deprecated `include_agent`/`include_userkeys` arguments—a breaking change in a minor release, decided by the maintainer.

- **Authfile dump keeps its promise:** `python -m radssh.authmgr --show-secrets` printed `<PlainText object at 0x…>` for the default-password slot instead of the secret it reveals everywhere else. The slot prints the value now.

- **Deprecated API removed:** `AuthManager()` no longer accepts `include_agent`/`include_userkeys`. Both had been ignored under a `FutureWarning`; `ssh_config` (`IdentitiesOnly`/`IdentityFile`) owns that policy, and no caller passed them. Callers still passing either now get a `TypeError`.

- **Shell `--help` that answers:** `-h`/`--help` prints command line help and exits before any config is read, `--version` prints the version, and a mistyped `--setting=value` warns with the closest real setting named instead of being read by nothing. Before this, `--help` fell through as an invalid option into the interactive host prompt and `-h` was dialed as a hostname.

- **`known_hosts` writes reconcile with disk:** `add()` persisted without refreshing the recorded file signature, so the next `load()` saw the session's own write as an external edit, forked a second cached copy, and the two instances truncated each other (reproduced: add/load/add/add left `host2` off disk). Every `save()` now records the post-write signature on the instance and the cache, rebuilds from disk when the file changed underneath—an external append survives our truncate, an externally removed line isn't resurrected—a deleted file stops vouching for anything, and `matching_keys()` builds its results under the lock.

- **Authfile filters survive hostname peers; indented comments stay comments:** `parse_address()` ran outside its `ValueError` guard, so a tunneled hostname target or a ProxyCommand socket reporting `"unknown"` aborted authentication outright whenever any host filter existed. Unparseable peers now fall through to `fnmatch` against the target name and peer string, with network filters failing closed. And `"  # note"` in an authfile loaded as the default password for every host; the comment test now runs on the stripped line before the split.

- **`exec_command` survives a dead stream:** streams reaching EOF before the exit status used to reset the idle clock on every pass—the loop spun at 100 Hz with keepalive and `quota.time` dead until Ctrl-C. The EOF path now blocks on `status_event` and credits the wait to the idle clock; channel setup sits inside the `try`, so a transport dying mid-setup returns a failed result instead of raising past the dispatcher; the `_channels` scan snapshots the dict the transport thread mutates; and a force_tty session reports return code 0 only for a completion inside `NORMAL_COMPLETIONS`—an aborted run reports `None`, so `*grep`/`*err` stop counting it as a success.

- **Multiplex sessions own their connections:** `Cluster(..., mux=)` keyed `pending` by the bare label while workers ran under `label:idx`, so every mux transport overwrote `connections[label]` (leaking the Transports already stored there) and `%mux%` expanded empty for the feature that defines it. Sessions key by `mux_label` throughout, with `host_specs` following so `*retry`/`*auth` can redial those sessions.

- **`*cd` stops sabotaging `sudo` and lying about directories:** the cd prefix left `args[0]` as `"cd"`, so `prepare_sudo` never ran—no `-S`, no password on stdin, sudo hung at a prompt with no tty. Detection now runs on the line as typed and the prepared tail splices back under the prefix. The prefix joins with `&&` instead of a bare semicolon, so a failed `cd` no longer runs the command in `$HOME` where its output looks plausible.

- **Output accounting:** StreamBuffer's `presplit=False` path counted every flush one line short—quota `lines` and the dropped-lines report both read that counter—and counted a dropped chunk of many lines as one; ordered-mode decoding takes `"replace"` so one host's non-UTF-8 bytes can no longer abandon the jobs queued behind it; `_tagged_lines` no longer writes a blank `[host]` line into `out.log` for empty output.

- **Session plumbing hardened:** `*fwd`'s relay is a daemon thread that `sendall`s and closes both ends on any exit (and closes the channel when the destination connect fails); `ansi256_rj` reads the terminal size through `shutil.get_terminal_size` instead of a 4-byte ioctl buffer that raised `SystemError`/`OSError` and killed the console thread; `*tty` refuses piped stdin instead of crashing in `tcgetattr`, reads raw bytes under `O_NONBLOCK`, and decodes past invalid input instead of stalling for the session; `*get`/`*tar` reduce host labels to one path component inside the destination and refuse nameless paths before the fan-out; `*push` cleanup quotes the remote `rm -f`.

- **Cluster bookkeeping and leaks:** `*add` carries `host_specs` through the merge so an added host keeps its `user@host:port` addressing; `*drop` clears `host_specs`, `connect_timings`, `reverse_port`, and `mux` alongside the connection; VCR tapes terminate every line and drain on save (a later recording no longer glues onto the previous tape's last line, and a repeat save can't duplicate entries); `tunnel_connections` refuses an empty cluster or a jumpbox holding a failed connect instead of raising; `sftp_thread` closes its client on a failed put; the jumpbox dial honors `~/.ssh/config`, closes the transports each retry replaces, and reports a target-less `jump:` route instead of raising `IndexError`.

- **Suite:** 395 passed / 1 skipped, `mypy --strict` and the full pre-commit suite clean, the plugin-install test pins `$HOME`, and a regression test now stands behind each defect above—the known_hosts lost-update, the EOF spin, the mux keying, the hostname-peer filter, the indented comment, and the `*cd`+`sudo` path.

Highlights: [RELEASE_NOTES.md → 2.1.0](RELEASE_NOTES.md#horseradssh-210).

## [2.0.0] - 2026-12-03

First fork release, built on the 1.3.0 baseline and tagged `v2.0.0`. Distribution is artifacts and the GitHub Release only: nothing has been published to PyPI, which stays an open decision. The Windows drop, the ProxyJump refusal, and the API removals in this section are the breaking changes behind the major bump.

- **Security and trust:** the deprecated `radssh.hostkey` module removed; `known_hosts` reads ed25519, all ecdsa curves, and OpenSSH certificate lines under test; `*sh` runs without a shell; `KnownHosts.save()` writes 0600; group/world-reachable auth files refused; VCR variable files parsed with `ast.literal_eval`; ANSI only where a terminal renders it.
- **Security fixes (PoC-verified):** `@revoked` keys were **accepted** and are now refused under any `StrictHostKeyChecking`; `@cert-authority` refuses outright (paramiko can't validate CAs); `*push`/`*run` can no longer execute unverified bytes at a predictable path—random destination suffix, failed puts never execute. Follow-ups: descriptor-based `save()` (symlinks still followed, pinned by test), 0700/0600 session artifacts, `ssh-rsa` dropped from the host-key fallback, trust-boundary language in the docs, fleet script labeled test-only.
- **No controlling terminal:** `*pushkey`'s comment tag and `LocalCommand`'s `%u` used `os.getlogin()`, which raises `ENOTTY` on CI runners, cron, and containers—it failed all four CI matrix legs. Both use `getpass.getuser()` now, pinned by a regression test.
- **Connect retry:** bounded, jittered retries for transient connect failures (`connect.retries`, `connect.retry_delay`); host-key and credential failures are never retried, only named. New `*retry` reconnects hosts dropped mid-session; `Cluster.failure_reasons()` backs a `Reasons:` line in the connect summary.
- **Reliability fixes:** failed jobs no longer take down their readers; plugin leaks, alias deadlocks, and console/dispatcher nits fixed. Also closed: a re-authentication loop, a raw-terminal leak on Ctrl-C in `*tty`, an index race in `known_hosts`, an infinite poll loop, `%mux%` skipping every mux host, half-applied `*quota`, and a CIDR expansion footgun; sixteen drifted documentation claims were corrected; the suite was reorganized by module and `test_config.py` grown to pin the settings contract.
- **Quoting, filters, and session-state fixes:** `*get`/`*tar` quote their arguments at composition, authfile filters match the tunneled target through the shared `peer_address()`, the sudo safeguard moves past options, tab completers stop raising into readline, `*get`/`*tar`/`*record` refuse without a logdir, known_hosts lookups memoize (720 ms to 0.25 ms measured), the keepalive slot is restored, a BaseException job no longer retires a dispatcher thread, accept-all-keys resets per session, plugin install targets `~/.radssh/plugins`, and VCR tapes redact secret-looking variables; the sweep ran 43 commands green on a live fleet.
- **Safeguards, connections, and the Windows drop:** sftp results typed as bytes behind a `CommandResult` contract test, safeguard checks ahead of the command listeners, `auth_none` honoring the `User` entry from `ssh_config`, ProxyJump refused with its translation, tunneled transports reporting their target instead of the jump host, headless host-key prompts that name the non-interactive fix, plus session-exit/umask/diagnostic/plugin-guard fixes, the 27-keyword `ssh_config` table, refreshed doc numbers, and the Windows drop.
- **New behavior:** `Cluster.settings()` context managers restore temporary overrides; `run_command(..., initial_input=)` feeds command stdin, which makes `sudo` work without a remote tty.
- **Result model and `*push`:** frozen per-host `HostResult` plus `Cluster.results()`; `*push` (alias `*run`) hardened on the sftp plugin with per-host reporting, sha256 header, session logging, and cleanup by default.
- **Fleet-scale testing (podman, 10/100/1000 hosts):** three defects found and fixed—`KnownHosts.save()` fchmod'd a `/dev/null` known_hosts and killed every connection; the harness declared readiness before sshd could handshake, making a cold 1000-host run look like 915 dropped products; the fixed-size console queue silently discarded 76% of output at 1000 hosts (now 4 items per host, with a dropped-lines notice). Post-fix: 100% connect at all three scales, 100,000/100,000 lines delivered.
- **All 43 star commands proven:** 23 gained unit tests; `make sweep` drives the suite over real SSH with per-command effect assertions—**43 PASS / 0 FAIL / 1 SKIP / 3 WARN** at 10 and 50 hosts, `*tty` included under a real pty. The sweep found three defects: `*propagate` split `user@host:port:/path` on the wrong colon, `*banner` read the auth banner OpenSSH never sends (starving `*grep`/`*match` of content), and `*push`/`*run` wrapped scripts in `bash -c` on bash-less hosts (now `sh -c`). The `*sftp` false-failures are a shared-filesystem test-topology race, not a product bug—control experiments in the record.
- **Windows dropped:** the Windows claim didn't survive `import readline` at shell startup, so README, FAQ, the PyPI classifier, the colorama dependency, and the Windows-only code paths now agree: Linux and macOS only (run it in WSL from Windows).
- **Tooling and CI:** `pyproject.toml` + `uv` + lockfile; pytest at **296 passed / 1 skipped** across a Python 3.14/3.15 × Paramiko 4/5 matrix; blocking mypy; the full pre-commit suite **plus actionlint and Vale** (the Microsoft Writing Style Guide over every Markdown file—error-level alerts gate, warnings and suggestions advisory, domain vocabulary committed); `make coverage` (branch-aware, at 66%—a map of gaps, deliberately ungated); a packaging job that asserts the plugin tree, install-smoke-tests the wheel, and uploads dists as artifacts; `v*` tag builds guarded to the built version (both paths exercised with throwaway tags); action majors bumped to current (Node 24 era).
- **Documentation:** the full Diátaxis set under `docs/` and one combined FAQ. The surviving writing style is in `docs/README.md` → Ground rules.
- **Execution, credentials, and tooling fixes:** the force_tty pager check's guaranteed `TypeError`; the 0.1 s-per-iteration stderr tax (~160 KB/s stdout cap per host); `AuthManager()`'s `KeyError: 'USER'` (one shared `config.default_username()` now, with a `getpass` fallback); `*push` argument quoting, proven through a real `sh`; force_tty's lying return code 0 in the shell summary, `*lines`/`*words`, and `*tar` (marker policy centralized in `results.normal_completion()`); PKCS-OAEP authfile passwords that silently never authenticated under Python 3 (`__str__` returned bytes) plus the new `PKCSOAEP256` SHA-256 type with `PKCSOAEP` kept decode-only; per-cluster Ctrl-C abort events; `close_connections()` stopping its dispatcher threads; `paramiko>=4,<6`; a five-module `disallow_untyped_defs` mypy ratchet (which surfaced a latent `inQ.size()` crash in dynamic dispatch); the sweep owning its fleet lifecycle with a manual CI job; and the duplicate Dependabot pip config removed.

Highlights: [RELEASE_NOTES.md → 2.0.0](RELEASE_NOTES.md#horseradssh-2000).

## [1.3.0] - never released

Never tagged (git tags stop at `v1.1.2`) and never published to PyPI, so no release date exists—the heading says so instead of inventing one. Dropped Python 2 upstream, added ed25519 user authentication, single-host `auto_tty`, `ordered_placeholder`, the `ssh_config` setting, `*drop` with no arguments, URI-style `*add`, and `*result` redirection.

Highlights: [RELEASE_NOTES.md → 1.3.0](RELEASE_NOTES.md#130-never-released) and [Migration and roadmap](docs/explanation/migration-and-roadmap.md).

## [1.1.2] - 2018-05-24

The last releases of upstream RadSSH on PyPI—this heading names the final one (uploaded 2018-05-24); earlier ones share the state. Unmaintained, and the floor for Python 2 users (1.1.2 works on Python 3.3+; treat anything from this era as unmaintained).

Detail: [Migration and roadmap](docs/explanation/migration-and-roadmap.md).
