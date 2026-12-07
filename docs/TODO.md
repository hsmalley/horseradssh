# To-do list

Open work only. Closed items leave this file: the itemized record lives in [CHANGELOG.md](../CHANGELOG.md), the release highlights in [RELEASE_NOTES.md](../RELEASE_NOTES.md), and the behavior itself in the test suite. The repository audits are retired—every finding closed; the reports remain in git history.

## Open

- [ ] **Build the optional Mitogen back end.** Paramiko stays the default; Mitogen is a per-session opt-in past the measured crossover. Decision record and measurements: [Migration and roadmap → Optional transport back end](explanation/migration-and-roadmap.md#optional-transport-back-end-decided-2026-12-07). Scope: exec + streaming landed as the first increment (the `transport_backend` setting and `Cluster(backend=...)`); still open—session introspection (`update_connections`, `status`, retry classification) as the next seam, then file transfer and the `sudo`/`via`/`kubectl` methods, each with its own tests. The seam is `TransportBackend` in `radssh/ssh.py` (connect, exec, persistent-session query, close—pinned by `tests/test_transport_seam.py`). Acceptance criteria—each surfaced by a spike harness, each needs a test. Harnesses: `benchmarks/mitogen_spike.py` (streaming, fan-out, remediation, and the abrupt-exit lifetime check—the numbers above), `benchmarks/hostkey_agent_spike.py` (host-key modes and ssh-agent), `benchmarks/degraded_spike.py` (degraded targets: read-only `/tmp`, a full `/tmp`). Criteria:
  - [x] Abrupt exit leaves no interpreter on any target (killed spike runs leaked 79).
  - [x] Mitogen errors surface as RadSSH's specific messages (it reports `PasswordError` for every auth failure, and one generic sentence for changed vs unknown host keys).
  - [x] The ~6 PID / ~18.4 MB per-host footprint is documented where users will see it.
  - [x] Caller `ssh_args` can't weaken its host-key modes (BatchMode turned `accept` into a refusal twice).

- [ ] **Close the second-round survivors: the shell main loop, the authfile parser, and the TUI tail.** What survives concentrates where the suite probes little (counts from the 2026-12-07 full rerun): `shell.radssh_shell_main` (358 of 573), `shell.shell` (137 of 267), `AuthManager.read_auth_file` (73 of 215), and the editor's `_edit`/`_pick`/draw tails (158; a sample read as width arithmetic and falsy-default equivalents, so sample again before asserting). Untouched by that round: `console` (37% killed) and `plugins.banner` (37%). Rerun one module at a time with `make mutmut MODULE=<name>`.
