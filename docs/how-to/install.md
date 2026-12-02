# Install RadSSH

Use this guide to install RadSSH in a fresh environment, in a virtual environment, or from source.

## Prerequisites

- Python 3.10 or 3.11. RadSSH imports the `imp` module, which the standard library removed in Python 3.12, so the shell loads no plugins on 3.12 and later. See [Supported Python versions](#supported-python-versions).
- Paramiko 2.7 through 3.x. Paramiko 4 and 5 removed `paramiko.DSSKey` and `paramiko.__version_info__`, both of which RadSSH calls.
- `netaddr` (installed automatically as a dependency)
- A working `ssh` client for host key trust (RadSSH reuses `~/.ssh/known_hosts` and `~/.ssh/config`)

## Supported Python versions

The code was last verified on Python 3.11. The table records what happens on newer interpreters.

| Interpreter    | Result                                                                                                                                                                                                          |
| -------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 3.10, 3.11     | Works. Plugins load.                                                                                                                                                                                            |
| 3.12 and later | Every plugin fails to load (`ModuleNotFoundError: No module named 'imp'` at `radssh/plugins/__init__.py:89`). The shell prints `Plugins directory not found - *commands disabled` in place of each `*` command. |
| Paramiko 4, 5  | `python -m radssh` raises `AttributeError: module 'paramiko' has no attribute '__version_info__'`.                                                                                                              |

The package metadata declares no `python_requires` at all and no upper bound on Paramiko (`paramiko>=2.7.0`), so `pip` and `uv` install a combination that fails. Pin the interpreter and Paramiko as shown below until the limits are declared in `pyproject.toml`.

## Install with uv

`uv` selects the interpreter, creates the environment, and resolves dependencies in one step. It is the recommended workflow for this repository.

```bash
# In a source checkout: create an environment on a working interpreter and install
uv venv --python 3.11
uv pip install .
```

Pin the interpreter for the project so every later `uv` command picks the same one. `uv python pin` writes `.python-version`:

```bash
uv python pin 3.11
uv pip install .
```

Once `pyproject.toml` exists, `uv sync` replaces `uv pip install` and reads `uv.lock` for a reproducible environment.

For a tool install that exposes commands on `PATH`:

```bash
uv tool install --python 3.11 .
```

RadSSH has no console script entry points. `uv tool install` gives you no runnable command, so use `uv run` with the module form:

```bash
uv run --python 3.11 python -m radssh.shell <hosts...>
```

## Install for development

Use an editable install so edits to the checkout take effect without reinstalling. A `.env` file is a supported way to give `uv` project settings before `pyproject.toml` exists:

```bash
# .env
UV_PROJECT_ENVIRONMENT = ".venv"
UV_PYTHON = "3.11"
```

```bash
uv venv --python 3.11
uv pip install -e .
uv pip install pytest ruff mypy
uv run python -m radssh.shell <hosts...>
```

Run linters and formatters without adding them to the environment:

```bash
uvx ruff check radssh tests
uvx --with=mypy mypy radssh/ssh.py
```

Two behaviors to know when you install from a checkout:

- `setup.py` merges `radssh/core_plugins/` and `radssh/extra_plugins/` into `radssh/plugins/` at build time, and runs `os.mkdir('radssh/plugins')` when the file is imported. An install from a checkout therefore writes into the working tree. Both paths are gitignored, so `git status` stays clean.
- To read the installed version, run `python setup.py --version` (prints `1.3.0`) or `python -c "import radssh; print(radssh.version)"`. The attribute `radssh.__version__` does not exist.

## Install with pip

```bash
python3.11 -m venv venv
source venv/bin/activate
pip install .
```

To install from PyPI, replace `.` with `radssh`. Pip resolves `paramiko` and `netaddr` automatically. Constrain Paramiko where your environment offers Paramiko 4 or newer:

```bash
pip install 'paramiko<4'
```

The package installs as `radssh` plus a `radssh.plugins` subpackage. Plugin modules in the source tree are copied into the `plugins` directory at install time, so the import path in an installed distribution is `radssh.plugins`, not `radssh.core_plugins`.

## Verify the install

Confirm that the plugin loader imports. This is the check that detects an unsupported interpreter:

```bash
python -c "import radssh.plugins; print('plugins import OK')"
```

On a supported interpreter you see `plugins import OK`. On Python 3.12 or later you see `ModuleNotFoundError: No module named 'imp'`.

Then run the diagnostic module:

```bash
python -m radssh
```

You will see:

- The RadSSH version and the `radssh` module path
- The Paramiko, cryptography, and netaddr versions and paths
- The Python version and platform
- A capacity report for concurrent open files and threads

`python -m radssh` raises `AttributeError` on Paramiko 4 and 5. Use the import check above as the primary verification on those versions.

If you see an error, it means dependencies are missing or mismatched. Resolve the missing package with `uv pip install paramiko netaddr` (or `pip install`) before using the shell.

## Common failure modes

- **`Plugins directory not found - *commands disabled`.** The plugin loader failed to import. This is a Python version problem (3.12 or later), not a missing directory. Confirm with `python -c "import radssh.plugins"`.
- **`AttributeError: module 'paramiko' has no attribute '__version_info__'`.** Paramiko 4 or 5 is installed. Install `paramiko<4`, or use the import check in [Verify the install](#verify-the-install).
- **`ModuleNotFoundError: No module named 'paramiko.DSSKey'` or a DSA key warning.** Paramiko 4 and 5 removed the DSA key type. Generate a new key with `ssh-keygen -t ed25519`.
- **`ModuleNotFoundError: No module named 'netaddr'`.** Dependencies did not resolve. Install them explicitly: `pip install paramiko netaddr` (or `uv pip install paramiko netaddr`).
- **Paramiko install fails.** Try `pip install paramiko` first; pre-install Paramiko with your distribution's package manager (`apt`/`dnf`/`yum`) if the wheel build fails.
- **Cryptography fails to build.** Install `python3-dev`, `libssl-dev`, `libffi-dev` (or the platform equivalents), then retry `pip install cryptography`.

## Uninstall

```bash
pip uninstall radssh
```
