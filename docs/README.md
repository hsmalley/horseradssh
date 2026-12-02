# HorseradSSH documentation

HorseradSSH is a parallel SSH command runner (the import package is `radssh`). It connects to clusters of hosts over SSH, authenticates the current user, and runs each command line in parallel on every live host. It ships with a loadable plugin system and a Python API.

This documentation is organized with the [Diátaxis](https://diataxis.fr/) framework: the four kinds of documentation you can use independently, so you can stop hunting for "the doc that explains X".

| Page                                            | Diátaxis quadrant                                               | Choose it when…                                                                                    |
| ----------------------------------------------- | --------------------------------------------------------------- | -------------------------------------------------------------------------------------------------- |
| [Tutorials](tutorials/getting-started.md)       | Tutorials                                                       | You are learning RadSSH for the first time, and want a guided, hands-on path to a working session. |
| [How-to guides](how-to/)                        | How-to guides                                                   | You know RadSSH well enough to know what you want done, and need the recipe.                       |
| [Reference](reference/)                         | Reference                                                       | You need facts: a command, a setting, a signature, the exact file format.                          |
| [Explanation](explanation/)                     | Explanation                                                     | You want to understand why things are designed a certain way, or how the parts fit together.       |
| [Audit](audit.md)                               | Audit: defects with evidence, and the uv-first remediation plan | You want the repo health check: findings, backlog, and what's stale.                               |
| [Planning](planning/00-vision-and-decisions.md) | Planning: vision, decisions, and the phased roadmap             | You want to know what is planned, why, and what is decided versus open.                            |

## Quick orientation

- **Never used RadSSH?** Start with the [getting started tutorial](tutorials/getting-started.md).
- **Need to fix something specific?** Jump to [how-to guides](how-to/).
- **Need exact facts?** Use the [reference](reference/) — commands, settings, formats, API signatures.
- **Need to understand why?** Read [explanation](explanation/) — architecture, precedence, host keys, plugin model.

## Ground rules used by this documentation

The Microsoft style guide is applied throughout:

- Use the active voice and the second person ("you", "run", "set"). Avoid passive constructions.
- Use sentence-case headings.
- Refer to UI elements in _italics_ and code in `backticks`.
- Use plain English. Avoid unexplained jargon.
- Keep steps in numbered order; state one action per step.
- Name the product **HorseradSSH** in titles and first mentions; **RadSSH** is the accepted short form in body text (kept for continuity with the upstream project this forked from); `radssh` is the import package, the module namespace (`python -m radssh.shell`), and the settings-file family (`~/.radssh_config`). Never rename those code identifiers.
- Keep consistent terminology: **host** = remote machine, **cluster** = the set of hosts in one session, **session** = one `radssh.shell` invocation, **StarCommand** (`*`) = an in-session meta-command.

## Legacy material: the Sphinx tree (removed)

The legacy Sphinx tree was removed in the HorseradSSH fork. The Markdown under
`docs/tutorials/`, `docs/how-to/`, `docs/reference/`, and `docs/explanation/`
is the primary source of truth.
