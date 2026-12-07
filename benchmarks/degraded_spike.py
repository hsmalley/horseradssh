"""Criterion 4 fixtures: read-only /tmp and no writable space (06-mitogen-spike.md).

Records which back ends still execute a command on a degraded target, beyond
the no-Python fixture the default fleet image already covers. Two checks per
back end, per fixture:

  connect+true   the transport must still run a command (the criterion)
  write probe    100 KB into /tmp — expected to FAIL on the degraded fs
                 while the transport still executes it; rc is recorded,
                 not asserted

Fleet bring-up is a fixture, run it per doc:

    mkdir -p /tmp/horseradssh-bench/rotmp
    FLEET_NAME=horseradssh-tmp-ro WITH_PYTHON=1 \\
      EXTRA_MOUNTS="-v /tmp/horseradssh-bench/rotmp:/tmp:ro" \\
      ./benchmarks/sshd_fleet.sh up 5 23000
    uv run python benchmarks/degraded_spike.py --port 23000
    FLEET_NAME=horseradssh-tmp-ro ./benchmarks/sshd_fleet.sh down

    FLEET_NAME=horseradssh-tmp-full WITH_PYTHON=1 \\
      EXTRA_MOUNTS="--tmpfs /tmp:size=4096" \\
      ./benchmarks/sshd_fleet.sh up 5 23000
    uv run python benchmarks/degraded_spike.py --port 23000
    FLEET_NAME=horseradssh-tmp-full ./benchmarks/sshd_fleet.sh down

"Full disk" is simulated as a 4 KB tmpfs on /tmp. A completely full rootfs
is never simulated: rootless podman's container overlay lives on this host's
disk, so filling it would fill the machine. Label this honestly wherever the
numbers are quoted.

Usage:
    uv run python benchmarks/degraded_spike.py --port 23000

Emits one JSON document on stdout.
"""

import argparse
import json
import tempfile
from pathlib import Path

from hostkey_agent_spike import _run, mitogen_try, radssh_try
from mitogen_spike import DEFAULT_KEY_DIR

# Needs >4 KB of pages, so it cannot succeed on the tmp-full fixture no
# matter what else the tmpfs holds; on tmp-ro it hits EROFS immediately.
WRITE_PROBE = "head -c 100000 /dev/zero > /tmp/radssh-degraded-probe"


def python3_present(port):
    """Sanity: both fixtures ship python3, unlike the default image."""
    proc = _run(
        [
            "ssh",
            "-p",
            str(port),
            "-i",
            str(DEFAULT_KEY_DIR / "id_ed25519"),
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "UserKnownHostsFile=/dev/null",
            "-o",
            "BatchMode=yes",
            "-o",
            "ControlMaster=no",
            "-o",
            "ControlPath=none",
            "-o",
            "LogLevel=ERROR",
            "root@127.0.0.1",
            "command -v python3",
        ]
    )
    return proc.returncode == 0


def row(check_id, backend, expected, outcome, note=None):
    ran, cls, detail, rc = outcome
    # "execute" = the transport ran the command; rc is evidence, not a gate,
    # because a degraded filesystem is supposed to break the write itself.
    passed = bool(ran) if expected == "execute" else bool(ran and rc == 0)
    out = {
        "check": check_id,
        "backend": backend,
        "expected": expected,
        "executed": ran,
        "rc": rc,
        "error_class": cls,
        "detail": detail,
        "pass": passed,
    }
    if note:
        out["note"] = note
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=23000)
    parser.add_argument("--fixture", default="unknown", help="label recorded in the JSON")
    opts = parser.parse_args()

    identity = DEFAULT_KEY_DIR / "id_ed25519"
    rows = [
        {
            "check": "python3 in PATH (fixture sanity)",
            "backend": "target",
            "expected": "present",
            "present": python3_present(opts.port),
            "pass": python3_present(opts.port),
        }
    ]
    # Host keys aren't under test here (criterion 5 covered them): mitogen
    # gets ignore, RadSSH gets 'no', which records into a throwaway file.
    with tempfile.TemporaryDirectory(prefix="degraded-") as tmp:
        known = Path(tmp) / "known_hosts"
        known.write_text("")
        rows.append(
            row(
                "connect+true",
                "mitogen",
                "connect",
                mitogen_try(opts.port, "ignore", identity_file=identity),
            )
        )
        rows.append(row("connect+true", "paramiko", "connect", radssh_try(opts.port, "no", known)))
        rows.append(
            row(
                "write 100 KB to /tmp",
                "mitogen",
                "execute",
                mitogen_try(opts.port, "ignore", identity_file=identity, command=WRITE_PROBE),
            )
        )
        rows.append(
            row(
                "write 100 KB to /tmp",
                "paramiko",
                "execute",
                radssh_try(opts.port, "no", known, command=WRITE_PROBE),
            )
        )

    document = {
        "mode": "criterion4-fixture",
        "fixture": opts.fixture,
        "port": opts.port,
        "checks": rows,
        "pass": all(r["pass"] for r in rows),
        "passed": sum(1 for r in rows if r["pass"]),
        "total": len(rows),
    }
    print(json.dumps(document, indent=2))


if __name__ == "__main__":
    main()
