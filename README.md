# RadSSH

RadSSH is a Python package that uses Paramiko to run commands across many remote hosts at once — a parallel shell, not a job scheduler. Connect to dozens or hundreds of hosts, type one command, and watch the output arrive.

## Install

```bash
uv venv --python 3.11 && uv pip install .     # from a source checkout
```

Requires Python 3.10 or 3.11 and Paramiko 2.7 through 3.x. RadSSH imports the `imp` module, which Python removed in 3.12, and it calls `paramiko.DSSKey` and `paramiko.__version_info__`, which Paramiko 4 and 5 removed. On an unsupported interpreter the shell starts and then prints `Plugins directory not found - *commands disabled` for every `*` command. See [Install](docs/how-to/install.md) for the version matrix and for `pip` instructions. On Windows, RadSSH works through `colorama`; Linux and macOS behave as expected.

## Quick start

```bash
python -m radssh.shell huey dewey louie
```

First run prompts for the password for the local user (or uses your SSH agent/keys), connects, and shows a `RadSSH $` prompt. Commands run on the hosts as you type them:

```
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

- Typing `exit` at the prompt runs `exit` **on the remote hosts**; it does not leave the shell. Use `*exit` or <Ctrl-D> to exit.
- There is no persistence of state. You cannot `cd` and stay in the directory; each command line runs in a fresh remote context. Compound commands work; interactive input does not.

Try `*info`, `*status`, and `*result` to see what the shell is doing.

## Documentation

All documentation lives in the [`docs/`](docs/README.md) directory, structured with the [Diátaxis](https://diataxis.fr) framework:

- [Tutorials](docs/tutorials/getting-started.md) — learning by doing, from install to a productive session.
- [How-to guides](docs/how-to/install.md) — task-oriented recipes: install, configure, secure credentials, write plugins, script with the API, troubleshoot.
- [Reference](docs/reference/star-commands.md) — exhaustive, dry: commands, settings, CLI, API, authfile format, FAQ.
- [Explanation](docs/explanation/architecture.md) — the why and the mental model: architecture, configuration precedence, host-key verification, plugins, roadmap.

A full audit of the current repository — what is good, what is stale, and what to modernize — is in [`docs/audit.md`](docs/audit.md).

The Sphinx documentation tree at [`docs/source/`](docs/source/index.rst) is **deprecated** and kept for historical reference. It does not reflect current behavior. A rebuild is tracked as a TODO.

## Project links

- Install: `pip install radssh`
- Repository: https://github.com/radssh/radssh
- Acknowledgements: built on [Paramiko](https://www.paramiko.org/)
- License: Revised BSD (see [`LICENSE.txt`](LICENSE.txt))
