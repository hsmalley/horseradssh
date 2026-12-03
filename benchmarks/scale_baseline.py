"""Scale baseline harness for the Paramiko path (Phase 2.4).

Measures, for each N: wall time to establish all connections, wall time for
one short command to complete on all hosts, peak threads/file descriptors/
RSS, and failure counts by class. Fleet: benchmarks/sshd_fleet.sh.

Usage:
    ./benchmarks/sshd_fleet.sh up 1000
    uv run python benchmarks/scale_baseline.py --counts 10 100 500 1000

Emits one JSON document on stdout. Linux-only (reads /proc).
"""

import argparse
import json
import logging
import os
import resource
import statistics
import subprocess  # nosec B404
import sys
import threading
import time
from pathlib import Path

from radssh import config, ssh
from radssh.authmgr import AuthManager

REPO_ROOT = Path(__file__).resolve().parent.parent
# Fixed path shared with benchmarks/sshd_fleet.sh; holds disposable
# benchmark keys only, never real credentials.
DEFAULT_KEY_DIR = Path("/tmp/horseradssh-bench")  # nosec B108


def _read_proc(field):
    with open("/proc/self/status") as status:
        for line in status:
            if line.startswith(field + ":"):
                return int(line.split()[1])
    return -1


class PeakSampler(threading.Thread):
    """Poll thread/fd/RSS counts; keep the max of each."""

    def __init__(self, interval=0.05):
        super().__init__(name="baseline-sampler", daemon=True)
        self.interval = interval
        self.stop_event = threading.Event()
        self.peak_threads = 0
        self.peak_fds = 0
        self.peak_rss_kb = 0

    def sample(self):
        self.peak_threads = max(self.peak_threads, len(threading.enumerate()))
        self.peak_fds = max(self.peak_fds, len(os.listdir("/proc/self/fd")))
        self.peak_rss_kb = max(self.peak_rss_kb, _read_proc("VmRSS"))

    def run(self):
        # Sample immediately so fast runs still record a baseline
        self.sample()
        while not self.stop_event.wait(self.interval):
            self.sample()

    def stop(self):
        self.stop_event.set()
        self.join(timeout=2)


def _rank_index(percent, size):
    """0-based index of the nearest-rank percentile, ceil(percent/100 * size).

    Integer arithmetic on purpose: 0.95 * 100 is 95.000000000000002 in
    binary floating point, and a ceil() over that would round the rank up.
    """
    return max(0, min(size - 1, (percent * size + 99) // 100 - 1))


def _percentiles(values):
    """mean/p50/p95/max by nearest rank; -1 sentinels when empty."""
    if not values:
        return {"mean": -1, "p50": -1, "p95": -1, "max": -1}
    ordered = sorted(values)
    return {
        "mean": round(statistics.mean(ordered), 4),
        "p50": round(ordered[_rank_index(50, len(ordered))], 4),
        "p95": round(ordered[_rank_index(95, len(ordered))], 4),
        "max": round(ordered[-1], 4),
    }


def _ensure_fd_headroom(count):
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    wanted = min(hard, 4 * count + 4096)
    if soft < wanted:
        resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))
    return soft, resource.getrlimit(resource.RLIMIT_NOFILE)[0]


def measure(count, opts):
    """One measurement run in its own process; returns a JSON-able dict."""
    logging.basicConfig(level=logging.CRITICAL)

    nofile_before, nofile_after = _ensure_fd_headroom(count)

    key_dir = Path(opts.key_dir)
    home = Path(opts.work_dir) / f"home-{count}"
    home.mkdir(parents=True, exist_ok=True)
    ssh_config = home / "ssh_config"
    ssh_config.write_text(
        "Host *\n"
        "    StrictHostKeyChecking no\n"
        "    UserKnownHostsFile /dev/null\n"
        "    BatchMode yes\n"
    )
    authfile = home / "authfile"
    authfile.write_text(f"keyfile|{key_dir / 'id_ed25519'}\n")
    # read_auth_file refuses group/other-accessible authfiles (the fork's own
    # security check), and write_text leaves 0644 under a normal umask — which
    # would silently skip the benchmark's only credential and fail every host
    authfile.chmod(0o600)

    defaults = config.load_default_settings()
    defaults.update(
        {
            "ssh_config": str(ssh_config),
            "logdir": "",
            "loglevel": "CRITICAL",
            "log_out": "",
            "log_err": "",
        }
    )
    # A/B runs: --set connect.retries=0 measures the no-retry behaviour
    for setting in opts.settings:
        key, sep, value = setting.partition("=")
        if not sep:
            raise ValueError(f"--set wants KEY=VALUE, got {setting!r}")
        defaults[key] = value

    # labels carry user@host:port so all N connections target distinct listeners
    hosts = [(f"{opts.user}@127.0.0.1:{opts.base_port + i}", None) for i in range(count)]
    auth = AuthManager(opts.user, auth_file=str(authfile))

    sampler = PeakSampler()
    sampler.start()

    row = {"n": count}
    t0 = time.perf_counter()
    cluster = ssh.Cluster(hosts, auth=auth, defaults=defaults)
    row["t_connect_s"] = round(time.perf_counter() - t0, 3)
    sampler.sample()  # phase-boundary peak, even when the phase beats the interval

    ready, disabled, failed_auth, failed_connect, dropped = cluster.connection_summary()
    row["conn"] = {
        "ready": ready,
        "disabled": disabled,
        "failed_auth": failed_auth,
        "failed_connect": failed_connect,
        "dropped": dropped,
    }
    row["connect_timing_s"] = _percentiles(list(cluster.connect_timings.values()))
    errors = {}
    for value in cluster.connections.values():
        if not hasattr(value, "is_active"):
            errors[type(value).__name__] = errors.get(type(value).__name__, 0) + 1
    row["conn_error_classes"] = errors

    t1 = time.perf_counter()
    results = cluster.run_command(opts.command)
    row["t_run_s"] = round(time.perf_counter() - t1, 3)

    ok = failed = bad_rc = 0
    run_errors = {}
    for summary in results.values():
        if not summary.completed:
            failed += 1
            name = type(summary.result).__name__
            run_errors[name] = run_errors.get(name, 0) + 1
        elif getattr(summary.result, "return_code", 0) != 0:
            bad_rc += 1
        else:
            ok += 1
    row["run"] = {
        "returned": len(results),
        "ok": ok,
        "nonzero_rc": bad_rc,
        "failed": failed,
        "error_classes": run_errors,
    }
    sampler.sample()

    cluster.close_connections()
    sampler.stop()
    row["peaks"] = {
        "threads": sampler.peak_threads,
        "fds": sampler.peak_fds,
        "rss_kb": sampler.peak_rss_kb,
        "vm_hwm_kb": _read_proc("VmHWM"),
    }
    row["nofile_soft"] = {"before": nofile_before, "after": nofile_after}
    return row


def worker_main(opts):
    try:
        row = measure(opts.count, opts)
    except Exception as error:  # surface child failures as JSON, not tracebacks
        row = {"n": opts.count, "fatal": type(error).__name__, "detail": str(error)}
    print(json.dumps(row))


def orchestrator_main(opts):
    rows = []
    for count in opts.counts:
        child = subprocess.run(  # nosec B603
            [
                sys.executable,
                os.path.abspath(__file__),
                "--worker",
                str(count),
                "--base-port",
                str(opts.base_port),
                "--key-dir",
                opts.key_dir,
                "--work-dir",
                opts.work_dir,
                "--user",
                opts.user,
                "--command",
                opts.command,
            ]
            + [arg for setting in opts.settings for arg in ("--set", setting)],
            capture_output=True,
            text=True,
            timeout=opts.timeout,
        )
        if child.returncode != 0:
            rows.append(
                {
                    "n": count,
                    "fatal": "worker-exit-" + str(child.returncode),
                    "detail": (child.stderr or "")[-2000:],
                }
            )
            continue
        rows.append(json.loads(child.stdout.strip().splitlines()[-1]))
        print(json.dumps(rows[-1]), file=sys.stderr)
    print(json.dumps(rows, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--counts", type=int, nargs="+", default=[10, 100, 500, 1000])
    parser.add_argument("--worker", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--base-port", type=int, default=22000)
    parser.add_argument("--key-dir", default=str(DEFAULT_KEY_DIR))
    parser.add_argument("--work-dir", default="/tmp/horseradssh-bench/work")  # nosec B108
    parser.add_argument("--user", default="root")
    parser.add_argument("--command", default="hostname")
    parser.add_argument(
        "--set",
        dest="settings",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="override a radssh setting for this run (repeatable)",
    )
    parser.add_argument("--timeout", type=float, default=600.0)
    opts = parser.parse_args()
    Path(opts.work_dir).mkdir(parents=True, exist_ok=True)
    if opts.worker is not None:
        opts.count = opts.worker
        worker_main(opts)
    else:
        orchestrator_main(opts)


if __name__ == "__main__":
    main()
