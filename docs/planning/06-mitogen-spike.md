# Mitogen back-end spike

Recorded 2026-12-07. This records the spike scoped in
[02-transport-evaluation.md](02-transport-evaluation.md) for the candidate
back end (D5 in [00-vision-and-decisions.md](00-vision-and-decisions.md)).
The comparison baseline is [the Paramiko scale baseline](baseline.md).

Status: executed—all five exit criteria recorded below; decision as
[D11](00-vision-and-decisions.md); the build work it triggers lives in
[docs/TODO.md](../TODO.md).

## Decision (D11): Paramiko default, Mitogen opt-in

**Decided 2026-12-07:** Paramiko stays the default and the floor;
Mitogen ships as an opt-in execution back end for sessions that act
repeatedly on held connections. Neither kill criterion in
[02](02-transport-evaluation.md) fired—Mitogen won the 10-step
remediation and the fallback covered every degraded fixture.

Why, in one line each:

- **Paramiko default** (verified): it wins one-shot work, runs on
  hosts without Python, costs the target ~a third of the PIDs and
  ~an eighth of the memory, and names its failures precisely.
- **Mitogen opt-in** (verified): steady-state commands cost 0.096 s
  against Paramiko's 0.548 s at N=1000 (6.6x at N=2000) once a session
  passes step ~21, and the control node stays flat at 36 threads while
  Paramiko pays one per connection.
- **Trigger: explicit per session**, not a heuristic—the crossover
  (~21-22 steps, measured at N=1000 and N=2000) is recorded in case a
  default-on policy is wanted later.

Acceptance criteria for the build (each is a defect this spike caught,
so each needs a test):

1. Abrupt exit leaves no interpreter on any target (killed runs here
   leaked 79).
2. Mitogen errors are translated to RadSSH's specific messages—it
   reports `PasswordError` for every auth failure and one generic
   sentence for both changed and unknown host keys.
3. The ~6 PID / ~18.4 MB per-host footprint is documented where users
   will see it.
4. Caller `ssh_args` can't weaken Mitogen's host-key modes (BatchMode
   turned `accept` into a refusal twice).
5. Fallback is per host by pre-flight `command -v python3`, never by
   matching error text.

Scope first: exec + streaming (both measured, Phase A gated). File
transfer and the `sudo`/`via`/`kubectl` methods ride only with their
own tests.

Mitogen is an optional extra only: `pip install .[mitogen]`, never a core
dependency. The base layer must run against hosts with no Python at all.

## Scope of this round

All five exit criteria in [02](02-transport-evaluation.md) run here,
through `benchmarks/mitogen_spike.py`,
`benchmarks/hostkey_agent_spike.py`, and the Paramiko
`benchmarks/scale_baseline.py` against the same fleet:

- **Phase A—streaming gate (precondition for everything else):** output
  must arrive incrementally while the command still runs, with stdout and
  stderr kept separate, and byte-exact.
- **Phase B—criteria 1-2:** connect to N hosts and fan one short command
  out, measured beside the Paramiko baseline.
- **Criterion 4—degraded target:** bootstrap against a host with no
  Python, and confirm the base layer still executes there.
- **Criterion 3—the kill criterion:** a scripted 10-step remediation on
  both back ends, total wall time compared.
- **Criterion 5—host keys and `ssh-agent`:** does the OpenSSH-binary
  path trust and authenticate differently from the in-process transport?

Still open: nothing inside the five criteria—see the open list at the
bottom for what runs beyond them.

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

### Criterion 4's other fixtures: Read-only /tmp, full disk

`benchmarks/degraded_spike.py` against two fleets built from the Python
image with `EXTRA_MOUNTS` (the harness gained `FLEET_NAME` and
`EXTRA_MOUNTS` for this):

| Fixture                                   | Mitogen                          | Paramiko  |
| ----------------------------------------- | -------------------------------- | --------- |
| read-only `/tmp` (bind, `ro`)             | `true` rc=0; write rc=1 (EROFS)  | identical |
| 4 KB tmpfs on `/tmp` (full-disk stand-in) | `true` rc=0; write rc=1 (ENOSPC) | identical |

**Verified facts:**

- 5/5 checks per fixture: python3 present (sanity), both back ends
  connect and run `true` with rc 0, and the 100 KB write probe
  _executes_ and fails at the filesystem with rc 1—the transport is
  unaffected, the filesystem is what's degraded.
- **Mitogen's bootstrap needs no writable `/tmp`:** it connects and
  runs with `/tmp` read-only and with it 100% full (ENOSPC confirmed
  from inside the container before each run).
- Across all three fixtures, the only condition that removes a back end
  is a missing Python, and it removes only Mitogen's.

**Honesty note (verified fixture properties):** "full disk" is a 4 KB
tmpfs mounted on `/tmp`. A completely full root filesystem was never
simulated—rootless podman's container overlay sits on this host's disk,
and filling it would fill the machine. Each fixture was confirmed
degraded from inside before the checks ran (`touch` → "Read-only file
system"; 100 KB write → "No space left on device").

## Criterion 5—host keys and ssh-agent: Parity, different diagnostics

Method: `benchmarks/hostkey_agent_spike.py` runs 16 checks against one
fleet listener. Every acceptance check is paired with a negative
control, so a check that never fails can't pass. Mitogen side drives
`router.ssh` with `check_host_keys` enforce/accept; RadSSH side drives
`Cluster` with `ssh_config` `StrictHostKeyChecking` yes/accept-new,
as [host-key-verification.md](../explanation/host-key-verification.md)
documents.

| Check                                  | Mitogen (OpenSSH binary) | Paramiko (RadSSH)                        |
| -------------------------------------- | ------------------------ | ---------------------------------------- |
| enforce/yes + correct entry            | connect                  | connect                                  |
| enforce/yes + wrong same-type entry    | refuse, `HostKeyError`   | refuse, `conflicting entry [file:line]`  |
| enforce/yes + no entry                 | refuse, `HostKeyError`   | refuse, `Missing known_hosts entry for:` |
| enforce/yes + hashed (`ssh-keygen -H`) | connect                  | connect                                  |
| accept/accept-new, empty file          | connect, key recorded    | connect, key recorded                    |
| then enforce/yes on that same file     | connect                  | connect                                  |
| agent only, no identity file           | connect                  | connect                                  |
| no agent, no key (control)             | refuse                   | refuse                                   |

**Verified facts:**

- **16/16 checks pass.** Both back ends refuse a changed key and an
  unknown host, both record a first-seen key and honor it on the next
  enforcing connect (TOFU round-trip), both read hashed known_hosts
  lines, and both authenticate from an agent alone.
- The negative controls bite: with no credential anywhere, neither
  back end runs a command—so the agent-only rows prove the agent was the
  credential, not a leftover identity file.
- **No trust divergence.** The OpenSSH-binary path neither weakens
  host-key checking nor broadens trust relative to the in-process
  transport. The plan's worry for criterion 5 didn't materialize in
  behavior.

**Differences that are real (verified):**

- **Diagnostics.** RadSSH names the case: `conflicting entry
[file:line]` versus `Missing known hosts entry for: host`. Mitogen
  reports one generic sentence for both—an operator can't tell a changed
  key (possible MITM) from a merely unknown host.
- **Every `Permission denied` becomes `PasswordError`** with the text
  "SSH authentication is incorrect." Seen directly when our own
  `IdentitiesOnly=yes` excluded the agent: a configuration problem
  reported as a bad password.
- **Caller `ssh_args` override Mitogen's care.** ssh args land after
  Mitogen's own bits, so a caller's `BatchMode=yes` silently converts
  `accept` into a refusal (fail-closed, safe, but surprising). Mitogen
  drops BatchMode itself when it needs a PTY to answer the prompt.

**Fixture note (verified):** the first run passed 12/15, and all three
failures were the harness's shared `SSH_ARGS`—`BatchMode` killing
`accept`, `IdentitiesOnly` killing the agent—not either back end. The
ssh args are now built per scenario and the matrix is clean. The same
artifact bit the scaled run below until `ssh_options()` learned to drop
`BatchMode` in accept mode too.

### Host keys at fleet scale: PTY-per-connection survives N=2000

[02](02-transport-evaluation.md) warns that Mitogen's PTY-per-connection
modes are a risk at high target counts. Measured at N=2000 against an
empty `known_hosts`, then re-connected enforcing against the same file:

| Check at N=2000               | Mitogen             | Paramiko           |
| ----------------------------- | ------------------- | ------------------ |
| accept/accept-new, empty file | 35.825 s, 2000/2000 | 6.469 s, 2000/2000 |
| Keys recorded                 | 2000/2000           | 2000/2000          |
| then enforce/yes on that file | 26.351 s, 2000/2000 | 5.919 s, 2000/2000 |

**Verified facts:**

- The PTY mode works at 2000: every host connected over its PTY, every
  key landed in one shared file under 32-way concurrency (no lost
  lines), and the enforcing round-trip passed 2000/2000 with commands
  ok. Threads stayed flat at 36, fds at 4074.
- The cost is latency, not capacity: accept costs 35.8 s against 26.4 s
  for the non-PTY enforcing connect at the same N—about 37% more—while
  Paramiko's accept-new is nearly free (6.47 s against 5.92 s).
- Before the `ssh_options()` fix, the scaled accept run failed
  2000/2000 with `HostKeyError` and recorded 0 keys—the criterion-5
  artifact, re-appearing at fleet scale (fail-closed, so no silent trust
  was created).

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

**The sizing needed a second correction at N=2000 (verified).** Idle
sessions weren't the whole cost: during a barrier step every resident
interpreter forks a shell for its command, so a session reaches ~5 PIDs
and the fleet needs ~6*count. At N=2000 the `5*count+1024` ceiling pinned
at exactly 11024 mid-remediation and shed 2179 `CallError`s (three runs,
2179-2812 failures, all remote fork failures) while Paramiko stayed clean
at 60000/60000. Live process inspection on a held session showed the
breakdown—two `sshd-session` processes, the resident `python3 (mitogen:…)`
and the in-flight command. The ceiling is now `6*count+1024`; the clean
N=2000 remediation peaked at 11539 of 13024 with 60000/60000 returned.

## Criterion 3—10-step remediation: Mitogen wins the steps

The kill criterion: a scripted remediation on each back end against the
same 1000-listener fleet, total wall time compared, hypothesis that
Mitogen wins and the margin grows with step count.

Method: `--mode remediate` runs both back ends in one worker process
against the same fleet—RadSSH's own `Cluster` with product defaults for
the Paramiko half, barrier semantics per step (step k completes on all
1000 hosts before k+1 starts, as in a runbook per
[05-runbook-format.md](05-runbook-format.md)). The ten steps are cheap
idempotent shell commands, so the measurement isolates per-step dispatch
cost. Three runs; ranges below.

| Metric (N=1000, 10 steps)  | Paramiko    | Mitogen     |
| -------------------------- | ----------- | ----------- |
| Connect wall (seconds)     | 2.82-2.83   | 10.79-11.08 |
| Remediation wall (seconds) | 5.41-5.47   | 2.17-2.23   |
| First step (seconds)       | 0.53        | 1.34-1.36   |
| Steps 2-10, mean (seconds) | 0.546       | 0.096       |
| Commands returned          | 10000/10000 | 10000/10000 |
| Control-node threads       | 1124        | 36          |

**Verified facts:**

- The remediation itself: Mitogen 2.17-2.23 s against Paramiko's
  5.41-5.47 s—**2.5x**, zero failures either side, repeatable across
  three runs.
- Steady-state per step (steps 2-10): **0.096 s against 0.546-0.549 s,
  5.7x**. Both back ends run flat step after step, so the gap widens by
  that amount with every additional step: the margin does grow with
  step count, as the hypothesis predicted.
- Mitogen's first step costs 1.34-1.36 s against Paramiko's 0.53 s: the
  one-time transfer of the remote function's module to 1000 targets,
  which doesn't recur. That same transfer is what the Phase B
  single-command row charged Mitogen (1.262 s against 0.651 s)—that row
  measures a cold session, not the steady state.
- End-to-end for a fresh session (connect + 10 steps): Paramiko
  8.2-8.3 s against Mitogen 13.0-13.3 s. **Paramiko still wins the one
  remediation that starts by connecting.**
- **The crossover is measured, not extrapolated** (30-step run, same
  fleet, two runs): Mitogen's cumulative wall crosses Paramiko's at
  **step 21-22** and stays ahead—15.008 against 19.156 s, and 15.099
  against 18.846 s by step 30. Both sides returned 30000/30000.
- The slopes hold flat through 30 steps: steps 11-30 average
  0.0908-0.0931 s for Mitogen against 0.5293-0.5447 s for Paramiko—no
  drift as the session acts longer (verified to 30 steps; past that,
  unmeasured).
- **The crossover holds at N=2000 (verified):** step 22 on a clean run
  (60000/60000 after the PID fix above), against step 21-22 at N=1000.
  Connect penalty and per-step cost scale together—Mitogen pays +21.1 s
  to connect and saves 1.11 s per step at 2000, against +8.0 s and
  0.452 s at 1000—so the crossover stays near 20-22 steps across this
  range (**Inference:** two measured points, not a proven invariant).
  The per-step advantage even widens: 1.3105 s against 0.1986 s is
  6.6x at N=2000, up from 5.7x at N=1000.

**Inference, labeled:**

- The plan's hypothesis holds in direction—Mitogen wins the remediation
  and the margin grows with step count—but the win only starts at step
  ~21, so it needs a session that keeps acting on the same hosts. A
  workflow where every action opens a fresh connection never reaches the
  crossover.
- **Opinion:** the kill criterion doesn't fire—step 3 shows a material
  win on its own terms. What it rules out is Mitogen as a drop-in
  replacement for the parallel shell: its case is a persistent control
  session running many steps, so the connect penalty must be booked as a
  one-time cost per session, never per command.

## Scaling to 2000: Both back ends, one fleet

Recorded 2026-12-07 on a 2000-listener fleet (127.0.0.1:22000-23999),
both back ends run back to back against the same listeners so the
comparison shares a session. Fleet brought up in 15.8 s; the PID ceiling
is now `5*count+1024` = 11024.

| Metric at N=2000             | Paramiko  | Mitogen                  |
| ---------------------------- | --------- | ------------------------ |
| Connect wall (seconds)       | 6.016     | 25.144 / 26.864 (2 runs) |
| `hostname` fan-out (seconds) | 1.395     | 2.701 / 3.602 (2 runs)   |
| Connected                    | 2000/2000 | 2000/2000                |
| Control-node threads         | 2123      | 36                       |
| Control-node fds             | 2004      | 4072                     |
| Control-node RSS (MB)        | 248       | 87                       |
| Target PIDs, peak            | 6005      | 10009 of 11024           |
| Target memory, peak          | 4.35 GB   | 36.9 GB                  |

**Verified facts:**

- Both back ends connected 2000/2000 with zero failures.
- The flat-thread claim holds at 2000: Mitogen stayed at 36 threads
  (same as N=10, 100, 500, 1000) while Paramiko continued its
  thread-per-connection climb, 1123 at N=1000 to 2123 at N=2000.
- Target session cost holds: (10009 - 2000 listeners) / 2000 = 4.00
  PIDs per session, matching the 4.03 measured at N=500. The
  `5*count+1024` ceiling clears it with ~10% headroom.
- **Target-side memory is the new cost signal:** 36.9 GB peak for
  Mitogen against 4.35 GB for Paramiko—about 18.4 MB of resident
  interpreter per host versus ~1.8 MB per idle session, roughly 8.5x.
  The control node never saw pressure (54 GB stayed available).
- Clean teardown held at 2000: the container fell back to 2002 PIDs and
  ~0.7 GB once the run ended.

**Inference, labeled:**

- Mitogen's connect grew slightly faster than linearly (10.64 s at N=1000 to
  25.14-26.86 s at N=2000, a 2.4-2.5x step for 2x the hosts; per-host
  wall 10.6 ms to 12.6 ms) while Paramiko stayed linear (2.933 s to
  6.016 s, 2.05x). Likely cause is the 32 connect workers bootstrapping
  into a target that already holds thousands of interpreters, plus the
  extra memory traffic—not measured separately.
- The fan-out walls are drain-loop dominated, not per-host latency:
  p50 and p95 per reply were 0.000 s at N=2000 while one straggler took
  2.31 s. Read 2.7-3.6 s as "the last reply plus O(N) sequential
  polling in the harness," not as a 1.8 ms per-host cost.

**Opinion:** at 2000 the trade is starker, not softer. Paramiko is 4x
faster to connect and 2x faster to fan out while costing the target an
eighth of the memory; Mitogen's only growing advantage is on the control
node, where it now uses 36 threads and 87 MB against Paramiko's 2123
threads and 248 MB. On a control node that's not thread-starved, none
of that buys anything yet—criterion 3 still has to.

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
  Paramiko wins on both axes measured here. Criterion 3 has since run
  (below): on a held connection the per-step cost flips to 0.096 s
  against Paramiko's 0.548 s (measured crossover at step 21-22), so the
  workload question—how many steps a session actually runs—is the whole
  decision.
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
uv run python benchmarks/mitogen_spike.py --mode remediate --steps 30  # pins the crossover
uv run python benchmarks/hostkey_agent_spike.py                        # criterion 5, 16 checks

# Criterion 4's other fixtures (full commands in degraded_spike.py):
FLEET_NAME=horseradssh-tmp-ro WITH_PYTHON=1 \
  EXTRA_MOUNTS="-v /tmp/horseradssh-bench/rotmp:/tmp:ro" \
  ./benchmarks/sshd_fleet.sh up 5 23000
uv run python benchmarks/degraded_spike.py --port 23000 --fixture tmp-ro
FLEET_NAME=horseradssh-tmp-ro ./benchmarks/sshd_fleet.sh down   # same for
# tmp-full with EXTRA_MOUNTS="--tmpfs /tmp:size=4096"
./benchmarks/sshd_fleet.sh down

# Criterion 4: the default image ships no python3 on purpose.
./benchmarks/sshd_fleet.sh up 20
uv run python benchmarks/mitogen_spike.py --mode fanout --counts 10   # 0/10
uv run python benchmarks/scale_baseline.py --counts 10               # 10/10
./benchmarks/sshd_fleet.sh down
```

Timing lives in `benchmarks/`, never in `tests/`. Each N runs in its own
worker process so broker state never leaks between rows.

## Deferred (recorded, not blocking D11)

Both items below were skipped by decision on 2026-12-07—not failures,
not forgotten. Run them before claiming N greater than 2000 on the
Mitogen path or any external validity. The build work lives in
[docs/TODO.md](../TODO.md).

1. N=5000: the flat thread count makes Mitogen the plausible candidate for
   the size the Paramiko thread ceiling blocked. The 2000 row above is the
   first step on that ladder; target memory (36.9 GB at 2000) extrapolates
   to ~92 GB at 5000 on this host's 62 GB, so the target interpreter
   footprint—not the control node—becomes the wall before the thread
   count does (**Inference:** linear extrapolation, never measured).
2. Real-network run: every number here is loopback. The baseline's own
   open list calls for one real-cluster run; no inventory exists in this
   environment, so it stays yours to schedule.
