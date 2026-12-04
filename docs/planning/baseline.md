# Scale baseline—Paramiko path

Recorded 2026-12-02. This is the Phase 2.4 artifact from [the modernization plan](01-modernization.md): answers open question **Q1** in [00-vision-and-decisions.md](00-vision-and-decisions.md) and gates any transport decision (D4) and the [transport spike](02-transport-evaluation.md).

## Results

Measured with `benchmarks/scale_baseline.py` against `benchmarks/sshd_fleet.sh` (one container, N sshd listeners on published loopback ports). Default RadSSH configuration: `max_threads=120`, `output_mode=stream`, ed25519 key auth, StrictHostKeyChecking off.

| N    | Connect wall (seconds) | Per-conn p50 (seconds) | Per-conn p95 (seconds) | `hostname` fan-out (seconds) | Connected | Peak threads | Peak fds | Peak RSS (MB) |
| ---- | ---------------------- | ---------------------- | ---------------------- | ---------------------------- | --------- | ------------ | -------- | ------------- |
| 10   | 0.151                  | 0.149                  | 0.149                  | 0.006                        | 10/10     | 23           | 15       | 54            |
| 100  | 0.331                  | 0.259                  | 0.315                  | 0.059                        | 100/100   | 203          | 105      | 65            |
| 500  | 1.481                  | 0.333                  | 0.443                  | 0.311                        | 500/500   | 625          | 505      | 107           |
| 1000 | 2.780                  | 0.316                  | 0.392                  | 0.666                        | 1000/1000 | 1123         | 1006     | 157           |

**Verified:** no connection failures, no command failures, and no error classes at any N up to 1000 on loopback.

## Environment

- Host: Fedora 45, kernel 7.3.6-300.fc45, rootless podman 6.2.1
- Fleet: `docker.io/library/alpine`, OpenSSH_10.3, one sshd listener per port (22000-22999), published on 127.0.0.1
- Client: Python 3.14.10, Paramiko 5.1.0 (from `uv.lock`), this checkout
- `RLIMIT_NOFILE` soft = 1048576 (raised by the harness when below 4N + 4096)
- Control node load: idle apart from the benchmark itself

## Reading the numbers (inference, labeled)

- **Connection wall time tracks N / 120 workers × ~0.32 s per handshake** (1000/120 × 0.32 ≈ 2.7 s observed). The per-connection plateau at ~0.32 s (vs 0.15 s at N=10) is dispatcher-worker and handshake CPU contention, not network latency (loopback).
- **Thread count = N + ~120**: one thread per Paramiko transport plus the `max_threads=120` dispatcher pool. This is the one-thread-per-connection ceiling the plan predicted—at N=1000 it costs ~157 MB of RSS, well short of any wall here.
- **fds = N + ~6**: comfortable against this host's 1048576 soft limit. On hosts with the older 1024 soft default, expect fd exhaustion near N≈900; raise `RLIMIT_NOFILE` for large clusters.
- **Fan-out is cheap**: one short command across 1000 hosts completes in 666 ms (~0.67 ms marginal per host) through the default 120-thread pool.
- `auto_tty`, `*tty`, SFTP, and jumpbox paths weren't** exercised—this baseline covers connect + exec only.

## Not covered (open)

- **External validity: no real-network run.** Loopback removes network RTT on purpose (measures RadSSH overhead), but the plan calls for one real-cluster run to confirm the shape under WAN latency. Harness accepts any host list via `--base-port`/inventory adaptation—run it against your infrastructure and append the table.
- N=5000 was tried once and completed clean (see the 2026-12-04 re-run below); N=10000 never completed a clean row—blocked by the control-node thread ceiling, not the harness.
- Paramiko 4.x on the same ladder: CI tests functional compatibility at 4.x, but these timings are 5.1.0 only.

## Reproduce

```bash
./benchmarks/sshd_fleet.sh up 1000
uv run python benchmarks/scale_baseline.py --counts 10 100 500 1000
./benchmarks/sshd_fleet.sh down
```

## Re-run and the N=10,000 attempt (2026-12-04)

The ladder re-ran against a 1000-listener fleet on the same host and locked stack as above (`quota.bytes` now defaults to 4 MiB; irrelevant at `hostname` output sizes). Every N completed with zero failures, within noise of the 2026-12-02 table:

| N    | Connect wall (seconds) | Per-conn p50 (seconds) | Per-conn p95 (seconds) | `hostname` fan-out (seconds) | Connected | Peak threads | Peak fds | Peak RSS (MB) |
| ---- | ---------------------- | ---------------------- | ---------------------- | ---------------------------- | --------- | ------------ | -------- | ------------- |
| 10   | 0.158                  | 0.155                  | 0.155                  | 0.006                        | 10/10     | 23           | 14       | 49            |
| 100  | 0.310                  | 0.246                  | 0.296                  | 0.057                        | 100/100   | 203          | 105      | 60            |
| 500  | 1.437                  | 0.316                  | 0.413                  | 0.273                        | 500/500   | 623          | 505      | 100           |
| 1000 | 2.765                  | 0.315                  | 0.376                  | 0.651                        | 1000/1000 | 1123         | 1005     | 149           |

**Verified:** one further run reached **N=5000 clean**—5000/5000 connected and executed, 20.1 s connect, 6.6 s fan-out, 5123 threads, 5004 fds, 557 MB RSS. The documented testing envelope stops at N=1000 (operator hardware): the control node pays **one thread per connection**—1123 threads at 1000, 5123 at 5000—so ~10,000 threads at the target size is impractical on this machine. RSS is probably not the wall (**Inference:** 557 MB at 5000 extrapolates to roughly 1.1 GB at 10000 from the 1000→5000 slope; never measured).

**N=10000 was attempted and never produced a clean row.** Two harness defects capped it, both fixed in `benchmarks/sshd_fleet.sh`, then the thread ceiling above:

1. The fleet ran `--pids-limit 16384` against N listener processes: 10000 listeners left 6375 free PIDs and every session costs two (`sshd-session` priv pair), so connects died at exactly 3188—10009 idle + 2×3188 = 16385, fork failures at the limit. The limit now scales as `3×count+1024`.
2. The readiness loop inherited `~/.ssh/config` (`ControlMaster auto`, `ControlPersist yes`): each of the N checks forked a permanent `[mux]` master holding its connection open, the fleet's `sshd-session` processes never saw EOF, idle PIDs climbed to 30002, and the next burst capped at `free_pids/2` = 511. The loop now passes `ControlMaster=no`/`ControlPath=none`; its deadline scales with count (10000 handshakes took ≈75 s at `-P 64` against a fixed 120 s).

After the fixes the fleet authenticates 10000/10000 in ≈75 s and drains back to ~10010 PIDs once clients exit (verified), and the ladder above plus `star_sweep` (45 passed, 0 failed, 1 skipped) ran against the fixed harness. What stays unmeasured is one clean N=10000 row.

## Known-host lookup micro-bench (round 4, R5)

Recorded 2026-12-03 on the same host, local-only (no fleet): generated known_hosts files driven through `radssh.known_hosts.KnownHosts.matching_keys`, timed with `time.perf_counter` over 1000 lookups. The hit loop reads 500 plain entries (one key line re-parsed per call before R5); the miss loop reads 250 entries hashed with per-line salts (the HMAC scan, which one connect repeats four times per host).

| Loop (1000 lookups)                         | Before R5           | After R5 |
| ------------------------------------------- | ------------------- | -------- |
| Hit on a plain entry (parse per call)       | 15.4 ms             | 0.26 ms  |
| Miss against 250 hashed entries (HMAC/line) | 720.3 ms            | 0.25 ms  |
| Index keys created by the miss loop         | 1 per distinct miss | 0        |

**Verified:** both loops run once per `(hostname, port)` afterward - the memo absorbs the repeats, and `add()`/`load()`/`clear()` drop it so a newly accepted key is still found (pinned by test). The hashed scan still runs on a _cold_ lookup: OpenSSH salts every line independently, so no dict probe can replace the scan - only the memo removes the repeat cost, which is the shape the review's per-connect 4x figure described.
