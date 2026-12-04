# How to customize configuration

This guide shows you how to set RadSSH behavior without editing code.

## Where settings live

RadSSH reads settings from four sources, in increasing order of precedence (see [Explanation → Configuration precedence](../explanation/configuration-precedence.md) for how the layers combine):

1. Embedded defaults (inside the package; printable via `python -m radssh.config`)
2. System file `/etc/radssh_config` (if it exists)
3. User file `~/.radssh_config` (if it exists)—controlled by the `user.settings` setting
4. Command-line `--keyword=value` options (highest precedence, and only honored if `user.settings` is set)

## Edit with the setup tool

```bash
python -m radssh.setup
```

Opens a full-screen editor over every setting. Each row shows the value in force and where it comes from—your file, `/etc/radssh_config`, or the built-in default—plus what the key means. Settings with fixed choices (`on`/`off`, `loglevel`, the 256-color console formatters) offer their values to pick from; free-text values are validated as you enter them. `s` to save, `r` to drop an override back to its default, `q` to quit.

Saving copies the previous file to `~/.radssh_config.bak`, writes only your overrides (anything you leave unset keeps its default), and sets the file to `0600`.

The same operations are available without a terminal:

```bash
python -m radssh.setup --set loglevel=DEBUG --set auto_tty=on
python -m radssh.setup --get loglevel
python -m radssh.setup --check
```

The three steps below are the manual route to the same file.

## Step 1: Dump the default template

Run the config utility and save the output:

```bash
python -m radssh.config > ~/.radssh_config
```

The output is a comment-only template. Each line is a `keyword=value` setting commented out.

## Step 2: Edit the file

Uncomment the lines you want to change, and set values. Some useful starting points:

- `output_mode=ordered`—preserve host ordering when output arrives
- `socket.timeout=60`—longer connection/read timeout
- `max_threads=120`—thread pool size for connections and command dispatch
- `logdir=session_%Y%m%d_%H%M%S`—session logging directory (expands datetime elements)
- `show_altered_commands=on`—print when a plugin changes your command
- `plugin.star_tty.prompt_delay=10`—slower `*tty` prompt delay
- `quota.bytes=10485760`—raise the per-host capture cap from the default 4 MiB to 10 MiB; `0` keeps every host's full output in memory

Full list of settings: [Reference → Configuration settings](../reference/config-settings.md).

## Step 3: Override on the command line

Any setting can be passed inline to a shell invocation:

```bash
python -m radssh.shell --output_mode=ordered --socket.timeout=60 huey dewey louie
```

Command-line options override user and system settings—provided `user.settings` is configured (which is the default).

A `--setting` that matches no key prints a warning rather than being read by nothing, and names the closest real setting when there is one: `--logglevel=DEBUG` suggests `--loglevel=DEBUG`. For the command-line help itself, run `python -m radssh.shell --help` (or `horseradssh --help`).

## Disable user settings (system-admin mode)

Set `user.settings=` to a blank value in `/etc/radssh_config`. RadSSH then ignores the config file for the user entirely and ignores command-line settings.

## Validate

`python -m radssh.config` prints the built-in default template—useful when creating a settings file, but it doesn't show what a session loaded. `python -m radssh.setup --list` shows each setting's value in force and its source. To see the merged result of all four layers, start a session with a raised loglevel:

```bash
python -m radssh.shell --loglevel=INFO huey dewey louie
```

The settings block the shell prints at startup is the effective configuration. Add `--show_altered_commands=on` to also see each command a plugin changes.
