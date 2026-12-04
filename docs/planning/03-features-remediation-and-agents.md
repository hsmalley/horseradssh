# Remediation features

Status: steps 1-2 shipped (`radssh.results.HostResult`; `*push`, delivered by enhancing the existing `sftp` plugin); step 3 (runbooks) and the steps behind it are **wish-listed as of 2026-12-04**—the operator demoted remediation to nice-to-have. The product is an interactive shell for people working on clusters (D1), and shell work takes the sequence ahead of this document.

Phase 3 feature plan, derived from session answer 3: run and push scripts, run commands, and run runbooks—while staying a parallel shell (D1). The MCP server from that same answer is deferred to the wish list (D8); this document records its shape but doesn't plan it.

## Architecture: One engine, one front end for now

**Opinion, structural recommendation:** build the engine as a library with a documented API, and let front ends—the interactive shell today, an MCP server later (D8)—call it. The alternative—an MCP server parsing terminal output—can't report structured results and would break on every console change. The engine-first call stands regardless of when MCP ships: scripts and runbooks need the same structured access the deferred MCP server would want.

```text
            +------------------+
            |  engine (library) |
            |  connect / exec / |
            |  stream / collect |
            +------------------+
                     |
            +------------------+
            | shell front end  |
            | (current UX)     |
            +------------------+
```

The engine API already half-exists: `Cluster`, `Dispatcher`, `CommandResult`, `JobSummary` in `radssh/ssh.py` and `radssh/dispatcher.py` are the seed. **Verified:** the pre-fork defects here—`Cluster()` couldn't be constructed without an `auth` argument, and the dispatcher raised `StopIteration` from a generator—are fixed in the current tree, and the result model shipped as `radssh.results.HostResult` (documented in the API reference).

## Feature slices

### 1. Command execution (exists; harden)

Fan-out of one command with streamed, per-host labeled output. Work here is the scale baseline and Phase 0/1 fixes—see [01-modernization.md](01-modernization.md). No new design.

### 2. Script push and run

Push a local script to N hosts, execute it, collect exit status and output, optionally remove it.

Design points:

- Reuse the transport `put()` seam from [02](02-transport-evaluation.md); the back end decides SFTP vs Mitogen file transfer vs `kubectl cp` later.
- Results need a first-class record: host, script hash, start/end, exit code, output paths. Today results live in the console; agents and runbooks need them as data.
- **Inference:** a `*push` plugin follows the existing `radssh.plugins` pattern; the collection/report format is the real design decision.
- **Shipped:** on the existing `sftp` plugin rather than as a new plugin—`*run` already pushed and executed scripts, so a second command would have duplicated it. The delta was the record and report (one `HostResult` per target: put-skips become `unreachable`, and a failed put outranks the exec outcome so a stale copy never masks a script that never arrived), the sha256 header, session-log output, and cleanup by default unless you pass `--keep`. `*push` is the primary name; `*run` remains as an alias.

### 3. Runbooks

A runbook is a multi-step remediation procedure executed across many hosts. The **format** is its on-disk representation, and it decides three things: per-step per-host status (a fan-out script yields only one exit code per host), branching on step results, and resume (a re-run skips steps already passed on each host). Resume is what separates a runbook from re-running a script.

**Unknown (Q2):** the format is undecided. Options:

| Format                          | For                                                              | Against                                                                                                                                                |
| ------------------------------- | ---------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Shell script, steps = lines     | Zero new concepts; works on degraded hosts                       | Weak per-step status; hard to branch on results                                                                                                        |
| Declarative YAML/JSON step list | Structured per-step results; agent-friendly; maps to Mitogen RPC | New parser, new failure modes                                                                                                                          |
| Python callables                | Max power; Mitogen-native                                        | Runs agent- or operator-supplied code; eval-class risk (the pre-fork `eval()` on the VCR vars file—now `ast.literal_eval`—shows the risk is real here) |

**Decided (Q2, D9):** declarative YAML step list, where each step is a shell command. Schema and execution semantics are specified in [05-runbook-format.md](05-runbook-format.md). The rationale: every step stays a dumb command, so runbooks run on degraded hosts with no Python; the file is readable by an operator and, later, by an agent; and a Mitogen back end can accelerate the same steps without changing the format.

For the record, the rejected alternatives were a shell script (steps as lines: no per-step status, no resume) and Python callables (runs code from a file—the same risk class as the pre-fork `eval()` problem, now fixed).

Runbook execution semantics:

- Per-step, per-host status: `ok`, `failed`, `skipped`, `unreachable`.
- Stop-host-on-failure, continue-other-hosts by default.
- Resumable: record completed steps so a re-run skips them. This is what separates a runbook from a script fan-out.

### 4. MCP server—deferred (D8)

Wish-list item. Not planned for initial delivery; the tool surface below is a sketch for a later decision, not a commitment.

Sketch:

**Unknown (Q3):** in-tree vs separate package.

Proposed tool surface (small; agents compose them):

| Tool           | Maps to                                                    |
| -------------- | ---------------------------------------------------------- |
| `list_targets` | cluster/inventory state (`*add`, genders plugin)           |
| `run_command`  | engine `exec` fan-out, returns structured per-host results |
| `push_script`  | feature 2                                                  |
| `run_runbook`  | feature 3                                                  |
| `get_results`  | result store, by run id                                    |

Constraints:

- **Streaming:** MCP responses are request/response; the engine's streaming API needs a buffered "collect then return" mode for agents, while the shell keeps live streaming.
- **Safety:** an agent can fan out commands to every connected host. Requires explicit target scoping (agents get a subset by default) and a dry-run mode. **Opinion:** an MCP server with unrestricted fan out is a footgun; scope is a requirement whenever this ships (D8), not a hardening follow-up.
- Sync-over-async: the engine is likely to become asyncio-based if asyncssh lands; MCP handlers must not block the event loop.

### 5. Verification lane (Phase 3, D10)

Test nodes against an expected state: packages installed, services running and enabled, file permissions, listening sockets, sysctl values. Command-level checks are already expressible as runbook steps with `expect_*` (see [05-runbook-format.md](05-runbook-format.md)); this lane exists for checks where shell output matching is too weak—distro-aware parsing of package versions or file modes by hand for every check doesn't scale.

Design points:

- **Approach:** pytest-testinfra suites run against the current cluster targets, via a `*verify` plugin. Testinfra assertions run locally on the control node; only commands run on the target, so the degraded-host requirement (shell, not Python) still holds.
- **Timing:** evaluate only after the runbook executor has shipped, and adopt only if YAML `expect_*` checks prove too limiting in practice.
- **Optional extra, never core.** **Verified:** the testinfra README states the project is `currently not actively maintained`. If it disappears, the check suites remain plain pytest and portable.
- **Connection duplication:** testinfra builds its own connections from hostspecs; it doesn't reuse the engine's existing connections. **Unknown:** whether its back end accepts a pre-existing transport—the public API is hostspec-only, so assume no. Paying a second handshake per verify run is acceptable but must be measured at N hosts (method: Phase 2.4 baseline, [01](01-modernization.md)).
- **Scale path:** pytest-xdist (`pytest -n`), not the engine dispatcher—a second concurrency model to tune.
- **Rejected placement:** steps from testinfra inside the runbook schema. That would couple the format to a maintenance-mode dependency and break the every-step-is-a-shell-command property.

## Sequencing

1. Engine API hardening: **done**—the result model shipped as `radssh.results.HostResult`, after the finding 19 (`Cluster()` defaults) and finding 20 (dispatcher `StopIteration`) fixes.
2. Script push (`*push`): **done**—shipped on the existing `sftp` plugin (`*run` kept as an alias), exercising `Cluster.sftp()` (today's `put()` path) and the result model.
3. Runbook executor implementing [05-runbook-format.md](05-runbook-format.md), with resumable state.
4. Verification lane (Phase 3, D10)—gated on step 3 shipping and evidence that `expect_*` checks are too limiting.

Each slice ships independently; the shell gains features even without MCP.

- Deferred: MCP server on the stable engine API, with target scoping (D8)—decided later.

## Dependencies

- Phase 0/1 ([01](01-modernization.md)) complete—plugins must load before new ones exist.
- Transport interface ([02](02-transport-evaluation.md)) defined, even if only Paramiko implements it, so `put()` has a home.
- Decisions needed: none in the critical path. Q3 is deferred with D8; the runbook schema is decided (D9) with two minor open items recorded in [05-runbook-format.md](05-runbook-format.md).
