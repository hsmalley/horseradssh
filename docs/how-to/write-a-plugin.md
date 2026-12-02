# Write a plugin

Use this guide to add a custom `*command` (or a custom host lookup) to the RadSSH shell.

## Prerequisites

Run the shell on Python 3.10 or 3.11. The plugin loader imports `imp`, which the standard library removed in Python 3.12, so no plugin loads on a newer interpreter. See [How-to → Install](install.md#supported-python-versions).

## How plugins load

RadSSH imports every `.py` file in the system plugin directory and in any directory listed in the `plugins` setting. Each module is imported once; if it raises an exception, the load failure is logged as an error and the plugin is skipped. This means a broken plugin never blocks the rest of the shell.

The system plugin directory is the `plugins` directory beside the file you run (`os.path.dirname(os.path.realpath(sys.argv[0]))/plugins`, at `radssh/shell.py:348-349`). When you launch the shell as `python -m radssh.shell` from an installed package, that resolves to `site-packages/radssh/plugins`. Directories that do not exist are skipped silently.

Add user directories via config. Separate multiple directories with a semicolon:

```text
plugins=~/radssh_plugins;~/shared_plugins
```

or on the command line:

```bash
python -m radssh.shell --plugins=~/radssh_plugins host1 host2
```

## Anatomy of a plugin module

A plugin module is an importable Python file. It may define:

| Name                    | Type     | Purpose                                                                                |
| ----------------------- | -------- | -------------------------------------------------------------------------------------- |
| `init(**kwargs)`        | function | Called once after import, with `defaults`, `auth`, `plugins`, `star_commands`, `shell` |
| `lookup(name)`          | function | Translate a symbolic name into a set of hosts                                          |
| `command_listener(cmd)` | function | Notification of each command line before execution                                     |
| `star_commands`         | dict     | Maps `'*command'` strings to `StarCommand` instances                                   |

All of these are optional. A module that defines none of them is loaded but does nothing.

## Import path

The `StarCommand` class is at a different import path in an installed distribution than in a source checkout:

| Context                                                 | Import                                        |
| ------------------------------------------------------- | --------------------------------------------- |
| Installed package (`uv pip install .`, `pip install .`) | `from radssh.plugins import StarCommand`      |
| Source checkout, running from the repository root       | `from radssh.core_plugins import StarCommand` |

The source tree keeps plugin modules in `radssh/core_plugins/` and `radssh/extra_plugins/`, and the build step copies them into `radssh/plugins/`. Code that must work in both contexts uses a guarded import:

```python
try:
    from radssh.plugins import StarCommand  # installed
except ImportError:
    from radssh.core_plugins import StarCommand  # source checkout
```

## Minimal example

A plugin that adds a `*greet` command:

```python
from radssh.plugins import StarCommand


def star_greet(cluster, logdir, cmdline, *args):
    """Print the size of the active cluster."""
    print(f"Cluster has {len(cluster)} hosts")
    return "ok"


star_commands = {"*greet": StarCommand(star_greet, synopsis="Show cluster size")}
```

Save it as `~/radssh_plugins/greet.py`, restart the shell, and run `*greet`.

Give the handler a docstring, or pass `help_text=` to `StarCommand`. The class reads `help_text` first and the handler docstring second; a command with neither has no help text and `*help` reports an error for it.

## Passive variables

Plugins can define `init(**kwargs)` to capture shell state. The current keyword arguments (subject to change) are:

- `defaults` — dict of merged config settings
- `auth` — the `AuthManager` used by the shell
- `plugins` — dict of loaded plugin modules indexed by module name
- `star_commands` — dict of `*command` name → `StarCommand`
- `shell` — the shell entry function

Treat these as read-only unless you know exactly what you are changing.

## Lookup plugins

A lookup plugin translates a name into hosts. Return an iterator of 3-tuples:

```python
def lookup(name):
    if not name.startswith("team-"):
        return None
    team = name.split("-", 1)[1]
    return iter([(f"web-{i}", f"web-{i}.{team}.example.org", None) for i in range(1, 10)])
```

The tuple is `(label, hostname_or_socket, socket_or_None)`. The label is used for output and logging; `hostname` is the host RadSSH connects to; the optional socket is used only if you connect manually (for example to a proxied/forwarded destination).

## Verify your plugin

Start the shell and list the command. Use the module form of the plugin tool:

```bash
python -m radssh.plugins list
```

This lists loaded plugins and reports any that failed to import. The command imports the plugin loader, so it fails on Python 3.12 and later. Where that is your interpreter, confirm the plugin file imports on its own:

```bash
python -c "import importlib.util,sys; s=importlib.util.spec_from_file_location('greet',\"$HOME/radssh_plugins/greet.py\"); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); print(m.star_commands)"
```

## Disable a plugin

To skip a plugin the shell loads by default:

```bash
python -m radssh.shell --disable_plugins=badplugin host1 host2
```

See [Explanation → Plugin architecture](../explanation/plugin-architecture.md) for the full design.
