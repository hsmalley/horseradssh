# How to install HorseradSSH

This guide shows you how to install HorseradSSH in a fresh environment, in a virtual environment, or from source.

## Prerequisites

- Python 3.14 or newer and Paramiko 4 or 5. See [Supported Python versions](#supported-python-versions) for the declarations and what installers refuse. `.python-version` pins the development interpreter.
- A working `ssh` client for host key trust (RadSSH reuses `~/.ssh/known_hosts` and `~/.ssh/config`)
- Linux or macOS. Windows isn't supported: the shell imports `readline`, `fcntl`, and `termios` at startup, which Windows Python doesn't ship. Run RadSSH inside Windows Subsystem for Linux (WSL) if your workstation runs Windows.

## Supported Python versions

The supported range is Python 3.14+ with Paramiko 4 or 5, verified on Python 3.14 and 3.15 with Paramiko 5.1.0. Installers enforce it from `pyproject.toml` (`requires-python = ">=3.14"`, `paramiko>=4,<6`). Older interpreters are refused at install time instead of failing at runtime.

| Component             | Status                                                                                                                                                                                                                                               |
| --------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Python 3.14+          | Supported and verified.                                                                                                                                                                                                                              |
| Python 3.13 and older | Refused at install via `Requires-Python`. Nothing older is tested.                                                                                                                                                                                   |
| Paramiko 4, 5         | The `<6` ceiling keeps a major version out of installs: radssh's private transport surfaces haven't been tested against it. The release is read from `paramiko.__version__`, and Digital Signature Algorithm (DSA) paths (`DSSKey`) degrade cleanly. |

## Install with uv

`uv` selects the interpreter, creates the environment, and resolves dependencies in one step. it's the recommended workflow for this repository.

```bash
# In a source checkout: create an environment (uv reads .python-version) and install
uv venv
uv pip install .
```

`.python-version` pins the project interpreter, so every later `uv` command picks the same one. For a reproducible environment, `uv sync` creates it from `uv.lock` and includes the `dev` tools (pytest, ruff, mypy):

```bash
uv sync
```

For a tool install that exposes commands on `PATH`:

```bash
uv tool install .
```

HorseradSSH provides a `horseradssh` console script; the module form works as well:

```bash
horseradssh <hosts...>
uv run python -m radssh.shell <hosts...>
```

## Install for development

`uv sync` creates an editable environment from `uv.lock`, including the `dev` group (pytest, ruff, mypy), so edits to the checkout apply without reinstalling:

```bash
uv sync
uv run python -m radssh.shell <hosts...>
uv run pytest
```

Run every check against the whole tree through the pre-commit hooks (see the repository `Makefile`):

```bash
make lint
```

Two behaviors to know when you install from a checkout:

- There is no build-time file copying: the plugin packages (`radssh.plugins`, `radssh.extra_plugins`) ship as source, so an install never writes into the working tree.
- To read the installed version, run `python -c "import radssh; print(radssh.version)"`. The attribute `radssh.__version__` doesn't exist.

## Install with pip

```bash
python3.14 -m venv venv
source venv/bin/activate
pip install .
```

The distribution is named `horseradssh` (not yet published to PyPI); `pip` resolves `paramiko>=4,<6` automatically. The import package remains `radssh`, with `radssh.plugins` and `radssh.extra_plugins` shipping as source—there is no build-time copying.

## Verify the install

1. Confirm that the plugin framework imports:

   ```bash
   python -c "import radssh.plugins; print('plugins import OK')"
   ```

   You see `plugins import OK`.

2. Run the diagnostic module:

   ```bash
   python -m radssh
   ```

   The output looks like this:

- The RadSSH version and the `radssh` module path
- The Paramiko and cryptography versions and paths
- The Python version and platform
- A capacity report for concurrent open files and threads

The report prints on Paramiko 4 and 5 as well: the release is read from `paramiko.__version__` instead of the removed `__version_info__`.

If you see an error, it means dependencies are missing or mismatched. Resolve the missing package with `uv pip install paramiko` (or `pip install`) before using the shell.

## Common failure modes

- **`Plugins directory not found - *commands disabled`.** The plugin framework didn't import at startup. Confirm the package is installed with `python -c "import radssh.plugins"` and read the `RuntimeWarning` text for the failing module.
- **`AttributeError: module 'paramiko' has no attribute '__version_info__'`.** You are running the unmaintained upstream `radssh` or a pre-modernization checkout. Install this fork from source: `uv pip install .`.
- **DSA keys don't load.** Paramiko 4 and 5 removed the DSA key type; HorseradSSH skips those paths. Generate a new key with `ssh-keygen -t ed25519`.
- **Paramiko install fails.** Try `pip install paramiko` first; pre-install Paramiko with your distribution's package manager (`apt`/`dnf`/`yum`) if the build of the wheel fails.
- **Cryptography fails to build.** Install `python3-dev`, `libssl-dev`, `libffi-dev` (or the platform equivalents), then retry `pip install cryptography`.

## Uninstall

```bash
pip uninstall horseradssh
```
