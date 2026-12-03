# Plugin architecture

RadSSH is extensible through a small, well-documented plugin system because everything outside the minimal core belongs in a plugin. Plugins are Python modules that the shell imports at startup.

## Why plugins

Core features are intentionally minimal: dispatching commands in parallel, authentication, host key trust, and logging.

Everything else—alias support, targeted grep, TTY mode, port forwarding, custom formatting—is a plugin. The goal is to keep the core small and the user experience flexible.

## Loading model

At startup, the shell:

1. Imports every `.py` file from each directory listed in the `plugins` setting, in order, then from the bundled `radssh/plugins/` and `radssh/extra_plugins/` directories.
2. Skips a module whose bare filename was already loaded, or whose name appears in `disable_plugins`. First directory wins, so a plugin file from the user overrides a bundled plugin with the same name.
3. Logs any import failure as an error (`logger.error`); the plugin is skipped.
4. Applies plugin settings from the merged config (`plugin.<name>.<key>`) before calling `init()`.
5. Invokes each plugin's `init(**kwargs)` function (if defined).

## Plugin types

A plugin module can define any of the following special object names:

### `init(**kwargs)`

Called after a plugin is successfully imported. Receives `defaults`, `auth`, `plugins`, `star_commands`, `shell`. Use this to capture shell state.

### `lookup(name)`

A function that takes a symbolic name and returns an iterator of 3-tuples `(label, hostname_or_socket, socket_or_None)`—the same shape the [lookup how-to](../how-to/write-a-plugin.md#lookup-plugins) documents. The shell uses this to translate plugin-specific names into actual host connections. Returning `None` means the plugin doesn't recognize the name.

### `command_listener(cmd)`

A function that takes a command line and returns the (possibly changed) command line. The shell uses this to tell plugins about each command as it's typed; plugins can also override the command.

### `star_commands`

A dict mapping `'*command'` strings to `StarCommand` instances (or plain functions, which are converted automatically). The shell hands this dict to the `star_commands` module on import.

## StarCommand class

The `StarCommand` class provides:

- `handler`—the callable
- `synopsis`—one-line description
- `help_text`—full help text (shown by `*help`)
- `min_args` / `max_args`—argument count validation
- `auto_help`—whether `-h`, `--help`, or `-?` among the arguments prints `help_text`; the `min_args`/`max_args` checks always print it when they fire, whether `auto_help` is set
- `version`—optional version string (`radssh/plugins/__init__.py`)
- `tab_completion`—optional function for tab completion

If the handler has no docstring and you pass no `help_text`, the fallback fills both attributes with a "not provided" placeholder. `*help` then always has something to print—but a real docstring or `help_text=` is better.

## Settings plumbing

Plugin settings are configured via the config file with `plugin.<name>.<key>` syntax. For example:

```text
plugin.star_tty.prompt_delay=10
plugin.star_tty.rc_file=~/.radssh_tty_rc
plugin.star_cd.paths=/opt/extra/bin:/opt/more/bin
```

The shell updates the plugin's local `settings` dict before calling `init()`. The full key list is in [Reference → Configuration settings](../reference/config-settings.md).

## Failure model

- Import failures are logged as errors; the shell continues with the rest of the plugins.
- `init()` failures are also logged, and the shell continues.
- `lookup()` returning `None` is a signal that the plugin doesn't handle the name, not a failure.
- `command_listener()` exceptions aren't** caught: the shell feeds each command line to listeners with no per-listener handler, and only the loop over the session handles `KeyboardInterrupt` and `EOFError`. A raising listener propagates out of the session loop and ends the shell.

A well-behaved plugin can't crash the shell; a buggy one can. Keep listener and lookup code defensive.

## How to write one

See [Write a plugin how-to](../how-to/write-a-plugin.md).
