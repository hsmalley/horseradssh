# Design principles

RadSSH is built on five principles. They explain why the shell behaves the way it does, even when the behavior feels odd.

## Simple

Simple to install, simple to use, simple to understand. No complex configuration files, no build trees. If you can run `ssh` once, you can run RadSSH.

## Powerful

Parallel execution across a cluster. RadSSH is not a single-host tool with a `for` loop — it is designed for a single command to fan out to hundreds of hosts with bounded concurrency and consolidated output.

## Resilient

No operational environment is perfect. RadSSH continues to operate when connections fail. A session with 50 live hosts out of 100 is still a session; per-host failures are reported, not fatal. `*auth` re-attempts authentication for unreachable hosts.

## Flexible

No two operational environments are the same. Plugins, the AuthFile, `force_tty`, output modes, and OpenSSH config support are all ways to tailor RadSSH to your environment.

## Extensible

As powerful as the core, customization is where the power lies. The plugin system and the `Cluster` API are the extension points.

| Extension                        | Mechanism                                                                                                                      |
| -------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| New StarCommand                  | Plugin with `star_commands` dict                                                                                               |
| Custom host lookup               | Plugin with a `lookup` function                                                                                                |
| Custom output formatter          | Plugin whose `shell.console` value names a formatter function `(tag, text)` (see the formatter selection in `radssh/shell.py`) |
| Custom behavior around the shell | Plugin with `command_listener`                                                                                                 |

The mechanics of each extension point are in [Explanation → Plugin architecture](plugin-architecture.md); the step-by-step recipe is in [How-to → Write a plugin](../how-to/write-a-plugin.md).

## What these principles do not mean

- RadSSH is not a real shell. State does not persist between commands (the `*cd` plugin provides its own session-level working directory), there is no tty by default, and there is no persistent environment. It is a command dispatcher with a shell-like interface.
- RadSSH is not a cluster manager. It is a parallel command runner with a session state, nothing more.
- RadSSH is not a CI tool. It is for interactive operations and scripts.

How the pieces are laid out to deliver these principles is in [Explanation → Architecture](architecture.md).
