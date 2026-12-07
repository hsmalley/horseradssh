# To-do list

Open work only. Closed items leave this file: the itemized record lives in [CHANGELOG.md](../CHANGELOG.md), the release highlights in [RELEASE_NOTES.md](../RELEASE_NOTES.md), and the behavior itself in the test suite. The repository audits are retired—every finding closed; the reports remain in git history.

## Open

- [ ] **Close the second-round survivors: the shell main loop, the authfile parser, and the TUI tail.** What survives concentrates where the suite probes little (counts from the 2026-12-07 full rerun): `shell.radssh_shell_main` (358 of 573), `shell.shell` (137 of 267), `AuthManager.read_auth_file` (73 of 215), and the editor's `_edit`/`_pick`/draw tails (158; a sample read as width arithmetic and falsy-default equivalents, so sample again before asserting). Untouched by that round: `console` (37% killed) and `plugins.banner` (37%). Rerun one module at a time with `make mutmut MODULE=<name>`.
