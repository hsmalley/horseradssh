# Transport evaluation

Status: decided in principle — the two-backend recommendation below stands, conditional on the one-week spike, which has **not** been run. Q1 (baseline) is answered; see [baseline.md](baseline.md).

Decides D4 and D5: what carries commands to hosts, and whether Paramiko is replaced. Nothing here is approved until the Phase 2.4 baseline from [01-modernization.md](01-modernization.md) exists.

## The interface comes first

**Opinion, and the load-bearing recommendation of this document:** do not choose a transport by rewriting. Define the seam, keep Paramiko behind it, then swap implementations underneath.

```python
class Transport(Protocol):
    def connect(self, target: Target, auth: AuthProfile) -> Connection: ...
    def close(self, conn: Connection) -> None: ...


class Connection(Protocol):
    def exec(self, command: str, timeout: float | None) -> AsyncIterator[OutputChunk]: ...
    def put(self, local: Path, remote: Path) -> None: ...  # sftp/push
    def interactive(self) -> PtySession: ...  # *tty
    def is_alive(self) -> bool: ...
```

Requirements derived from the existing code, so no feature loses its back end:

| Consumer                   | Connection capability it needs                     |
| -------------------------- | -------------------------------------------------- |
| shell fan-out, dispatcher  | `exec` with streamed stdout/stderr and exit status |
| `*tty` plugin              | `interactive` pty session                          |
| `sftp` plugin, script push | `put` (and likely `get`)                           |
| `jumpbox` plugin           | chained connect (`connect(..., via=conn)`)         |
| `keepalive.py`             | liveness, or transport-owned keepalive             |
| `known_hosts.py` policy    | host-key verify hook at `connect` time             |

**Inference:** every row in this table is currently Paramiko-shaped; the interface is what makes "we can replace Paramiko" (session answer 4) an incremental project instead of a rewrite of `authmgr`, `known_hosts`, `jumpbox`, `sftp`, `star_tty`, `keepalive`, and `pkcs`.

## Options

| Option                           | What it is                                                                                    | For                                                                                                                                                                            | Against                                                                                                                                                                                                                                                                                                                                         |
| -------------------------------- | --------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Paramiko (status quo, completed) | In-process SSH library, one transport per host                                                | Full control of auth, host keys, pty; no target requirements beyond `sshd`                                                                                                     | No connection multiplexing; thread-per-connection; the pre-fork private-attribute coupling and host-key parser gap showed version fragility                                                                                                                                                                                                     |
| **Mitogen**                      | Spawns OpenSSH `ssh` (or `kubectl`, `docker`, …), bootstraps a Python interpreter, RPCs to it | Persistent interpreters: many small steps cheap; runbooks; pre-built `kubectl`/`sudo`/`via` methods; **Verified:** actively maintained (0.3.55, Nov 2025, Python 3.15 support) | **Verified:** needs working Python + shell on target — fails on the brokenest hosts; different transport stack (OpenSSH binary, not Paramiko), so host keys, agent, `~/.ssh/config` behavior differ from today; connection pool defaults to 32 threads (`MITOGEN_POOL_SIZE`); PTY-per-connection modes are warned against at high target counts |
| asyncssh                         | asyncio-native SSH client                                                                     | Thousands of connections in one event loop; matches a future asyncio dispatcher                                                                                                | Another full reimplementation of auth/host-key/pty behavior; async rewrite touches `dispatcher.py`, `console.py`, `shell.py`                                                                                                                                                                                                                    |
| Fabric                           | Paramiko wrapper, thread-pool parallel groups                                                 | Familiar task API                                                                                                                                                              | **Decided out (D3):** duplicates existing fan-out, no performance gain                                                                                                                                                                                                                                                                          |

## Decision criteria

Weighted by the session answers (1: keep parallel shell; 2: dozens to thousands; 3: scripts, commands, runbooks, agents; 5: expect Python on target, Mitogen good for broken systems):

1. **Degraded-host survival.** A node with a full disk, no Python, or a wedged service must still accept a dumb command over SSH. This is non-negotiable for the base layer (D5).
2. **Scale parity.** Measured against the Phase 2.4 baseline, not asserted.
3. **Interactive parity.** `*tty` and streamed shell output must work exactly as today.
4. **Remediation efficiency.** Runbooks are many short steps; this is where Mitogen's persistent-interpreter model should win.
5. **Operational cost.** New failure modes: `ssh` binary present? Python version on target? Pool sizing at N=1000?

## Recommendation

**Opinion, conditional on the spike:** a two-backend design.

- **Base backend — Paramiko (or asyncssh if the baseline shows a ceiling).** Carries the parallel shell, `*tty`, degraded-host diagnosis. Requires only `sshd`.
- **Optional backend — Mitogen.** Carries runbooks and multi-step remediation where per-step cost dominates. Skipped automatically when the target lacks Python, with the runbook falling back to shell-command execution per host.

This honors answer 5 without betting the shell on a bootstrap that cannot start on a broken node.

## Spike (time-boxed: one week)

Exit criteria — record numbers, then decide:

1. Connect to N hosts (10, 100, 500, 1000) via each candidate; compare against `docs/planning/baseline.md`.
2. Run one short command fan-out on each; compare completion-time distributions.
3. Run a scripted 10-step remediation on each; compare total wall time. **Hypothesis (Inference):** Mitogen wins here and the margin grows with step count.
4. Attempt bootstrap against a deliberately degraded target (no Python in PATH, `read-only /tmp`, full disk); record which backends still execute a command.
5. Verify host-key and agent behavior against a real `known_hosts` and `ssh-agent`, since Mitogen's OpenSSH-binary path handles these differently from Paramiko.

Kill criteria: if Mitogen shows no material win at step 3, or fails degraded targets at step 4 in ways the fallback cannot cover, ship Paramiko-only and keep the interface for later.

## Open dependencies

- Q1 (baseline) blocks the spike.
- Q4 (target Python floor) sets spike test fixtures.
- Phase 1.3 (single package layout) should land before backend code is added, so plugins import one path.
