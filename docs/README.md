# HorseradSSH documentation

HorseradSSH is a parallel SSH command runner (the import package is `radssh`). It connects to clusters of hosts over SSH, authenticates the current user, and runs each command line in parallel on every live host. It ships with a loadable plugin system and a Python API.

This documentation is organized with the [Diátaxis](https://diataxis.fr/) framework: the four kinds of documentation you can use independently, so you can stop hunting for "the doc that explains X."

| Page                                                                        | Diátaxis quadrant                                   | Choose it when…                                                                                    |
| --------------------------------------------------------------------------- | --------------------------------------------------- | -------------------------------------------------------------------------------------------------- |
| [Tutorials](tutorials/getting-started.md)                                   | Tutorials                                           | You are learning RadSSH for the first time, and want a guided, hands-on path to a working session. |
| [How-to guides](how-to/install.md)                                          | How-to guides                                       | You know RadSSH well enough to know what you want done, and need the recipe.                       |
| [Reference](reference/faq.md)                                               | Reference                                           | You need facts: a command, a setting, a signature, the exact file format.                          |
| [Explanation](explanation/architecture.md)                                  | Explanation                                         | You want to understand why things are designed a certain way, or how the parts fit together.       |
| [Planning](https://github.com/hsmalley/horseradssh/tree/main/docs/planning) | Planning: vision, decisions, and the phased roadmap | You want to know what's planned, why, and what's decided versus open.                              |

## Quick orientation

- **Never used RadSSH?** Start with the [getting started tutorial](tutorials/getting-started.md).
- **Need to fix something specific?** Jump to [how-to guides](how-to/install.md).
- **Need exact facts?** Use the [reference](reference/faq.md)—commands, settings, formats, API signatures.
- **Need to understand why?** Read [explanation](explanation/architecture.md)—architecture, precedence, host keys, plugin model.

## Ground rules used by this documentation

The Microsoft style guide is applied throughout:

- Use the active voice and the second person ("you," "run," "set"). Avoid passive constructions.
- Use sentence-case headings.
- Refer to UI elements in _italics_ and code in `backticks`.
- Use plain English. Avoid unexplained jargon.
- Keep steps in numbered order; state one action per step.
- Name the product **HorseradSSH** in titles and first mentions; **RadSSH** is the accepted short form in body text. It stays that short form for continuity with the upstream project this forked from. `radssh` is the import package, the module namespace (`python -m radssh.shell`), and the settings-file family (`~/.radssh_config`). Never rename those code identifiers.
- Prefer contractions (_don't_, _you'll_) and the present tense: describe what the product does, not what it will do. Skip `above`/`below` cross-references—name the thing or use _the following_.
- Keep consistent terminology: **host** = remote machine, **cluster** = the set of hosts in one session, **session** = one `radssh.shell` invocation, **StarCommand** (`*`) = an in-session meta-command. Also keep **plugin**, **known_hosts**, **key type**, and **virtual environment**—no synonyms.
- Avoid filler and Latin: no `simply`, `easily`, `just`, `obviously`, `of course`, `in order to`, `leverage`, or `utilize` (use `use`). Write `for example`, `that is`, `versus`, `etc.`, not `e.g.`, `i.e.`, `vs.` Use the serial comma.
- Use instruction verbs: _Run_ not _Execute_; _Enter_ not _Type_; _Install_ not _Get_.
- Write placeholders in angle brackets (`<host>`, `<venv>`) and say what they mean. Put the literal command in a fenced block with a language label, not in prose.
- Use normative keywords only with their normative meaning: _must_ (requirement), _may_ (permission), _should_ (recommendation), _can_ (possibility).
- Spell out one through nine in prose; use numerals for versions, counts, and measurements.
- Label uncertainty where a reader would otherwise guess: **Verified**, **Inference**, **Opinion**, **Unknown**. Never present an inference as a verified fact.

The checkable parts of that guide run as a linter on every commit. `.vale.ini` wires [Vale](https://vale.sh) to established styles: [Microsoft](https://github.com/vale-cli/Microsoft) for voice, [Diataxis](https://github.com/jdkato/diataxis) for each quadrant's kind—a how-to guide that teaches, a tutorial that explains. [Changelog](https://github.com/jdkato/changelog) checks the Keep a Changelog format behind `CHANGELOG.md`, and [Prompts](https://github.com/jdkato/prompts) checks the instruction file `AGENTS.md`. [A11y](https://github.com/jdkato/a11y) guards the Web Content Accessibility Guidelines (WCAG) text rules—alt text, link text, heading order—so a regression surfaces at review instead of shipping. `make lint` runs it (only error-level alerts block; warnings and suggestions are advisory), and `vale docs/ README.md CHANGELOG.md` prints the full report.

[PlainLanguage](https://github.com/vale-cli/PlainLanguage) runs last as the fallback for the plain-language checks no other style makes: noun stacks, jargon, simple words. Every rule it ships is suggestion- or warning-tier, so it can never block a commit. The rules that would double-report a style already in the list are off, and so is the one that rejects FAQ pages—`docs/reference/faq.md` is a deliberate, indexed page. Each reason is in `.vale.ini`.

Domain terms the spell checker must accept live in `styles/config/vocabularies/RadSSH/accept.txt`. The filler this page bans lives beside it in `reject.txt`, where Vale reports every occurrence as an error—that rule gates `make lint` too. Deviations from the guide need a stated reason in `.vale.ini`.

## Legacy material: The Sphinx tree (removed)

The legacy Sphinx tree was removed in the HorseradSSH fork. The Markdown under
`docs/tutorials/`, `docs/how-to/`, `docs/reference/`, and `docs/explanation/`
is the primary source of truth.
