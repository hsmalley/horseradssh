# Runbook format

Reference for the format of a RadSSH runbook: a declarative YAML step list (decision D9). A runbook describes a multi-step remediation procedure that RadSSH executes independently on each target host, with per-step status and resume.

Status: proposed schema, version `1`, kept as written. Not yet implemented; the executor is wish-listed (step 3 demoted 2026-12-04, see [03-features-remediation-and-agents.md](03-features-remediation-and-agents.md)) and ships from there when picked up.

## File

- Extension: `.runbook.yaml` (`.yml` accepted).
- Encoding: UTF-8.
- One document per file. Multi-document YAML (`---` separators) isn't supported.
- Unknown fields at any level are a validation error. A typo must fail loudly, not be ignored.

## Document

| Field         | Required | Type    | Meaning                                             |
| ------------- | -------- | ------- | --------------------------------------------------- |
| `name`        | yes      | string  | Runbook identity: used in results and state files.  |
| `version`     | no       | integer | Schema version. Defaults to `1`.                    |
| `description` | no       | string  | Free text shown before execution.                   |
| `defaults`    | no       | map     | Default step settings; each step may override them. |
| `steps`       | yes      | list    | Ordered steps. Must contain at least one step.      |

`defaults` accepts every step-level setting except `name` and `run`.

## Step

| Field                    | Required | Type    | Default   | Meaning                                                                             |
| ------------------------ | -------- | ------- | --------- | ----------------------------------------------------------------------------------- |
| `name`                   | yes      | string  | —         | Identity within the runbook; used in status output and state files. Must be unique. |
| `run`                    | yes      | string  | —         | Shell command line executed on the host.                                            |
| `when`                   | no       | enum    | `always`  | Condition for executing this step: `always`, `previous_ok`, `previous_failed`.      |
| `expect_rc`              | no       | integer | `0`       | Exit code that marks the step `ok`.                                                 |
| `expect_output_contains` | no       | string  | —         | Literal substring that must appear in combined output.                              |
| `expect_output_matches`  | no       | string  | —         | Regular expression that must match combined output.                                 |
| `timeout`                | no       | number  | `60`      | Seconds before the step is marked `failed` with status reason `timeout`.            |
| `shell`                  | no       | string  | `/bin/sh` | Shell used to interpret `run`.                                                      |

Example:

```yaml
name: fix-nfs-mounts
version: 1
description: Remount /data when it has fallen out of the mount table.
defaults:
  timeout: 30
steps:
  - name: check mount
    run: mountpoint -q /data
    expect_rc: 0
  - name: remount
    run: mount -a
    when: previous_failed
    expect_rc: 0
  - name: verify
    run: df -h /data
    expect_output_contains: /data
```

## Condition semantics

`when` evaluates against the outcome of the immediately preceding step, per host:

| Value             | Runs when                                          |
| ----------------- | -------------------------------------------------- |
| `always`          | Always, subject to the failure rule below.         |
| `previous_ok`     | The preceding step finished `ok` on this host.     |
| `previous_failed` | The preceding step finished `failed` on this host. |

If the preceding step was skipped, the step is also skipped. **Opinion, design constraint:** v1 has no expression language. Branching is limited to these three values; put a step that needs richer logic in the `run` command itself.

## Execution semantics

- Steps execute in file order. Each host runs the runbook independently; hosts never synchronize with each other.
- The default rule for failures: a `failed` step stops that host's remaining steps. Other hosts continue unaffected.
- `expect_output_contains` and `expect_output_matches`, when both are present, must both hold.
- Output is combined stdout and stderr, consistent with how the shell presents command results today.

### Step status

| Status        | Meaning                                                            |
| ------------- | ------------------------------------------------------------------ |
| `ok`          | Ran, and all expectations held.                                    |
| `failed`      | Ran, and an expectation failed, or the step timed out.             |
| `skipped`     | didn't run: `when` was false, or a prior step on this host failed. |
| `unreachable` | The host connection failed before the step could start.            |

A run's result is the final status per `(host, step)` pair plus an aggregate per host: `ok` if every executed step is `ok`, `failed` if any step failed, `incomplete` if stopped early, `unreachable` if the connection never succeeded.

## Resume

Resume is what separates a runbook from a script fan-out: re-running skips steps already recorded as `ok` on each host.

- State is stored per run, keyed by runbook `name` and a hash of the normalized runbook document.
- A step is skipped on resume only when its recorded status is `ok`.
- If the document hash of the runbook differs from the recorded hash, the state is discarded and the runbook starts from step one on every host. Editing a runbook invalidates its progress; this is deliberate.
- `failed`, `skipped`, and `unreachable` entries re-run on resume.
- A `--fresh` execution ignores existing state. **Unknown:** the final CLI spelling isn't decided; the executor's design will settle it.

## Design basis

- Every step is a shell command, so a runbook executes on hosts without Python—the degraded-host requirement from [02-transport-evaluation.md](02-transport-evaluation.md) criterion 1.
- Per-step records are plain data, so a future MCP front end (D8) reads the same results as the shell.
- The format is intentionally not Turing complete: no loops, no expressions, no code execution beyond the `run` command lines.

## Verification

A runbook whose steps are all expectations is a valid verification suite: command-level checks need nothing beyond this schema. Checks that need parsed state—package versions, file modes, socket listeners—belong in the separate verification lane (D10, [03-features-remediation-and-agents.md](03-features-remediation-and-agents.md)), not in a schema extension. Every step in this format stays a shell command; that property is load-bearing for degraded hosts.

## Open items

- Settle the CLI spelling for forced fresh execution (`--fresh` is provisional).
- Whether `put` (file push) is a step type in v2, or stays a separate `*push` feature. **Opinion for now:** keep push out of v1 runbooks; the `*push` feature ships first and its result model may shape a later step type.
