# How to write a plugin

This guide shows you how to add a custom `*command` (or a custom host lookup) to the RadSSH shell.

## Prerequisites

Run the shell on Python 3.14 or newer with Paramiko 4 or 5. See [How-to → Install](install.md#supported-python-versions).

## How plugins load

RadSSH imports every `.py` file in the built-in plugin directory and in any directory listed in the `plugins` setting. Each module is imported once; if it raises an exception, the load failure is logged as an error and the plugin is skipped. This means a broken plugin never blocks the rest of the shell.

The built-in plugin directory is the `plugins` directory inside the installed `radssh` package (`radssh/shell.py` derives it from its own file location, so discovery works from any working directory and from any launcher). When you launch the shell as `python -m radssh.shell` from an installed package, that resolves to `site-packages/radssh/plugins`. Directories that don't exist are skipped silently.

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

These are optional. A module that defines none of them is loaded but does nothing.

## Import path

One path everywhere—source checkout or installed distribution:

```python
from radssh.plugins import StarCommand
```

Plugin modules live in `radssh/plugins/` (loaded by default) and `radssh/extra_plugins/` (optional). Both ship as source; there is no build-time copying, and the shell discovers them from the package location.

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

Give the handler a docstring, or pass `help_text=` to `StarCommand`. The class reads `help_text` first and the handler docstring second; a command with neither gets the placeholder text "Help not provided and no docstring available" when you ask for `*help`.

In sequence:

1. Create the plugin directory you listed in `plugins=` (for example `~/radssh_plugins`).
2. Save the module into it as `greet.py`.
3. Restart the shell and run `*greet`.

## Passive variables

Plugins can define `init(**kwargs)` to capture shell state. The current keyword arguments (subject to change) are:

- `defaults`—dict of merged config settings
- `auth`—the `AuthManager` used by the shell
- `plugins`—dict of loaded plugin modules indexed by module name
- `star_commands`—dict of `*command` name → `StarCommand`
- `shell`—the entry function for the shell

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

The tuple is `(label, hostname_or_socket, socket_or_None)`. The label is used for output and logging. `hostname` is the host RadSSH connects to. The optional socket is used only if you connect manually (for example to a proxied/forwarded destination).

## Verify your plugin

Start the shell and list the command. Use the module form of the plugin tool:

```bash
python -m radssh.plugins list
```

This lists loaded plugins and reports any that didn't import. To check a plugin file in isolation:

```bash
python -c "import importlib.util,sys; s=importlib.util.spec_from_file_location('greet',\"$HOME/radssh_plugins/greet.py\"); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); print(m.star_commands)"
```

## Disable a plugin

To skip a plugin the shell loads by default:

```bash
python -m radssh.shell --disable_plugins=badplugin host1 host2
```

See [Explanation → Plugin architecture](../explanation/plugin-architecture.md) for the full design.
