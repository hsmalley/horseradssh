# Vision and decisions

Planning record for the RadSSH modernization effort. Dated 2026-12-02. Claims are labeled **Verified** (reproduced or read in this checkout), **Inference** (reasoned from evidence), **Opinion** (a recommendation), **Unknown** (can't be established here).

The evidence base for the pre-fork state was the repository audit—every finding closed, the report retired (it remains in git history). This document doesn't repeat it.

## Vision

RadSSH stays a parallel shell—type a command, watch output arrive from many hosts—and gains three abilities:

1. Run at scale: dozens to thousands of hosts, on par with what Paramiko delivers today, pending measurement.
2. Run remediation: push scripts, run commands, and execute runbooks against healthy and unhealthy hosts.
3. Serve automation: expose the engine as a library and API that scripts can drive. An MCP server for agents is a wish-list item (D8), decided later.

Kubernetes access (node SSH and pod exec, targets discovered via `kubectl`) is a wish-list item, planned last.

## Decisions

| #   | Decision                                                                                                                                                                                                                                                                                                                 | Basis                                                                                                   | Status                  |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------- | ----------------------- |
| D1  | Keep the parallel shell as the product's center. No pivot to configuration management.                                                                                                                                                                                                                                   | Session answer 1                                                                                        | Decided                 |
| D2  | Python 2 removal is complete (1.3.0). The Python work is 3.14+ and Paramiko 4/5 compatibility, not a 2-to-3 port.                                                                                                                                                                                                        | Verified: `docs/explanation/migration-and-roadmap.md`; the pre-fork `imp` import and dead Paramiko API  | Decided                 |
| D3  | Fabric is out of scope.                                                                                                                                                                                                                                                                                                  | Opinion: a Paramiko wrapper duplicating RadSSH's existing fan-out; no speed gain. Session didn't object | Decided                 |
| D4  | Replacing Paramiko is permitted, but only behind a transport interface, after a measured baseline.                                                                                                                                                                                                                       | Session answer 4, plus the blast-radius argument below                                                  | Decided with conditions |
| D5  | Mitogen is a candidate execution back end, not a mandatory transport. Dumb SSH command execution remains the base layer; Paramiko is the fallback back end.                                                                                                                                                              | Verified: Mitogen needs Python on target; session answers 1 and 5; fallback confirmed in session        | Decided                 |
| D5a | Paramiko-as-fallback for the two-back-end design is confirmed.                                                                                                                                                                                                                                                           | Session: "using paramiko as a fallback is a good idea"                                                  | Decided                 |
| D6  | Kubernetes uses `kubectl` as the discovery and (where applicable) exec mechanism. Secondary priority.                                                                                                                                                                                                                    | Session answers 7-8                                                                                     | Decided, deferred       |
| D8  | The MCP server is a wish-list item, not part of the initial delivery. Packaging and tool surface are decided later.                                                                                                                                                                                                      | Session: "put mcp as a wish list item"                                                                  | Decided, deferred       |
| D9  | Runbook format is a declarative YAML step list, schema version 1.                                                                                                                                                                                                                                                        | Session: "YAML step list looks good for a runbook"; schema in 05-runbook-format.md                      | Decided                 |
| D10 | Verification is a Phase 3 feature: a testinfra-based `*verify` lane, evaluated after the runbook executor has shipped. Testinfra is an optional extra, never a core dependency, because upstream declares itself not actively maintained. It stays out of the runbook schema—every runbook step remains a shell command. | Session: "let's do phase 3 for it"; testinfra README maintenance notice; schema overlap in 05           | Decided                 |
| D7  | The engine is built as a library first; the shell is the front end over it, with MCP as another front end (D8).                                                                                                                                                                                                          | Inference: required for answer 3 (agent hook-in) to be clean rather than a terminal scrape              | Proposed                |

## Paramiko replacement impact

Verified by file reading. Every one of these is Paramiko-shaped and must be reworked or revalidated if the transport changes:

- `radssh/authmgr.py`—key loading, agent, user keys
- `radssh/known_hosts.py`—host-key policy (pre-fork key-type gap: only `ssh-rsa`, `ssh-dss`, and `nistp256` parsed)
- `radssh/plugins/jumpbox.py`—proxy connections
- `radssh/plugins/sftp.py`—file transfer
- `radssh/plugins/star_tty.py`—interactive pty sessions
- `radssh/keepalive.py`—transport keepalive
- `radssh/pkcs.py`—key crypto layer (pre-fork import abort on stock OpenSSH-format keys)

**Inference:** a direct swap rewrites most of the package. The transport interface in [02-transport-evaluation.md](02-transport-evaluation.md) exists to make the swap incremental.

## Open questions

| #   | Question                                                                                                                                                                                                                                                                                                                                                                                                            | Blocks                  |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------- |
| Q1  | ~~what's the measured host-count and connection-time ceiling of the current Paramiko path?~~ Answered: no ceiling below N=1000 on loopback (2.78 s connect, 0.67 s fan-out, zero failures); see [baseline.md](baseline.md). Real-network run closed 2026-12-04 on operator testing only—running well in the operator's environment, no measurements recorded (Inference: operator report, not a measured baseline). | D4, transport selection |
| Q2  | ~~Runbook format~~—decided: YAML step list (D9), schema in [05-runbook-format.md](05-runbook-format.md).                                                                                                                                                                                                                                                                                                            | Closed                  |
| Q3  | Does the MCP server ship in-tree or as a separate package? Deferred with D8.                                                                                                                                                                                                                                                                                                                                        | Nothing                 |
| Q4  | ~~Target Python baseline for the Mitogen back end~~ Answered 2026-12-04: Python 3.6 (operator's fleet; inside Mitogen's supported child range of 3.6 onward).                                                                                                                                                                                                                                                       | 02, spike scope         |

## Documents

- [01-modernization.md](01-modernization.md)—make it run, prove it runs, publish the truth
- [02-transport-evaluation.md](02-transport-evaluation.md)—Paramiko, Mitogen, asyncssh: measure, then choose
- [03-features-remediation-and-agents.md](03-features-remediation-and-agents.md)—scripts, commands, runbooks (MCP deferred per D8)
- [04-kubernetes.md](04-kubernetes.md)—wish list: `kubectl` discovery, node SSH, pod exec
- [05-runbook-format.md](05-runbook-format.md)—runbook YAML schema and execution semantics (D9)
