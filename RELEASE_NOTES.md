# Release notes

Highlights of each release: the breaking changes, security fixes, and major
features—the skim layer. The itemized work done between releases lives in
[CHANGELOG.md](CHANGELOG.md); finer-grained detail stays in git history.

## HorseradSSH 2.3.0

Released 2026-12-07. The optional Mitogen transport back end round:
exec + streaming past the measured command crossover behind one
persistent python3 per target, with paramiko staying the default and
the floor (834 passing, 92% combined coverage, `mypy --strict` and the
full pre-commit suite clean).

- **The optional Mitogen back end (`transport_backend=mitogen`):** one
  persistent python3 interpreter per target, reached through one ssh
  client per target, so commands skip the SSH handshake at fleet
  scale. Opt in per session with `transport_backend=mitogen` (needs
  `pip install 'horseradssh[mitogen]'` and a python3 on each target);
  authentication is keys and ssh-agent only - there is no password
  path - host keys are verified by ssh against known_hosts, and
  initial input goes to the command's stdin (no interactive stdin).
  File transfer (`*sftp`, `*push`, `*propagate`) dials paramiko per
  host, and `*tty` shells stay paramiko's. Whatever ends the process
  stops the broker (normal exit, exception, Ctrl-C, SIGTERM, SIGHUP),
  so its ssh children die through Mitogen's reaper instead of
  lingering on the targets.
- **Transport calls route through a back end seam:** connect, exec,
  the force_tty step, close, and shutdown dispatch through one
  `TransportBackend` protocol - the default paramiko path is
  unchanged, and a second transport now plugs in at one place.
- **Releases ship only what Verify proved green:** the CI matrix
  (Verify) runs on pushes and pull requests; the tag-only Release
  workflow builds the wheel, sdist, SBOM, and standalone binaries and
  refuses to ship a commit Verify has not green-lit. A release no
  longer runs the same matrix twice.
- **Review-round fixes:** no more false "completion_event already in
  use" warning on every command, `*add` shares the session's transport
  back end instead of starting a second one, `*add` merges a host
  whose connect was abandoned instead of dying on a KeyError, and the
  pre-release smoke gate refuses a stale artifact in `dist/` instead of
  testing it in place of the freshly built one.

## HorseradSSH 2.2.2

Released 2026-12-07. The bug-fix round from a line-by-line code
review of 2.2.1 (684 passing, 86% combined coverage, `mypy --strict`
and the full pre-commit suite clean; `star_sweep` against a live
podman fleet: 45 passed, 0 failed, 1 skipped).

- **The output quotas count both streams:** `quota.bytes` and
  `quota.lines` counted stdout alone while the config reference
  promises both stdout and stderr, so a command writing only to
  stderr grew session memory without bound - the runaway the byte
  cap exists to prevent. Both caps now count both streams.
- **Host keys compare as keys, not digests:** accept and `@revoked`
  decisions matched on paramiko's MD5 fingerprint instead of the key
  material; both sites now compare key type and blob. Refusal
  messages print 1-based known_hosts line numbers (they printed the
  0-based index), the accept prompt shows a SHA256 fingerprint beside
  the legacy MD5, a non-UTF-8 byte in a comment no longer crashes
  verification, and a known_hosts file that exists but cannot load
  logs at error instead of quietly degrading the fleet to
  trust-on-first-use.
- **Connection lifecycle leaks closed:** an exception during
  authentication leaked its socket and transport thread,
  `ConnectTimeout 0` failed every connect instead of meaning "no
  timeout" as OpenSSH reads it, a cluster built from transports
  handed to it closed the giver's live sessions on exit, and the
  playback fail-fast paths skipped `close_connections`.
- **Star commands and prompt hygiene:** `*tty` relays stdin with
  `sendall` so a paste cannot truncate, `*lines` and `*words` drop
  the phantom empty final row, `*get` suffixes colliding file names
  instead of overwriting them, `*pushkey` quotes its comment for the
  remote shell, and every interactive prompt holds the console mutex
  so a prompt cannot interleave with console output.

## HorseradSSH 2.2.1

Released 2026-12-06. The distribution round, cut partly to exercise
the new release pipeline for the first time (639 passing, 85% branch
coverage, `mypy --strict` and the full pre-commit suite clean).

- **Standalone binaries with every release:** each `v*` tag attaches
  `horseradssh-<version>-linux-x86_64` and `-macos-arm64` to the
  GitHub Release - PyInstaller bundles carrying CPython 3.14,
  paramiko and cryptography, so a machine with no Python (or an
  unsupported one) downloads one file and runs it. The Linux build
  keeps glibc 2.35 compatibility; `make binary` builds one locally.
- **A CycloneDX SBOM with every release:**
  `horseradssh-<version>-sbom.cdx.json` inventories the locked
  runtime tree plus the CPython runtime, generated from the exact
  versions the binaries embed and folded into `SHA256SUMS` beside
  the wheels.
- **Every CLI module runs as a `horseradssh <tool>` word:** `horseradssh
setup`, `horseradssh config`, `horseradssh shell` (and `pkcs`,
  `authmgr`, `plugins`, `info`) behave exactly like `python -m
radssh.<module>` in the console script and in the frozen binary,
  guards and exit codes included. A host whose name equals a tool word
  can't come first on the command line.
- **The per-host output quota defaults to 4 MiB:** `quota.bytes` was
  `0` (unlimited), so N chatty hosts was N times their output held
  in memory; a host over the cap now ends with a byte-limit marker
  while the rest of the session completes. `*get` and the tar family
  suspend the cap around their transfers.

## HorseradSSH 2.2.0

Released 2026-12-04. The settings-file round (636 passing, +116
since 2.1.3, 85% branch coverage, `mypy --strict` and the full
pre-commit suite clean; star_sweep against a live podman fleet: 45
passed, 0 failed).

- **A settings editor instead of a text file:** `python -m
radssh.setup` opens a curses editor over every setting—your
  value, the system file's, or the built-in default, each marked
  with its source—with a picker for fixed choices, validation for
  free text, and a scripted mode (`--list`/`--get`/`--set`/
  `--unset`/`--check`/`--dump`) for pipes and CI. Every save backs
  up the previous file, writes only overrides, and sets 0600; the
  settings schema is pinned by test.
- **Shell aliases are opt-in:** the alias plugin no longer sources
  your shell rc file in a subprocess at every startup or rewrites
  the first word of typed commands, unless `plugin.alias.source=on`
  enables it. History expansion is unaffected.
- **Air-gapped installs:** `make offline` bundles every runtime
  wheel pinned by `uv.lock`, the horseradssh wheel, and a pip
  bootstrap wheel alongside INSTALL.txt, so
  `pip install --no-index --find-links wheels horseradssh` works
  with no network at all. `PYVER=`/`PLAT=` retarget the bundle.
- **CI gates changed lines:** a diff-cover job fails any change
  with an uncovered new or changed `radssh/` line; `make diffcov`
  runs the same check locally.

## HorseradSSH 2.1.3

Released 2026-12-04. A hardening pass: malformed input and concurrent
readers can no longer end a session or catch a half-written file, and
secrets stay out of scrollback (520 passing, `mypy --strict` and the
full pre-commit suite clean).

- **Bad input degrades instead of crashing:** every numeric setting
  (`quota.time`, `max_threads`, `keepalive`, `connect.retries`,
  `connect.retry_delay`) parses through helpers that warn, name the
  offending key, and fall back to the default, and an unknown
  `LogLevel` does the same instead of leaving the transport silent.
- **`known_hosts` saves are atomic:** a temp file beside the target
  plus a rename means a concurrent reader sees the old file or the new
  one, never a truncated one that makes trusted hosts look unknown.
- **Filters, leaks, and secrets:** a zero-match `*match` leaves
  `*enable` alone instead of disabling the fleet, `reauth()` closes the
  AuthManagers it supersedes, `pkcs` masks decrypted values unless
  `--show` is passed, and `Cluster` closes on context-manager exit.

## HorseradSSH 2.1.2

Released 2026-12-03. The code-review round: host-key verification,
session survival, and concurrency fixes, each with a regression test
behind it (505 passing, `mypy --strict` and the full pre-commit suite
clean).

- **Host keys verify the way the setting says:** `accept-new` refuses a
  new key type for an already-pinned host (the algorithm-confusion
  case), known-host keys are matched before they are declared in
  conflict (rotations survive), authfiles read as UTF-8 or not at all,
  and RSA `known_hosts` entries widen to SHA-2 algorithms so
  negotiation happens at all.
- **A broken config or command can't end the session:** a malformed
  `~/.ssh/config` line degrades to no config instead of a raw
  traceback, the interactive shell survives a bad command, the console
  thread survives a formatter failure, and `close_connections` bounds
  its drain so one stuck worker can't hold shutdown open.
- **One ssh-agent connection per AuthManager**, gated on
  `SSH_AUTH_SOCK`: the old path opened two sockets per host at
  `max_threads` and a pointless pair on machines with no agent.
- **An empty plugin lookup dials the name literally** (a comment-only
  hosts file used to drop the host silently, with `Connecting to 0
hosts` and no explanation) and says so on the log.
- **`*sftp` Ctrl-C reports first, then stops waiting** on the second
  press, matching `run_command`'s two-press abort, instead of printing
  "Transfer ignored" while the transfer ran on.
- **Small correctness batch:** host colors are stable across sessions
  (`crc32`, not randomized `hash()`), `%var%` names agree between
  `*vars` and the expander, tunnels and jump routes honor `host:port`,
  `StreamBuffer.close()` never blocks on a full console queue, and the
  host-key documentation tables describe the code.

## HorseradSSH 2.1.1

Released 2026-12-03. A hardening release: every bullet is a defect fix with a
regression test behind it, verified across Python 3.14/3.15 × Paramiko 4/5.

- **`*get`/`*tar` payloads arrive byte-exact:** the raw buffer keeps its
  trailing newline (a payload ending in `0x0a`—gzip, tar—lost a byte on
  disk), and the console presentation is unchanged.
- **`quota.lines` works in every output mode:** lines count on arrival, not
  at a console-queue flush that ordered/off modes never reach.
- **Aborts stop where they should:** the two-press Ctrl-C no longer sleeps
  `chunk_delay` and submits the next chunk's commands, and stderr output
  stops the idle clock and drains at full speed instead of one chunk per
  pacing wait.
- **`known_hosts` decisions match the setting:** `StrictHostKeyChecking`
  `accept-new` and `off` behave as documented (conflicts still refused),
  `CheckHostIP` ignores non-IP peers, and a line matching by name and
  wildcard yields once.
- **`*auth` retries keep their keys** (`IdentityFile` survives a blank-prompt
  reauth; only a typed password takes the keyless path) and skip tunneled
  labels with a message instead of dialing a hostname derived from the label.
- **Auth concurrency:** the key-import lock no longer wraps network I/O (one
  slow host stalled every other thread), the password +
  keyboard-interactive pair prompts once for a secret, the multi-stage
  password loop is bounded, and the ssh-agent socket opens lazily and closes
  on teardown.
- **Plugin and shell robustness batch:** bare `*tar` prints its synopsis
  instead of broadcasting a pathless command; `*tty` closes on interrupt and
  keeps `ISIG` on; `*pushkey` creates `~/.ssh` and matches options-prefixed
  entries; `*result` redirects cannot crash; `*chunk` validates before
  applying; `*propagate` checks its source; a dropped jumpbox redials;
  comma-separated safeguard lists strip their entries; a listener returning
  `""` swallows the line; alias sourcing is timeout-bounded and reads
  `~/.zshrc` when zsh is present; PKCS#8 key headers load.

## HorseradSSH 2.1.0

Released 2026-12-03. The second fork release, carrying a breaking API removal
in a minor version—decided by the maintainer.

- **Breaking: `AuthManager()` no longer accepts `include_agent` or
  `include_userkeys`** (a `TypeError` now). Both had been ignored under a
  `FutureWarning`; `ssh_config` (`IdentitiesOnly`, `IdentityFile`) owns that
  policy.
- **`--help` and `--version` answer before any config is read**, and a
  mistyped `--setting=value` warns with the closest real setting named —
  previously `--help` fell through into the interactive host prompt and `-h`
  was dialed as a hostname.
- **`known_hosts` writes reconcile with disk:** every `save()` records the
  post-write signature and rebuilds when another tool changed the file, so
  external appends survive our truncate and the cache never forks into two
  instances that erase each other's keys.
- **`exec_command` survives a dead stream:** streams reaching EOF before the
  exit status no longer spin the loop with keepalive and `quota.time` dead,
  channel setup failures come back as failed results instead of escaping the
  dispatcher, and a `force_tty` session reports return code 0 only for a
  normal completion.
- **Multiplex sessions own their connections:** mux transports key by their
  `label:idx` throughout, so `%mux%` expands and no transports leak.
- **`*cd` stops sabotaging `sudo`:** sudo detection runs on the line as typed
  (the `cd` prefix no longer hides it), and the prefix joins with `&&` so a
  failed `cd` cannot run the command from `$HOME` where its output looks
  plausible.
- **Output accounting:** the presplit-off line counter counts every
  terminated line (it was one short per flush) and counts dropped lines, not
  dropped chunks; ordered-mode decoding uses `"replace"` so one host's
  non-UTF-8 bytes cannot abandon the hosts queued behind it.
- **Session plumbing and bookkeeping:** the `*fwd` relay sends fully and
  closes both ends on any exit; terminal size comes from
  `shutil.get_terminal_size` (the raw ioctl killed the console thread);
  `*tty` refuses piped stdin and decodes past invalid input; `*add` carries
  `host_specs` through the merge; `*drop` clears every per-host map; VCR
  tapes terminate every line; the jumpbox dial honors `~/.ssh/config`.

## HorseradSSH 2.0.0

Released 2026-12-03: the first fork release, built on the 1.3.0 baseline.
Breaking changes behind the major bump: **Unix only**, the **`radssh.hostkey`
module removed**, and **`ProxyJump` refused with its translation** instead of
silently ignored. Distribution is GitHub Release artifacts only.

- **Modern host keys:** `radssh.known_hosts` reads `ssh-ed25519`, every
  `ecdsa-sha2-nistp*` curve, and OpenSSH certificate lines, reloads when the
  file changes on disk, and reconciles with external writers before saving.
- **Connect retry:** bounded, jittered retries for transient failures
  (`connect.retries`, `connect.retry_delay`); host-key and credential
  failures are never retried, only named. New `*retry` reconnects hosts
  dropped mid-session, and `Cluster.failure_reasons()` backs the `Reasons:`
  line in the connect summary.
- **`sudo` works without a remote tty:** `run_command(..., initial_input=)`
  feeds command stdin, one local prompt per command line, with `sudo -S`
  inserted—the password crosses the encrypted channel, never argv, a file,
  or the log.
- **Honest results:** completion is judged by the status marker, not a
  `force_tty` session's always-0 return code, so the shell summary,
  histograms, `*tar`, and `*grep`/`*err` stop counting aborted runs as
  successes; failed jobs no longer take down their readers; the new frozen
  `HostResult` + `Cluster.results()` give scripts one record per host.
- **`*push`/`*run`:** per-host `ok`/`failed`/`unreachable` report with the
  script's sha256, session logging, cleanup unless `--keep`, quoted
  arguments, and `sh -c` by default so bash-less hosts work.
- **Fleet-scale evidence:** the shell and library exercised over real SSH
  against 10/100/1000-host fleets (three defects found and fixed, including
  a fixed-size console queue that silently discarded 76% of output at 1000
  hosts—now 4 items per host); all 43 star commands proven by `make sweep`
  against a live podman fleet.
- **The shell survives a bad command:** a local exception is logged and the
  session continues (through the closing tail); `--help`/`--version` answer
  before config is read; each `Cluster` owns its Ctrl-C abort event.

### Security

Reviewed with bandit, gitleaks, and pip-audit, with proof-of-concept tests
against a local SSH fleet. All findings fixed in this release.

- **`@revoked` host keys were accepted**—verification ignored the line's
  marker. Markers are checked first now: `@revoked` refuses under _any_
  `StrictHostKeyChecking`, a same-type `@cert-authority` line refuses
  outright (Paramiko exposes no CA-validation API—fail closed), and marker
  lines stay out of the plain accept/conflict loop.
- **`*push` could execute unverified bytes at a predictable path.**
  Destinations now carry a random per-invocation suffix, and hosts whose put
  failed never execute: only delivered bytes run.
- **`KnownHosts.save()` decides on the descriptor it opened** (regular file,
  uid ownership, `fchmod 0600`, truncate—no stat/open window; symlinks
  still followed on purpose), and session artifacts are created 0700/0600
  under `umask 077` regardless of the ambient umask.
- **Trust boundaries documented:** the TOFU host-key fallback drops
  `ssh-rsa` (SHA-1 signatures are disabled in OpenSSH 8.8+),
  `commands.restricted`/`commands.forbidden` are footgun guards and never a
  security boundary, plugin directories import as code so the settings file
  belongs at `0600`, and the benchmark fleet script is labeled test-harness
  only.

### Tooling and delivery

- `uv` + `pyproject.toml` + lockfile; pre-commit runs ruff, mypy `--strict`,
  bandit, gitleaks, shellcheck, actionlint, markdownlint, prettier,
  editorconfig-checker, and Vale.
- CI: style/lint/typecheck jobs plus a test matrix of Python 3.14/3.15 ×
  Paramiko 4/5; the packaging job asserts the wheel ships the plugin tree
  and install-smoke-tests the console script; `v*` tags publish a GitHub
  Release only when the tag matches the built version (wheel, sdist,
  `SHA256SUMS`).
- Coverage is branch-aware and deliberately ungated (`make coverage`)—a
  map of gaps, not a threshold.
- The Diátaxis documentation set landed under `docs/`, with one FAQ and an
  MkDocs Material site (`make docs`); repository audits are retired to git
  history and `docs/TODO.md` carries open work only.

## Earlier releases

Pre-fork upstream RadSSH. The itemized record of this era—every feature,
fix, and enhancement with its original version tag—is in
[CHANGELOG.md](CHANGELOG.md)'s pre-fork sections.

### 1.3.0 (never released)

Never tagged and never published, so no release date exists. Dropped Python 2
upstream; added ed25519 user authentication, single-host `auto_tty`,
`ordered_placeholder`, the `ssh_config` setting, `*drop` with no arguments,
URI-style `*add`, and `*result` redirection.

### 1.1.2 and earlier

1.1.2 (2018-05-24) is the last upstream RadSSH release on PyPI and the floor
for Python 2 users; earlier releases share its state. Treat this era as
unmaintained.

## Known limitations

- **Not on PyPI.** Install from a source checkout (`uv pip install .`). The
  `radssh` package on PyPI is the unmaintained upstream, frozen at 1.1.2.
- **Unix only:** Linux and macOS (use WSL from Windows). The shell imports
  `readline` at startup, which fails on native Windows, and nothing tests it.
- **Supported range:** Python 3.14+ with Paramiko 4 or 5 (`requires-python`,
  `paramiko>=4,<6`), verified on Python 3.14.10 with Paramiko 5.1.0; CI runs
  the suite across Python 3.14/3.15 × Paramiko 4/5. The `<6` ceiling is
  deliberate: radssh touches Paramiko's private transport and channel
  surfaces (inventory in `docs/TODO.md`), so a new major must be tested
  against them before it resolves into user installs.
- **Host-key verification** reads `ssh-ed25519`,
  `ecdsa-sha2-nistp256/384/521`, `ssh-rsa`, and OpenSSH certificate lines
  (`*-cert-v01@openssh.com`—the embedded key loads, so a cert-pinned host
  compares on the same name and fingerprint as its plain key) from
  `known_hosts`; `ssh-dss` only where the installed Paramiko still ships
  `DSSKey`. `@cert-authority` entries load but are refused when they match —
  fail closed, because Paramiko exposes no CA-validation API. `@revoked`
  entries refuse the key they name under any `StrictHostKeyChecking`.
  Ed25519 works for client authentication.
- **No GSSAPI (Kerberos) authentication:** Paramiko 5 removed it upstream,
  and there is no KDC fixture to verify an exchange against. Use keys or
  passwords.
- **No OpenSSH `Match` blocks:** Paramiko's `SSHConfig` does not implement
  them.
- **No PyCrypto:** the fork requires `cryptography` (installed as a Paramiko
  dependency); the PyCrypto fallback was removed with the fork.
- **`ProxyCommand` is not exercised end to end** by the test suite (unit-level
  assertions only), so a regression there would reach you first.
