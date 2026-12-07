"""Mitogen back-end spike harness for the optional back end (docs/TODO.md).

Three modes, one per spike phase:

  stream    Phase A gate: prove stdout/stderr arrive incrementally while a
            command still runs, not just at exit. One host, two probes:
            a paced command (a line per second) and a bulk command
            (integrity of a large stream).
  fanout    Phase B criteria 1-2: connect wall time and one-command fan-out
            at N, the Mitogen half of the comparison against
            the Paramiko scale baseline (benchmarks/scale_baseline.py).
  remediate Criterion 3 (the kill criterion): a scripted remediation on
            both back ends against the same fleet — total wall time plus
            per-step walls, so a margin that grows with step count is
            visible. Barrier semantics: a step completes on every host
            before the next starts, as in a runbook.

Usage:
    WITH_PYTHON=1 ./benchmarks/sshd_fleet.sh up 1000 22000
    uv run python benchmarks/mitogen_spike.py --mode stream
    uv run python benchmarks/mitogen_spike.py --mode fanout --counts 10 100
    uv run python benchmarks/mitogen_spike.py --mode remediate --steps 10

Emits one JSON document on stdout (fanout/remediate: one row per N).
Linux-only (reads /proc). Timing lives here, never in tests/ — see the
testing rules in AGENTS.md.

Imports stay lean at module scope on purpose: when a function defined below
is pickled for the target, Mitogen transfers this file as `__main__`, so
everything at top level runs on the target too. Master-side imports
(mitogen.master, scale_baseline, radssh) happen inside the measure functions.
"""

import argparse
import json
import logging
import os
import subprocess  # nosec B404
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import mitogen.core

# Shared with benchmarks/sshd_fleet.sh: disposable benchmark keys only,
# never real credentials.
DEFAULT_KEY_DIR = Path("/tmp/horseradssh-bench")  # nosec B108

SSH_ARGS = ("IdentitiesOnly=yes", "ControlMaster=no", "ControlPath=none", "BatchMode=yes")

# 5 ticks a second apart: if output is buffered until exit, arrivals collapse
# into one chunk and the gate fails. Ends on stderr to prove separation.
PACED_COMMAND = (
    'i=0; while [ $i -lt 5 ]; do echo "tick $i"; i=$((i+1)); sleep 1; done; echo warn >&2'
)
BULK_COMMAND = "seq 1 300000"

# Criterion 3: a scripted remediation. Every step is a cheap, idempotent
# shell command that exits 0 on a healthy host — deliberately near-free on
# the target so the measurement isolates per-step dispatch cost, which is
# what the persistent-interpreter hypothesis is about. One step applies to
# the whole fleet before the next begins (barrier, as in a runbook).
REMEDIATION_STEPS = (
    "test -r /etc/passwd",
    "mkdir -p /tmp/remed.d",
    "grep -q '^root:' /etc/passwd",
    "date -u +%s > /tmp/remed.d/stamp",
    "test -w /tmp/remed.d",
    "echo ok > /tmp/remed.d/state",
    "cat /tmp/remed.d/state >/dev/null",
    "test -f /tmp/remed.d/state",
    "wc -l /etc/passwd",
    "echo done",
)


def remote_exec(cmd, sender=None):
    """Run `cmd` on the target, optionally streaming (stream_name, bytes) chunks.

    Returns (return_code, bytes_sent) after closing the sender, so a parent
    that sees the channel close knows the command finished.
    """
    import os
    import select
    import subprocess  # nosec B404

    # shell=True is the point: the probes are shell command strings, and this
    # runs on the target under the fleet's throwaway keys (nosec B602).
    proc = subprocess.Popen(  # nosec
        cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    fds = [proc.stdout, proc.stderr]
    names = {proc.stdout.fileno(): b"stdout", proc.stderr.fileno(): b"stderr"}
    sent = 0
    while fds:
        readable, _, _ = select.select(fds, [], [], 60.0)
        if not readable:  # silent for a minute: kill rather than hang forever
            proc.kill()
            break
        for f in readable:
            data = os.read(f.fileno(), 4096)
            if data:
                sent += len(data)
                if sender is not None:
                    sender.send((names[f.fileno()], data))
            else:
                fds.remove(f)
    rc = proc.wait()
    if sender is not None:
        sender.close()
    return rc, sent


def ssh_options(port, opts):
    """kwargs for router.ssh()."""
    options = SSH_ARGS
    if opts.check_host_keys == "accept":
        # Mitogen answers the host-key prompt itself over a PTY and omits
        # BatchMode for it. Our BatchMode=yes lands after mitogen's own bits,
        # so ssh refuses the prompt and accept fails closed — at N=2000 that
        # read as 2000/2000 HostKeyError with 0 keys recorded.
        options = tuple(o for o in options if o != "BatchMode=yes")
    args = [token for option in options for token in ("-o", option)]
    if opts.known_hosts_file:
        args += ["-o", "UserKnownHostsFile=" + opts.known_hosts_file]
        args += ["-o", "GlobalKnownHostsFile=/dev/null"]
    return {
        "hostname": "127.0.0.1",
        "port": port,
        "username": opts.user,
        "identity_file": str(Path(opts.key_dir) / "id_ed25519"),
        "check_host_keys": opts.check_host_keys,
        # mitogen.parent.ssh defaults python_path to 'python'; Alpine ships python3
        "python_path": opts.remote_python,
        "ssh_args": args,
    }


def drain(reply, timeout):
    """Wait for one call_async reply: (result, None) or (None, error class)."""
    try:
        return reply.get(timeout=timeout).unpickle(), None
    except mitogen.core.TimeoutError:
        return None, "Timeout"
    except Exception as error:  # CallError and friends carry the remote class
        return None, type(error).__name__


def drain_stream(recv, reply, budget):
    """Consume a streaming channel until the target closes it or budget lapses.

    Returns (chunks, received_bytes, streams, rc, error).
    """
    started = time.perf_counter()
    arrivals = []
    received = 0
    streams = {"stdout": 0, "stderr": 0}
    error = None
    while True:
        try:
            msg = recv.get(timeout=max(0.05, started + budget - time.perf_counter()))
        except mitogen.core.ChannelError:
            break  # target closed the sender: command finished
        except mitogen.core.TimeoutError:
            error = "stream timeout"
            break
        stream, data = msg.unpickle()
        arrivals.append(round(time.perf_counter() - started, 3))
        received += len(data)
        streams[stream.decode()] += len(data)
    rc, target_error = drain(reply, budget)
    return (
        {
            "wall_s": round(time.perf_counter() - started, 3),
            "arrivals_s": arrivals,
            "bytes": received,
            "streams": streams,
            "rc": rc,
            "error": error or target_error,
        },
        received,
        rc,
    )


def measure_stream(opts):
    """Phase A gate: one host, paced + bulk probes over the streaming channel."""
    import mitogen.master

    logging.basicConfig(level=logging.CRITICAL)
    broker = mitogen.master.Broker()
    router = mitogen.master.Router(broker)
    row = {"mode": "stream"}
    try:
        t0 = time.perf_counter()
        ctx = router.ssh(**ssh_options(opts.base_port, opts))
        row["connect_s"] = round(time.perf_counter() - t0, 3)

        for probe, cmd, budget in (
            ("paced", PACED_COMMAND, 30.0),
            ("bulk", BULK_COMMAND, 60.0),
        ):
            recv = mitogen.core.Receiver(router)
            reply = ctx.call_async(remote_exec, cmd, recv.to_sender())
            result, _, _ = drain_stream(recv, reply, budget)
            arrivals = result.pop("arrivals_s")
            deltas = [round(b - a, 3) for a, b in zip(arrivals, arrivals[1:], strict=False)]
            result["chunks"] = len(arrivals)
            result["first_chunk_s"] = arrivals[0] if arrivals else None
            result["last_chunk_s"] = arrivals[-1] if arrivals else None
            # Only the paced probe's spacing carries meaning; the bulk probe's
            # 1000+ near-zero deltas just bloat the JSON.
            if probe == "paced":
                result["interarrival_s"] = deltas
            row[probe] = result

        paced, bulk = row["paced"], row["bulk"]
        row["gate"] = {
            # Output must arrive spread across the command's lifetime, not
            # buffered to exit: 5 ticks spanning >= 3s.
            "incremental": bool(
                paced["chunks"] >= 5
                and paced["first_chunk_s"] is not None
                and paced["last_chunk_s"] - paced["first_chunk_s"] >= 3.0
            ),
            "stderr_separate": paced["streams"]["stderr"] > 0,
            # The target reports what it sent; the parent must have it all.
            "integrity": bool(bulk["bytes"] > 0 and bulk["bytes"] == bulk["rc"][1]),
            "return_codes": bool(
                paced["rc"] is not None
                and bulk["rc"] is not None
                and paced["rc"][0] == 0
                and bulk["rc"][0] == 0
            ),
        }
        row["gate"]["pass"] = all(row["gate"].values())
    finally:
        broker.shutdown()
        broker.join()
    return row


def _connect_all(router, count, opts):
    """Connect to N fleet ports concurrently: (contexts, error_class_counts)."""
    contexts = []
    errors = {}
    with ThreadPoolExecutor(max_workers=opts.connect_workers) as pool:
        futures = [
            pool.submit(router.ssh, **ssh_options(opts.base_port + i, opts)) for i in range(count)
        ]
        for future in futures:
            try:
                contexts.append(future.result())
            except Exception as error:
                name = type(error).__name__
                errors[name] = errors.get(name, 0) + 1
    return contexts, errors


def measure_fanout(count, opts):
    """Phase B criteria 1-2 at N: connect wall, then one command on all hosts."""
    import mitogen.master
    from scale_baseline import PeakSampler, _percentiles, _read_proc

    logging.basicConfig(level=logging.CRITICAL)
    broker = mitogen.master.Broker()
    router = mitogen.master.Router(broker)
    sampler = PeakSampler()
    sampler.start()
    row = {"n": count, "mode": "fanout"}

    try:
        t0 = time.perf_counter()
        contexts, errors = _connect_all(router, count, opts)
        row["t_connect_s"] = round(time.perf_counter() - t0, 3)
        sampler.sample()  # phase-boundary peak, even when the phase beats the interval
        row["conn"] = {"ready": len(contexts), "failed": sum(errors.values())}
        row["conn_error_classes"] = errors
        row["connect_workers"] = opts.connect_workers

        t1 = time.perf_counter()
        replies = [ctx.call_async(remote_exec, opts.command) for ctx in contexts]
        row["t_dispatch_s"] = round(time.perf_counter() - t1, 3)
        durations = []
        ok = nonzero = failed = 0
        run_errors = {}
        for reply in replies:
            started = time.perf_counter()
            result, error = drain(reply, opts.timeout)
            durations.append(round(time.perf_counter() - started, 4))
            if error:
                failed += 1
                run_errors[error] = run_errors.get(error, 0) + 1
            elif result[0] != 0:
                nonzero += 1
            else:
                ok += 1
        row["t_run_s"] = round(time.perf_counter() - t1, 3)
        row["run_timing_s"] = _percentiles(durations)
        row["run"] = {
            "ok": ok,
            "nonzero_rc": nonzero,
            "failed": failed,
            "error_classes": run_errors,
        }
        sampler.sample()
    finally:
        sampler.stop()
        broker.shutdown()
        broker.join()
        row["peaks"] = {
            "threads": sampler.peak_threads,
            "fds": sampler.peak_fds,
            "rss_kb": sampler.peak_rss_kb,
            "vm_hwm_kb": _read_proc("VmHWM"),
        }
    return row


def _remediate_mitogen(count, steps, opts):
    """Criterion 3, Mitogen half: connect once, then barrier-stepped calls."""
    import mitogen.master
    from scale_baseline import PeakSampler

    logging.basicConfig(level=logging.CRITICAL)
    broker = mitogen.master.Broker()
    router = mitogen.master.Router(broker)
    sampler = PeakSampler()
    sampler.start()
    row = {}
    try:
        t0 = time.perf_counter()
        contexts, errors = _connect_all(router, count, opts)
        row["t_connect_s"] = round(time.perf_counter() - t0, 3)
        row["conn"] = {"ready": len(contexts), "failed": sum(errors.values())}
        row["conn_error_classes"] = errors
        sampler.sample()

        walls = []
        ok = nonzero = failed = 0
        step_errors = {}
        for cmd in steps:
            t1 = time.perf_counter()
            replies = [ctx.call_async(remote_exec, cmd) for ctx in contexts]
            for reply in replies:
                result, error = drain(reply, opts.timeout)
                if error:
                    failed += 1
                    step_errors[error] = step_errors.get(error, 0) + 1
                elif result[0] != 0:
                    nonzero += 1
                else:
                    ok += 1
            walls.append(round(time.perf_counter() - t1, 4))
        row["t_steps_s"] = round(sum(walls), 4)
        row["step_walls_s"] = walls
        row["steps_result"] = {
            "ok": ok,
            "nonzero_rc": nonzero,
            "failed": failed,
            "error_classes": step_errors,
        }
        sampler.sample()
    finally:
        sampler.stop()
        broker.shutdown()
        broker.join()
        row["peaks"] = {
            "threads": sampler.peak_threads,
            "fds": sampler.peak_fds,
            "rss_kb": sampler.peak_rss_kb,
        }
    return row


def _remediate_paramiko(count, steps, opts):
    """Criterion 3, Paramiko half: RadSSH's own Cluster, product defaults."""
    import shutil
    import tempfile

    from scale_baseline import PeakSampler

    from radssh import config, ssh
    from radssh.authmgr import AuthManager

    logging.basicConfig(level=logging.CRITICAL)
    work = Path(tempfile.mkdtemp(prefix="remediate-"))  # nosec B108
    try:
        ssh_config = work / "ssh_config"
        ssh_config.write_text(
            "Host *\n"
            "    StrictHostKeyChecking no\n"
            "    UserKnownHostsFile /dev/null\n"
            "    BatchMode yes\n"
        )
        authfile = work / "authfile"
        authfile.write_text(f"keyfile|{Path(opts.key_dir) / 'id_ed25519'}\n")
        # read_auth_file refuses group/other-accessible authfiles, and
        # write_text leaves 0644 under a normal umask — chmod or the benchmark's
        # only credential is silently skipped and every host fails.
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
        hosts = [(f"{opts.user}@127.0.0.1:{opts.base_port + i}", None) for i in range(count)]
        auth = AuthManager(opts.user, auth_file=str(authfile))

        sampler = PeakSampler()
        sampler.start()
        row = {}
        try:
            t0 = time.perf_counter()
            cluster = ssh.Cluster(hosts, auth=auth, defaults=defaults)
            row["t_connect_s"] = round(time.perf_counter() - t0, 3)
            summary = cluster.connection_summary()
            row["conn"] = {
                "ready": summary[0],
                "failed": sum(summary[2:]),
                "summary": list(summary),
            }
            sampler.sample()

            walls = []
            ok = nonzero = failed = 0
            step_errors = {}
            for cmd in steps:
                t1 = time.perf_counter()
                results = cluster.run_command(cmd)
                walls.append(round(time.perf_counter() - t1, 4))
                for result in results.values():
                    if not result.completed:
                        failed += 1
                        name = type(result.result).__name__
                        step_errors[name] = step_errors.get(name, 0) + 1
                    elif getattr(result.result, "return_code", 0) != 0:
                        nonzero += 1
                    else:
                        ok += 1
            row["t_steps_s"] = round(sum(walls), 4)
            row["step_walls_s"] = walls
            row["steps_result"] = {
                "ok": ok,
                "nonzero_rc": nonzero,
                "failed": failed,
                "error_classes": step_errors,
            }
            sampler.sample()
        finally:
            cluster.close_connections()
            sampler.stop()
            row["peaks"] = {
                "threads": sampler.peak_threads,
                "fds": sampler.peak_fds,
                "rss_kb": sampler.peak_rss_kb,
            }
        return row
    finally:
        shutil.rmtree(work, ignore_errors=True)


def measure_remediate(count, opts):
    """Criterion 3: both back ends, same fleet, same steps, barrier semantics."""
    # Past 10 the idempotent script cycles (re-running a runbook), so --steps
    # 30 measures one session that acts three times over, not 30 new actions.
    steps = tuple(REMEDIATION_STEPS[i % len(REMEDIATION_STEPS)] for i in range(opts.steps))
    return {
        "mode": "remediate",
        "n": count,
        "steps": len(steps),
        "step_commands": list(steps),
        "mitogen": _remediate_mitogen(count, steps, opts),
        "paramiko": _remediate_paramiko(count, steps, opts),
    }


def worker_main(opts):
    try:
        if opts.mode == "stream":
            row = measure_stream(opts)
        elif opts.mode == "remediate":
            row = measure_remediate(opts.count, opts)
        else:
            row = measure_fanout(opts.count, opts)
    except Exception as error:  # surface worker failures as JSON, not tracebacks
        row = {"mode": opts.mode, "fatal": type(error).__name__, "detail": str(error)}
    print(json.dumps(row))


def spawn_worker(opts, count):
    argv = [
        sys.executable,
        os.path.abspath(__file__),
        "--worker-mode",
        opts.mode,
        "--base-port",
        str(opts.base_port),
        "--key-dir",
        opts.key_dir,
        "--user",
        opts.user,
        "--remote-python",
        opts.remote_python,
        "--command",
        opts.command,
        "--check-host-keys",
        opts.check_host_keys,
        "--connect-workers",
        str(opts.connect_workers),
        "--steps",
        str(opts.steps),
        "--timeout",
        str(opts.timeout),
    ]
    if opts.known_hosts_file:
        argv += ["--known-hosts-file", opts.known_hosts_file]
    if count is not None:
        argv += ["--worker", str(count)]
    # Each N runs in its own process so broker/child state never leaks between rows.
    return subprocess.run(  # nosec B603
        argv,
        capture_output=True,
        text=True,
        timeout=2 * opts.timeout + 600,
    )


def orchestrator_main(opts):
    counts = [None] if opts.mode == "stream" else opts.counts
    rows = []
    for count in counts:
        child = spawn_worker(opts, count)
        if child.returncode != 0:
            rows.append(
                {
                    "mode": opts.mode,
                    "n": count,
                    "fatal": "worker-exit-" + str(child.returncode),
                    "detail": (child.stderr or "")[-2000:],
                }
            )
        else:
            rows.append(json.loads(child.stdout.strip().splitlines()[-1]))
        print(json.dumps(rows[-1]), file=sys.stderr)
    print(json.dumps(rows, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["stream", "fanout", "remediate"], default="stream")
    parser.add_argument("--counts", type=int, nargs="+", default=[10, 100, 500, 1000])
    parser.add_argument(
        "--steps",
        type=int,
        default=10,
        help=f"remediation steps to run; past {len(REMEDIATION_STEPS)} the idempotent script cycles",
    )
    parser.add_argument("--worker", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--worker-mode", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--base-port", type=int, default=22000)
    parser.add_argument("--key-dir", default=str(DEFAULT_KEY_DIR))
    parser.add_argument("--user", default="root")
    parser.add_argument("--command", default="hostname")
    parser.add_argument(
        "--remote-python",
        default="python3",
        help="interpreter on the target (mitogen.parent.ssh defaults to 'python')",
    )
    parser.add_argument(
        "--check-host-keys",
        choices=["ignore", "enforce", "accept"],
        default="ignore",
    )
    parser.add_argument("--known-hosts-file", default=None)
    parser.add_argument("--connect-workers", type=int, default=32)
    parser.add_argument("--timeout", type=float, default=60.0)
    opts = parser.parse_args()
    # --worker-mode marks the worker process. Keying worker-ness on --worker
    # instead made stream mode (no count to pass) re-orchestrate itself and
    # spawn forever.
    if opts.worker_mode:
        opts.mode = opts.worker_mode
        opts.count = opts.worker if opts.worker is not None else 0
        worker_main(opts)
    else:
        orchestrator_main(opts)


if __name__ == "__main__":
    # Keeps the target's transfer of this file as __main__ free of side effects.
    main()
