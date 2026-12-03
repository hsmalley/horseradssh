# To-do list

Open work only. Closed items leave this file: the detailed record lives in [RELEASE_NOTES.md](../RELEASE_NOTES.md), the modernization completion evidence in [Planning → 01](planning/01-modernization.md), and the behavior itself in the test suite. The repository audits are retired—every finding closed; the reports remain in git history.

## Open

- [ ] **Evaluate Paramiko 6 before raising the version ceiling.** `pyproject.toml` caps Paramiko below 6 because radssh touches private transport and channel surfaces. Re-verify each one first:
  - [ ] `ssh.py`—`Transport._preferred_keys`, `_preferred_ciphers`, `_preferred_kex`, `_preferred_macs` (`limit_transport_algorithms`)
  - [ ] `ssh.py`—`Transport._channels` and `channel.get_name() == transport.remote_version` (the force_tty session identity)
  - [ ] `ssh.py`—`Channel.status_event`
  - [ ] `keepalive.py`—`Transport.completion_event` (shared with rekey), `Transport._send_user_message`
  - [ ] `authmgr.py`—`Transport.save_banner`, `transport.auth_handler.banner`
- [ ] **Extend the mypy annotation ratchet.** `results`, `config`, `dispatcher`, `ipmatch`, and `star_commands` require every def annotated (per-module overrides in `pyproject.toml`). Next: `ssh.py`, `shell.py`, then the plugin tree. `--strict` reported 485 errors at the second review.
- [ ] **Close the named coverage holes.** Overall 63% branch coverage, deliberately ungated (`make coverage`): `shell.py` 30%, `star_tty.py` 18%, `keepalive.py` 40%, `authmgr.py` 64%, and 0% in `plugins/__main__.py`, `plugins/file_lookup.py`, `plugins/formatters.py`.
- [ ] **Remove `AuthManager`'s `include_agent`/`include_userkeys` parameters.** Deprecated with `FutureWarning`; the last caller was removed in the second review, so nothing passes them now. Planned for 2.0.
- [ ] **Decide the first fork release.** Pick the version number and promote the `Unreleased` sections in `CHANGELOG.md` and `RELEASE_NOTES.md`. Git tags still stop at `v1.1.2`.
- [ ] **Check the Dependabot security-update setting.** Version updates moved to Renovate; whether GitHub security advisories are enabled is a repository setting this tree can't show.
- [ ] **Decide a nonzero default `quota.bytes`.** It would bound the per-host memory the quotas note describes, but a default cap truncates `*get` and `*tar` of large files, which stream through the same quota - blocked on exempting those two commands or making the cap explicit per command.

Feature sequencing lives in the [planning documents](planning/00-vision-and-decisions.md), each with its own Status line: modernization delivered, the transport spike hasn't run, feature steps 3-5 planned, the runbook schema proposed.
