# Security policy

## Report a vulnerability

Don't open a public issue for security vulnerabilities. Use GitHub's
private vulnerability reporting instead:

<https://github.com/hsmalley/horseradssh/security/advisories/new>

Include what you can:

- The affected file, component, and version.
- A description of the issue and its impact.
- Steps to reproduce or a proof of concept.
- Any known workarounds.

Confirmed issues ship as a GitHub Security Advisory with a patch release.
Credit goes to the reporter unless you ask to stay anonymous.

## Scope

HorseradSSH is a fork of [radssh](https://github.com/radssh/radssh).
Code inherited from upstream is in scope for releases of this fork.
When the bug exists upstream too, report it there as well so other radssh
users benefit. This repository coordinates fixes for the code it
ships.

## Supported versions

Security fixes land on the default branch and on the branch for the newest release
only.

| Version              | Supported            |
| -------------------- | -------------------- |
| 2.x (latest release) | Yes                  |
| 1.x and older        | No - report upstream |
