"""Criterion 5 spike: host-key and ssh-agent behavior (06-mitogen-spike.md).

Behavior checks, not timing: every row asserts one expectation against one
oracle (the OpenSSH client semantics RadSSH documents, and mitogen.ssh's own
mode mapping), and every host-key acceptance check is paired with a negative
control so a check that silently never fails cannot pass.

Two back ends, same fleet listener:

  mitogen   the OpenSSH-binary path (router.ssh with check_host_keys)
  paramiko  RadSSH's own Cluster, driven by ssh_config StrictHostKeyChecking

Matrix:
  enforce+correct   both must connect
  enforce+wrong     both must refuse (changed key)
  enforce+empty     both must refuse (unknown host)
  accept/accept-new empty file -> connects, records the key; a following
                    enforce/yes against the same file must connect (TOFU
                    round-trip proves the recorded entry is real)
  hashed entry      paramiko only: ssh-keygen -H file, then yes must connect
  agent-only        key in ssh-agent, no identity file: both must connect
  no-agent control  no key anywhere: both must refuse (proves the agent was
                    the credential, not a leftover file)

Usage:
    ./benchmarks/sshd_fleet.sh up 1000        # WITH_PYTHON=1 for mitogen
    uv run python benchmarks/hostkey_agent_spike.py

Emits one JSON document on stdout. Imports stay lean at module scope: this
file transfers to the target as __main__ when mitogen pickles remote_exec
from it (imported from mitogen_spike below).
"""

import argparse
import json
import logging
import os
import re
import shutil
import subprocess  # nosec B404
import tempfile
from pathlib import Path

from mitogen_spike import DEFAULT_KEY_DIR, remote_exec

FLEET_HOST = "127.0.0.1"


def _run(argv, timeout=10):
    return subprocess.run(  # nosec B603
        argv, capture_output=True, text=True, timeout=timeout
    )


def scan_host_key(port):
    """The listener's real ed25519 line, as ssh-keyscan records it."""
    proc = _run(["ssh-keyscan", "-T", "5", "-p", str(port), "-t", "ed25519", FLEET_HOST])
    for line in proc.stdout.splitlines():
        if line and not line.startswith("#"):
            return line
    raise RuntimeError(f"ssh-keyscan found no key on {port}: {proc.stderr.strip()}")


def wrong_host_key(port, workdir):
    """A same-type line for the same host/port that is not the fleet's key."""
    bad = workdir / "wrong_key"
    _run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(bad), "-q"])
    pub = (bad.with_suffix(".pub")).read_text().split()
    # Keep host and key type, replace the key material: a same-type wrong
    # key is the changed-key case, not an unknown-type case.
    return f"[{FLEET_HOST}]:{port} {pub[0]} {pub[1]}"


def start_agent(workdir):
    """Run a private ssh-agent holding the fleet key; returns cleanup fn."""
    proc = _run(["ssh-agent"], timeout=5)
    env = dict(re.findall(r"(\w+)=([^;]+);", proc.stdout))
    os.environ["SSH_AUTH_SOCK"] = env["SSH_AUTH_SOCK"]
    added = _run(["ssh-add", str(DEFAULT_KEY_DIR / "id_ed25519")], timeout=5)
    if added.returncode != 0:
        raise RuntimeError(f"ssh-add failed: {added.stderr.strip()}")

    def cleanup():
        _run(["ssh-agent", "-k"], timeout=5)
        os.environ.pop("SSH_AUTH_SOCK", None)

    return cleanup


def mitogen_try(port, check_mode, known_hosts_file=None, identity_file=None, command="true"):
    """One attempt on the OpenSSH-binary path: (ran, class, detail, rc).

    ran=True means the channel came up and the command executed; rc is its
    return code (nonzero still counts as executed — the degraded-fs probes
    run commands that are *supposed* to fail). ran=False means refused
    before any command ran.
    """
    import mitogen.master

    logging.basicConfig(level=logging.CRITICAL)
    # Deliberately not mitogen_spike.SSH_ARGS: its BatchMode and IdentitiesOnly
    # entries break two of these checks by construction. ssh_args land after
    # mitogen's own bits, so ours would override its choices.
    ssh_args = ["-o", "ControlMaster=no", "-o", "ControlPath=none"]
    if check_mode != "accept":
        # mitogen drops BatchMode when it allocates a PTY to answer the
        # host-key prompt; BatchMode=yes here would make 'ask' fail closed
        # and report HostKeyError for a perfectly acceptable host.
        ssh_args += ["-o", "BatchMode=yes"]
    if identity_file:
        # IdentitiesOnly with no -i excludes the agent entirely, so the
        # agent-only checks must not set it.
        ssh_args += ["-o", "IdentitiesOnly=yes"]
    if known_hosts_file:
        ssh_args += ["-o", f"UserKnownHostsFile={known_hosts_file}"]
        ssh_args += ["-o", "GlobalKnownHostsFile=/dev/null"]
    broker = mitogen.master.Broker()
    router = mitogen.master.Router(broker)
    try:
        kwargs = {
            "hostname": FLEET_HOST,
            "port": port,
            "username": "root",
            "check_host_keys": check_mode,
            "python_path": "python3",
            "ssh_args": ssh_args,
        }
        if identity_file:
            kwargs["identity_file"] = str(identity_file)
        ctx = router.ssh(**kwargs)
        # A connected context is not proof of a working channel: run one
        # command so an auth/bootstrap failure cannot read as success.
        rc, _ = ctx.call(remote_exec, command)
        return (True, None, None, rc)
    except Exception as error:
        return (False, type(error).__name__, str(error)[:300], None)
    finally:
        broker.shutdown()
        broker.join()


def radssh_try(port, strict_mode, known_hosts_file, agent=False, command="true"):
    """One attempt on RadSSH's own path: (ran, class, detail, rc)."""
    from radssh import config, ssh
    from radssh.authmgr import AuthManager

    logging.basicConfig(level=logging.CRITICAL)
    workdir = Path(tempfile.mkdtemp(prefix="hostkey-"))
    try:
        ssh_config = workdir / "ssh_config"
        ssh_config.write_text(
            "Host *\n"
            f"    StrictHostKeyChecking {strict_mode}\n"
            f"    UserKnownHostsFile {known_hosts_file}\n"
            "    GlobalKnownHostsFile /dev/null\n"
            "    BatchMode yes\n"
        )
        authfile = workdir / "authfile"
        authfile.write_text("" if agent else f"keyfile|{DEFAULT_KEY_DIR / 'id_ed25519'}\n")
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
        label = f"root@{FLEET_HOST}:{port}"
        auth = AuthManager("root", auth_file=str(authfile))
        try:
            cluster = ssh.Cluster([(label, None)], auth=auth, defaults=defaults)
        except Exception as error:
            return (False, type(error).__name__, str(error)[:300], None)
        try:
            value = cluster.connections.get(label)
            if value is None or not hasattr(value, "is_active"):
                detail = "" if value is None else f"{type(value).__name__}: {value}"
                cls = type(value).__name__ if value is not None else "NoConnection"
                return (False, cls, detail[:300], None)
            if not value.is_active():
                return (False, "InactiveConnection", "", None)
            results = cluster.run_command(command)
            summary = results.get(label)
            if summary is not None and summary.completed:
                rc = getattr(summary.result, "return_code", 0)
                if rc is None:
                    # run_command leaves return_code None when the transport
                    # was never authenticated: the dispatch completed but the
                    # command never ran remotely. Not an execution.
                    status = getattr(summary.result, "status", "")
                    return (False, "NotExecuted", str(status)[:200], None)
                return (True, None, None, rc)
            return (False, "NoResult", "", None)
        finally:
            cluster.close_connections()
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def check(check_id, backend, expected, outcome):
    ran, cls, detail, rc = outcome
    passed = bool(ran and rc == 0) if expected == "connect" else not ran
    return {
        "check": check_id,
        "backend": backend,
        "expected": expected,
        "connected": ran,
        "rc": rc,
        "error_class": cls,
        "detail": detail,
        "pass": passed,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=22000)
    opts = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="crit5-") as tmp:
        workdir = Path(tmp)
        correct = scan_host_key(opts.port)
        wrong = wrong_host_key(opts.port, workdir)

        def write(name, *lines):
            path = workdir / name
            path.write_text("".join(line + "\n" for line in lines))
            return path

        correct_file = write("known_correct", correct)
        wrong_file = write("known_wrong", wrong)
        empty_file = write("known_empty")
        hashed_file = write("known_hashed", correct)
        _run(["ssh-keygen", "-H", "-f", str(hashed_file)])
        (workdir / "known_hashed.old").unlink(missing_ok=True)

        rows = []
        identity = DEFAULT_KEY_DIR / "id_ed25519"

        # --- host keys, mitogen (OpenSSH binary) -------------------------
        rows.append(
            check(
                "enforce+correct",
                "mitogen",
                "connect",
                mitogen_try(opts.port, "enforce", correct_file, identity),
            )
        )
        rows.append(
            check(
                "enforce+wrong",
                "mitogen",
                "refuse",
                mitogen_try(opts.port, "enforce", wrong_file, identity),
            )
        )
        rows.append(
            check(
                "enforce+empty",
                "mitogen",
                "refuse",
                mitogen_try(opts.port, "enforce", empty_file, identity),
            )
        )
        rows.append(
            check(
                "enforce+hashed entry",
                "mitogen",
                "connect",
                mitogen_try(opts.port, "enforce", hashed_file, identity),
            )
        )
        tofu_file = workdir / "known_tofu"
        tofu_file.write_text("")
        accept = mitogen_try(opts.port, "accept", tofu_file, identity)
        recorded = str(opts.port) in tofu_file.read_text() if tofu_file.exists() else False
        rows.append(
            {
                "check": "accept+empty records key",
                "backend": "mitogen",
                "expected": "connect+record",
                "connected": accept[0],
                "error_class": accept[1],
                "detail": accept[2],
                "recorded": recorded,
                "pass": bool(accept[0] and recorded),
            }
        )
        rows.append(
            check(
                "accept then enforce",
                "mitogen",
                "connect",
                mitogen_try(opts.port, "enforce", tofu_file, identity),
            )
        )

        # --- host keys, radssh (paramiko path) ---------------------------
        rows.append(
            check("yes+correct", "paramiko", "connect", radssh_try(opts.port, "yes", correct_file))
        )
        rows.append(
            check("yes+wrong", "paramiko", "refuse", radssh_try(opts.port, "yes", wrong_file))
        )
        rows.append(
            check("yes+empty", "paramiko", "refuse", radssh_try(opts.port, "yes", empty_file))
        )
        tofu_p = workdir / "known_tofu_p"
        tofu_p.write_text("")
        anew = radssh_try(opts.port, "accept-new", tofu_p)
        recorded_p = str(opts.port) in tofu_p.read_text() if tofu_p.exists() else False
        rows.append(
            {
                "check": "accept-new records key",
                "backend": "paramiko",
                "expected": "connect+record",
                "connected": anew[0],
                "error_class": anew[1],
                "detail": anew[2],
                "recorded": recorded_p,
                "pass": bool(anew[0] and recorded_p),
            }
        )
        rows.append(
            check(
                "accept-new then yes", "paramiko", "connect", radssh_try(opts.port, "yes", tofu_p)
            )
        )
        rows.append(
            check(
                "yes+hashed entry", "paramiko", "connect", radssh_try(opts.port, "yes", hashed_file)
            )
        )

        # --- ssh-agent ---------------------------------------------------
        cleanup = start_agent(workdir)
        try:
            rows.append(
                check(
                    "agent-only, no identity file",
                    "mitogen",
                    "connect",
                    mitogen_try(opts.port, "enforce", correct_file, identity_file=None),
                )
            )
            rows.append(
                check(
                    "agent-only, no identity file",
                    "paramiko",
                    "connect",
                    radssh_try(opts.port, "yes", correct_file, agent=True),
                )
            )
        finally:
            cleanup()
        # Negative control: no agent, no key file. If these "connect", the
        # positive rows above prove nothing.
        rows.append(
            check(
                "no agent, no key",
                "mitogen",
                "refuse",
                mitogen_try(opts.port, "enforce", correct_file, identity_file=None),
            )
        )
        rows.append(
            check(
                "no agent, no key",
                "paramiko",
                "refuse",
                radssh_try(opts.port, "yes", correct_file, agent=True),
            )
        )

    document = {
        "mode": "criterion5",
        "port": opts.port,
        "checks": rows,
        "pass": all(row["pass"] for row in rows),
        "passed": sum(1 for row in rows if row["pass"]),
        "total": len(rows),
    }
    print(json.dumps(document, indent=2))


if __name__ == "__main__":
    main()
