# Install RadSSH

Use this guide to install RadSSH in a fresh environment, in a virtual environment, or from source.

## Prerequisites

- Python 3.10 or later (3.5+ minimum for the 1.3.x line, but use a modern interpreter)
- `pip`
- `Paramiko` and `netaddr` (installed automatically as dependencies)
- A working `ssh` client for host key trust (RadSSH reuses `~/.ssh/known_hosts` and `~/.ssh/config`)

## Install from PyPI

```bash
pip install radssh
```

Pip resolves `paramiko>=2.7.0` and `netaddr` automatically.

## Install from a source checkout

```bash
git clone https://github.com/radssh/radssh.git
cd radssh
pip install .
```

The package installs as `radssh` plus a `radssh.plugins` subpackage. Plugin modules in the source tree are copied into the `plugins` directory at install time.

## Install in a virtual environment

```bash
python3 -m venv venv
source venv/bin/activate
pip install .
```

This is the preferred workflow on shared machines: the install stays isolated, no `--user` flags are needed, and `pip` handles dependencies.

## Verify the install

Run the diagnostic module:

```bash
python -m radssh
```

You should see:

- The RadSSH version and the `radssh` module path
- The Paramiko, cryptography, and netaddr versions and paths
- The Python version and platform
- A capacity report for concurrent open files and threads

If you see an error, it means dependencies are missing or mismatched. Resolve the missing package with pip (`pip install paramiko netaddr`) before trying to use the shell.

## Common failure modes

- **Paramiko install fails.** Try `pip install paramiko` first; pre-install Paramiko with your distribution's package manager (`apt`/`dnf`/`yum`) if the wheel build fails.
- **Cryptography fails to build.** Install `python3-dev`, `libssl-dev`, `libffi-dev` (or the platform equivalents), then retry `pip install cryptography`.
- **You get "radssh is a package and cannot be directly executed".** This means you ran `python -m radssh` with the wrong submodule spelling. Use `python -m radssh` (the runtime diagnostic), not `python -m radssh.shell`.

## Uninstall

```bash
pip uninstall radssh
```
