# Mitogen back-end spike

Recorded 2026-12-07. This executes the spike scoped in
[02-transport-evaluation.md](02-transport-evaluation.md) for the candidate
back end (D5 in [00-vision-and-decisions.md](00-vision-and-decisions.md)).
The comparison baseline is [the Paramiko scale baseline](baseline.md).

Mitogen is an optional extra only: `pip install .[mitogen]`, never a core
dependency. The base layer must run against hosts with no Python at all.

## Scope of this round

Three of the five exit criteria in [02](02-transport-evaluation.md) run
here, through `benchmarks/mitogen_spike.py` plus the Paramiko
`benchmarks/scale_baseline.py` against the same fleet:

- **Phase A—streaming gate (precondition for everything else):** output
  must arrive incrementally while the command still runs, with stdout and
  stderr kept separate, and byte-exact.
- **Phase B—criteria 1-2:** connect to N hosts and fan one short command
  out, measured beside the Paramiko baseline.
- **Criterion 4—degraded target:** bootstrap against a host with no
  Python, and confirm the base layer still executes there.

Still open: criterion 3 (10-step remediation wall time, the hypothesis that
Mitogen wins and the margin grows with step count), criterion 5 (host-key
and `ssh-agent` behavior on the OpenSSH-binary path).

## Phase A—streaming gate: Pass

One host, `WITH_PYTHON=1` fleet, two probes over a Mitogen sender channel.

| Probe | Wall (seconds) | Chunks | First chunk (seconds) | Last chunk (seconds) | stdout  | stderr |
| ----- | -------------- | ------ | --------------------- | -------------------- | ------- | ------ |
| paced | 5.053          | 6      | 0.049                 | 5.053                | 35 B    | 5 B    |
| bulk  | 0.061          | 1294   | 0.002                 | 0.061                | 1988895 | 0 B    |

- **Verified fact:** the paced probe's five ticks arrived at 1.001 / 1.001 /
  1.001 / 1.000 / 1.001 second intervals—output isn't buffered until exit.
- **Verified fact:** the closing `stderr` line arrived as a separate stream
  (5 B on stderr, 35 B on stdout).
- **Verified fact:** the bulk probe's 1988895 B received equals the byte
  count the target reports having sent, and both probes returned rc 0.

All four gate conditions pass. `mode=stream`, `gate.pass=true` in the JSON.

## Phase B—connect and fan-out

Same fleet, same keys, same loopback shape as the Paramiko baseline: one
container, N listeners on 127.0.0.1:22000-22999, 32 connect workers (the
default Mitogen connection pool width), one `hostname` per host.

| N    | Connect wall (seconds) | `hostname` fan-out (seconds) | Connected | Peak threads | Peak fds | Peak RSS (MB) |
| ---- | ---------------------- | ---------------------------- | --------- | ------------ | -------- | ------------- |
| 10   | 0.314                  | 0.047                        | 10/10     | 14           | 47       | 58            |
| 100  | 1.354                  | 0.136                        | 100/100   | 36           | 271      | 60            |
| 500  | 5.193                  | 0.645                        | 500/500   | 36           | 1071     | 66            |
| 1000 | 10.886                 | 1.262                        | 1000/1000 | 36           | 2071     | 73            |

**Verified fact:** no connection failures, no command failures, and no
error classes at any N up to 1000 after the harness fix below.

### Against the Paramiko baseline

From [baseline.md](baseline.md) (2026-12-04 re-run, same host and fleet):

- **Connect is ~3.5-4x slower at every N** (10.886 s vs 2.765 s at N=1000).
  **Inference:** this is the per-host Python bootstrap, which Paramiko
  doesn't pay—it's the price of the persistent-interpreter model, not a
  transport difference.
- **One-shot fan-out is ~2x slower** (1.262 s vs 0.651 s at N=1000).
  Criterion 3 (a 10-step remediation, where a paid-off interpreter should
  win per step) is the untested half of this comparison and stays open.
- **Control-node threads stay flat at ~36** while Paramiko's
  thread-per-connection model reaches 1123 at N=1000. Mitogen's broker is a
  single event loop, so the control node doesn't scale its thread count
  with the fleet. Peak RSS is half (73 MB vs 149 MB at N=1000); peak fds
  are ~2x (2071 vs 1005), still far under this host's `RLIMIT_NOFILE`.

## Criterion 4—degraded target: The base layer holds

Built the default fleet image (no `WITH_PYTHON`; verified the target has no
`python3` in PATH) and ran both back ends against the identical
20-listener fleet:

- **Verified fact:** Mitogen connected 0/10, every attempt an `EofError`
  whose text is `sh: python3: not found`.
- **Verified fact:** the Paramiko base layer connected 10/10 and ran
  `hostname` on 10/10 (0.006 s fan-out) on the same hosts.

This is D5 behaving as decided: the candidate back end can't start on the
broken host and the dumb-SSH layer still works. Two design notes for the
future back end:

- **Inference:** the failure class alone is useless for the automatic
  fallback—`EofError` is generic. The detail carries `python3: not found`,
  but that wording comes from the target's shell (ash here; dash and bash
  word it differently), so matching on text is fragile. A pre-flight
  `command -v python3` before bootstrapping is the robust detector, with
  the recorded error kept for diagnostics.
- **Opinion:** the fallback must be per-host, not per-run—a mixed fleet
  (some hosts with Python, some without) should run the runbook natively on
  the degraded hosts and through the interpreter on the rest.

## Harness defect: The fleet PID ceiling capped Mitogen at ~727/1000

The first three N=1000 attempts returned 718-747 of 1000, reproducibly,
with `EofError` and `StreamError`. Diagnosis, all **verified facts**:

- Timing split sharply: every success landed in the first ~10 s, every
  failure after it—a ceiling, not random load.
- The ssh child's own stderr: `exec request failed on channel 0` and
  `kex_exchange_identification: read: Connection reset by peer`—sshd
  refusing work at the ceiling, not an authentication or network fault.
- A plain OpenSSH burst at the same 32-wide concurrency completed 1000/1000
  in 7.9 s, and 1000 `ssh -f -N` sessions held open in the background
  failed 0 times—the fleet itself sustains 1000 sessions.
- The container cgroup pinned at exactly **4024 = its `--pids-limit`** from
  ~7 s into every Mitogen run; no memory cap (`memory.max = max`) and no
  OOM kills.
- Measured session cost: a held OpenSSH session = 2 PIDs; a Mitogen session
  = **4.03 PIDs** (2 sshd plus the resident target interpreter). The
  `3*count+1024` limit was sized for the Paramiko model, so Mitogen hit it
  at `(4024 - 1000 listeners - leaked children) / 4 ≈ 727` hosts.

**Fix:** `benchmarks/sshd_fleet.sh` now sets `--pids-limit=5*count+1024`,
covering listeners plus either back end plus in-flight handshakes (host
`pid_max` is 4194304, so the limit is a safety net, not a budget). After
the fix, N=1000 connected 1000/1000.

## Target-side interpreter lifetime

- **Verified fact:** a clean run leaves no interpreter behind—a clean N=20
  run left the container at 0 `python3` processes beyond the listeners, so
  `broker.shutdown()` tears the target side down.
- **Verified fact:** runs killed without shutdown (SIGTERM to the master
  while contexts were open) left 79 orphaned `python3` processes behind,
  and each leaked child burns a PID on the target. On a real fleet an
  aborted control node means leaked interpreters until they're reaped.

## Reading the numbers (inference, labeled)

- **Inference:** Mitogen trades connect latency for control-node
  scalability. If the workload is one command per host per session,
  Paramiko wins on both axes measured here. The case for Mitogen rests on
  criterion 3—many short steps per host on an already-open context—which
  this round didn't run.
- **Inference:** the flat ~36-thread ceiling is the strongest signal so far
  for very large fleets, since the Paramiko baseline's 10000-host attempt
  was blocked by its thread count. Never measured with Mitogen above 1000.
- **Opinion:** the PID accounting is now the fleet harness's standing
  constraint, not Mitogen's. Any back end that keeps state on the target
  multiplies the target's process count, and the harness must size for it.

## Reproduce

```bash
WITH_PYTHON=1 ./benchmarks/sshd_fleet.sh up 1000
uv run python benchmarks/mitogen_spike.py --mode stream
uv run python benchmarks/mitogen_spike.py --mode fanout --counts 10 100 500 1000
./benchmarks/sshd_fleet.sh down

# Criterion 4: the default image ships no python3 on purpose.
./benchmarks/sshd_fleet.sh up 20
uv run python benchmarks/mitogen_spike.py --mode fanout --counts 10   # 0/10
uv run python benchmarks/scale_baseline.py --counts 10               # 10/10
./benchmarks/sshd_fleet.sh down
```

Timing lives in `benchmarks/`, never in `tests/`. Each N runs in its own
worker process so broker state never leaks between rows.

## Open (next)

1. Criterion 3: scripted 10-step remediation, Mitogen vs Paramiko, total
   wall time—the kill criterion for the whole spike.
2. Criterion 5: host-key and `ssh-agent` behavior against a real
   `known_hosts`, since Mitogen drives the OpenSSH binary rather than
   Paramiko's in-process transport.
3. N=5000: the flat thread count makes Mitogen the plausible candidate for
   the size the Paramiko thread ceiling blocked.
