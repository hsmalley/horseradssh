# HorseradSSH

**A spicier & faster radssh** — a maintained fork of RadSSH, whose upstream is no longer updated.

HorseradSSH is a Python package that uses Paramiko to run commands across many remote hosts at once — a parallel shell, not a job scheduler. Connect to dozens or hundreds of hosts, type one command, and watch the output arrive.

## Install

```bash
uv venv && uv pip install .     # from a source checkout; uv reads .python-version
```

Requires Python 3.14 or newer and Paramiko 4 or 5 (verified on Python 3.14.10 with Paramiko 5.1.0). See [Install](docs/how-to/install.md) for details and for `pip` instructions. On Windows, HorseradSSH runs through `colorama`; on Linux and macOS it runs natively.

## Quick start

```bash
python -m radssh.shell huey dewey louie
```

First run authenticates with your SSH agent or keys and, if those do not work, prompts for the local user's password; then it connects and shows a `RadSSH $` prompt. Commands run on the hosts as you type them:

```text
RadSSH $ hostname
[huey] huey.example.org
[dewey] dewey.example.org
[louie] louie.example.org
Average completion time for 3 hosts: 0.059s

RadSSH $ uptime
[huey]  15:21:28 up 6 days, 22:49, 17 users,  load average: 0.30, 0.43, 0.39
[louie] 15:43  up 652 days,  4:59, 0 users, load averages: 0.44 0.20 0.17
[dewey]  15:21:28 up 109 days, 23:28,  3 users,  load average: 0.27, 0.09, 0.07
Average completion time for 3 hosts: 0.045s

RadSSH $ *exit
```

Two things to know before your first session:

- Use `*exit` or Ctrl-D to exit.
- State does not persist between commands: you cannot `cd` and stay in the directory, because each command line runs in a fresh remote context. (The `*cd` plugin provides its own session-level directory.) Compound commands work; interactive input does not.

Try `*info`, `*status`, and `*result` to see what the shell is doing.

## Documentation

All documentation lives in the [`docs/`](docs/README.md) directory, structured with the [Diátaxis](https://diataxis.fr) framework:

- [Tutorials](docs/tutorials/getting-started.md) — learning by doing, from install to a productive session.
- [How-to guides](docs/how-to/install.md) — task-oriented recipes: install, configure, secure credentials, write plugins, script with the API, troubleshoot.
- [Reference](docs/reference/star-commands.md) — exhaustive, dry: commands, settings, CLI, API, authfile format, FAQ.
- [Explanation](docs/explanation/architecture.md) — the why and the mental model: architecture, design principles, configuration precedence, host-key verification, plugins, roadmap.

A full audit of the current repository — what is good, what is stale, and what to modernize — is in [`docs/audit.md`](docs/audit.md).

## Project links

- Install: from a source checkout — see the [install guide](docs/how-to/install.md). Not published to PyPI; PyPI's `radssh` package is the unmaintained upstream, frozen at 1.1.2.
- Repository: <https://github.com/hsmalley/horseradssh>
- Upstream: forked from [radssh/radssh](https://github.com/radssh/radssh), originally authored by Paul Kapp
- Acknowledgements: built on [Paramiko](https://www.paramiko.org/)
- License: Revised BSD (see [`LICENSE.txt`](LICENSE.txt))

## Development

Tooling targets Python 3.14 (pinned in `.python-version`; configured in `pyproject.toml`) and is enforced by [pre-commit](https://pre-commit.com/) hooks.

```bash
make setup     # one-time per clone: install the git hook (fetched via uv, nothing installed globally)
make lint      # run every check against the whole tree
make format    # apply all formatters and auto-fixes to the whole tree
make sweep     # run the star-command suite over real SSH against a local podman fleet
make coverage  # test suite with a branch-aware coverage report (currently 57%)
```

CI runs on every pull request and push to `main`: the full pre-commit suite (markdownlint, prettier, bandit, shellcheck, actionlint, editorconfig-checker), then ruff, mypy, pytest across a Python 3.14/3.15 x Paramiko 4/5 matrix, and a packaging job that builds the wheel, asserts it ships the plugin tree, install-smoke-tests it, and uploads the dists as run artifacts. A `v*` tag runs the same pipeline behind a guard that refuses a tag not matching the built version: bump `radssh.version_info`, push the tag, take `package-dists` from the run.

Dependency updates: Renovate covers pre-commit hooks, GitHub Actions, Python dependencies (`pyproject.toml` + `uv.lock`), and `.python-version`, under a dependency dashboard — it is the only version-update bot (Dependabot's duplicate pip config was removed; its security advisories are a repository setting that does not use that file). A separate manually-triggered workflow runs the star suite against a live podman fleet. Run `make help` for all targets.
