# Write a plugin

Use this guide to add a custom `*command` (or a custom host lookup) to the RadSSH shell.

## How plugins load

RadSSH imports every `.py` file in `radssh/plugins/` (the system directory) and in any directory listed in the `plugins` setting. Each module is imported once; if it raises an exception, the load is logged as a warning and the plugin is skipped. This means a broken plugin never blocks the rest of the shell.

Add user directories via config:

```
plugins=~/radssh_plugins
```

or on the command line:

```bash
python -m radssh.shell --plugins=~/radssh_plugins host1 host2
```

## Anatomy of a plugin module

A plugin module is an importable Python file. It may define:

| Name | Type | Purpose |
|------|------|---------|
| `init(**kwargs)` | function | Called once after import, with `defaults`, `auth`, `plugins`, `star_commands`, `shell` |
| `lookup(name)` | function | Translate a symbolic name into a set of hosts |
| `command_listener(cmd)` | function | Notification of each command line before execution |
| `star_commands` | dict | Maps `'*command'` strings to `StarCommand` instances |

All of these are optional. A module that defines none of them is loaded but does nothing.

## Minimal example

A plugin that adds a `*banner`-style command:

```python
from radssh.core_plugins import StarCommand

def star_greet(cluster, logdir, cmdline, *args):
    print(f"Cluster has {len(cluster)} hosts")
    return 'ok'

star_commands = {
    '*greet': StarCommand(star_greet, synopsis='Show cluster size')
}
```

Save it as `~/radssh_plugins/greet.py`, restart the shell, and run `*greet`.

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
    if not name.startswith('team-'):
        return None
    team = name.split('-', 1)[1]
    return iter([(f"web-{i}", f"web-{i}.{team}.example.org", None)
                 for i in range(1, 10)])
```

The tuple is `(label, hostname_or_socket, socket_or_None)`. The label is used for output and logging; `hostname` is the host RadSSH connects to; the optional socket is used only if you connect manually (for example to a proxied/forwarded destination).

## Verify your plugin

```bash
python -m radssh.plugins list
```

Lists loaded plugins, and reports any that failed to import.

## Disable a plugin

To skip a plugin the shell loads by default:

```bash
python -m radssh.shell --disable_plugins=badplugin host1 host2
```

See [Explanation → Plugin architecture](../explanation/plugin-architecture.md) for the full design.
