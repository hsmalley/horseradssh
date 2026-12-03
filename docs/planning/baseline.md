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

**Verified:** zero connection failures, zero command failures, and no error classes at any N up to 1000 on loopback.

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
- N > 1000 not attempted (fleet supports it via `up <count>`; the plan's ladder stops at 1000).
- Paramiko 4.x on the same ladder: CI tests functional compatibility at 4.x, but these timings are 5.1.0 only.

## Reproduce

```bash
./benchmarks/sshd_fleet.sh up 1000
uv run python benchmarks/scale_baseline.py --counts 10 100 500 1000
./benchmarks/sshd_fleet.sh down
```

## Known-host lookup micro-bench (round 4, R5)

Recorded 2026-12-03 on the same host, local-only (no fleet): generated known_hosts files driven through `radssh.known_hosts.KnownHosts.matching_keys`, timed with `time.perf_counter` over 1000 lookups. The hit loop uses 500 plain entries (one key line re-parsed per call before R5); the miss loop uses 250 entries hashed with per-line salts (the HMAC scan, which one connect repeats four times per host).

| Loop (1000 lookups)                         | Before R5           | After R5 |
| ------------------------------------------- | ------------------- | -------- |
| Hit on a plain entry (parse per call)       | 15.4 ms             | 0.26 ms  |
| Miss against 250 hashed entries (HMAC/line) | 720.3 ms            | 0.25 ms  |
| Index keys created by the miss loop         | 1 per distinct miss | 0        |

**Verified:** both loops run once per `(hostname, port)` afterward - the memo absorbs the repeats, and `add()`/`load()`/`clear()` drop it so a newly accepted key is still found (pinned by test). The hashed scan still runs on a _cold_ lookup: OpenSSH salts every line independently, so a dict probe can't replace the scan - only the memo removes the repeat cost, which is the shape the review's per-connect 4x figure described.
