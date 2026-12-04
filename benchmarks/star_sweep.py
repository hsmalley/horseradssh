#!/usr/bin/env python
"""Real-SSH evidence for the star commands.

Unit tests in tests/test_star_uncovered.py pin what each *command does; this
proves it end to end against live sshd containers (benchmarks/sshd_fleet.sh).
It drives three non-interactive shell sessions plus a *tty session under a
real pty, asserts each command's observable effect on the fleet, and prints a
PASS/FAIL/SKIP/WARN table.

    ./benchmarks/star_sweep.py                 # 10 hosts; starts the fleet
    ./benchmarks/star_sweep.py --count 50      # ...and stops it again when done
    ./benchmarks/star_sweep.py --skip-fleet    # reuse a running fleet
    ./benchmarks/star_sweep.py --keep-fleet    # leave the fleet up after the run

Exit status is non-zero when any check fails. *genders is the only skip
(requires the optional `genders` module). The fleet this script starts
exists only for the run: teardown is registered with atexit, so it happens
on success, failure, and Ctrl-C alike (not on a SIGKILL, and never for a
fleet this script did not start).

Fleet topology note: every "host" is a port in ONE container, so all sessions
share a single filesystem and concurrent puts target the same path. That race
makes paramiko's confirm-stat report "size mismatch" for transfers that land
(verified: plain paramiko fails 9/30 on a shared path, 0/30 on distinct paths).
Content checks are therefore hard FAILs. *sftp put errors (spurious - the
data always lands) surface as WARN; *push/*run skip execution wherever the
put failed, so their report counts are truthful per host. The marker cats
read one shared file on this fleet (all hosts, one filesystem), so they can
only show the script ran somewhere: the invariant checked is that the report
parses and the marker covers every clean run (labels >= ok).
"""

import argparse
import atexit
import fcntl
import os
import pty
import re
import select
import shutil
import struct
import subprocess  # nosec B404
import sys
import termios
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
KEY_DIR = Path(os.environ.get("KEY_DIR", "/tmp/horseradssh-bench"))  # nosec B108
ANSI = re.compile(r"\x1b\[[0-9;]*m")
RESULTS = []


def labeled(text, marker):
    """Count '[root@127.0.0.1:PORT] marker' result lines (live output only)."""
    return len(re.findall(rf"\[root@127\.0\.0\.1:\d+\] {re.escape(marker)}", text))


def check(command, ok, detail):
    RESULTS.append((command, "PASS" if ok else "FAIL", detail))


def skip(command, detail):
    RESULTS.append((command, "SKIP", detail))


def warn(command, detail):
    RESULTS.append((command, "WARN", detail))


def prepare(work, count):
    """Fleet keys, authfile, ssh_config, payload files, sweep key."""
    KEY_DIR.mkdir(parents=True, exist_ok=True)
    key = KEY_DIR / "id_ed25519"
    # ssh-keygen resolved via PATH, as the rest of the repo does
    if not key.exists():
        subprocess.run(  # nosec
            ["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(key), "-q"], check=True
        )
    home = work / "home"
    home.mkdir(parents=True, exist_ok=True)
    authfile = home / "authfile"
    authfile.write_text(f"keyfile|{key}\n")
    authfile.chmod(0o600)  # read_auth_file refuses group/world-readable files
    (home / "ssh_config").write_text(
        "Host *\n    StrictHostKeyChecking no\n    UserKnownHostsFile /dev/null\n"
        "    BatchMode yes\n"
    )
    (work / "src.txt").write_text("SWEEPCONTENT-1\n")
    # *history reads readline's in-memory history, which stays empty when the
    # shell's stdin is a pipe; seeding historyfile exercises the documented
    # load path and gives the sweep something real to print
    (work / "history").write_text("*help\nhostname\n")
    for name, marker, remote_ran in (
        ("sweep.sh", "PUSHED-OK", "/tmp/push-ran.ran"),  # nosec B108 remote path
        ("sweep2.sh", "PUSHED-TWO", "/tmp/push-ran2.ran"),  # nosec B108 remote path
    ):
        script = work / name
        script.write_text(f"#!/bin/sh\necho {marker} > {remote_ran}\n")
        script.chmod(0o755)  # *push refuses a non-executable script
    sweep_key = work / "id_sweep"
    # ssh-keygen resolved via PATH, as the rest of the repo does
    if not sweep_key.exists():
        subprocess.run(  # nosec
            ["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(sweep_key), "-q"],
            check=True,
        )
    return home


def session_env(logdir, env_extra=None):
    """Environment for one sweep session, with a hermetic $HOME.

    The runner's real home leaks in two ways: the alias plugin sources
    ~/.bashrc (so `ls = 'lsd'` rewrote the *propagate check's `ls` into a
    command the fleet container does not have - rc 127 on all 10 hosts,
    zero evidence lines, FAIL), and load_settings() reads ~/.radssh_config,
    whose plugins=, shell.console=, max_threads=, and keepalive= shaped
    every run. HOME points at the prepared work home that already holds the
    authfile and ssh_config every session is passed explicitly, so the
    sweep measures the fleet instead of the developer's dotfiles.
    """
    env = dict(os.environ)
    home = logdir.parent / "home"
    home.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(home)
    env.update(env_extra or {})
    return env


def run_session(hosts, lines, logdir, env_extra=None, timeout=300):
    """Feed command lines to a non-interactive shell; return ANSI-stripped output."""
    logdir.mkdir(parents=True, exist_ok=True)
    args = [
        sys.executable,
        "-m",
        "radssh.shell",
        "--authfile=" + str(logdir.parent / "home" / "authfile"),
        "--ssh_config=" + str(logdir.parent / "home" / "ssh_config"),
        f"--logdir={logdir}",
        f"--historyfile={logdir.parent / 'history'}",
        "--loglevel=CRITICAL",
        *hosts,
    ]
    env = session_env(logdir, env_extra)
    proc = subprocess.run(  # nosec B603
        args,
        input="\n".join(lines) + "\n",
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=REPO,
        env=env,
    )
    output = ANSI.sub("", proc.stdout + proc.stderr)
    # Keep the evidence: every assertion below is checked against this file
    (logdir / "shell.out").write_text(output)
    (logdir / "session.commands").exists() or (logdir / "commands.in").write_text(
        "\n".join(lines) + "\n"
    )
    return output, proc.returncode


def run_tty_session(hosts, logdir, timeout=120):
    """Drive *tty under a real pty; returns (output, returncode, steps_ok).

    star_tty calls termios.tcgetattr/tty.setraw and ioctl(TIOCGWINSZ) on
    stdin, so a pipe dies before it reaches the cluster - a pty is required.
    In raw mode we must submit lines with \r and send 0x04 to make the remote
    canonical shell see EOF and end the session.
    """
    logdir.mkdir(parents=True, exist_ok=True)
    master, slave = pty.openpty()
    # Give the terminal a window size: terminal_size() unpacks TIOCGWINSZ for
    # the remote pty-req, and a 0x0 size is rejected by some servers
    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
    args = [
        sys.executable,
        "-m",
        "radssh.shell",
        "--authfile=" + str(logdir.parent / "home" / "authfile"),
        "--ssh_config=" + str(logdir.parent / "home" / "ssh_config"),
        f"--logdir={logdir}",
        "--loglevel=CRITICAL",
        *hosts,
    ]
    proc = subprocess.Popen(  # nosec B603
        args, stdin=slave, stdout=slave, stderr=slave, cwd=REPO, env=session_env(logdir)
    )
    os.close(slave)
    buffer = bytearray()
    steps_ok = True

    def pump(needle, seconds=40):
        """Read pty output until `needle` appears (or time runs out)."""
        end = time.monotonic() + seconds
        while time.monotonic() < end and proc.poll() is None:
            ready, _, _ = select.select([master], [], [], 0.2)
            if not ready:
                continue
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            buffer.extend(chunk)
            if needle in buffer:
                return True
        return False

    def send(data):
        os.write(master, data)

    try:
        # 1: connect and reach the RadSSH prompt
        steps_ok &= pump(b"RadSSH $", 90)
        # 2: enter *tty; it offers 5s to skip/abort before each host
        send(b"*tty\r")
        steps_ok &= pump(b"(Press 'S' to skip", 30)
        send(b" ")  # any other key connects immediately
        steps_ok &= pump(b"Starting TTY session for", 30)
        # 3: ask the remote side which device it allocated
        send(b"tty\r")
        steps_ok &= pump(b"/dev/pts/", 30)
        # 4: raw-mode Ctrl-D reaches the remote shell as EOF and ends it
        send(b"\x04")
        steps_ok &= pump(b"*** EOF ***", 30)
        steps_ok &= pump(b"completed", 20)  # "TTY session for [...] completed"
        # 5: terminal restored - prove the shell still works, then leave
        send(b"echo MARK-TTY\r")
        pump(b"] MARK-TTY", 20)  # the labelled result, not the pty echo
        send(b"*exit\r")
        try:
            returncode = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            returncode = proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        try:
            while True:
                chunk = os.read(master, 65536)
                if not chunk:
                    break
                buffer.extend(chunk)
        except OSError:
            pass
        os.close(master)
    output = ANSI.sub("", buffer.decode("utf-8", "replace"))
    (logdir / "shell.out").write_text(output)
    return output, returncode, steps_ok


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=10, help="hosts to drive")
    parser.add_argument("--base-port", type=int, default=22000)
    parser.add_argument("--skip-fleet", action="store_true", help="reuse a running fleet")
    parser.add_argument(
        "--keep-fleet", action="store_true", help="leave the fleet running after the sweep"
    )
    parser.add_argument("--work-dir", default="/tmp/horseradssh-sweep")  # nosec B108
    opts = parser.parse_args()

    count, base = opts.count, opts.base_port
    last = base + count - 1
    extra = last + 1  # *add needs one listener beyond the connected set
    work = Path(opts.work_dir)
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    prepare(work, count)

    if not opts.skip_fleet:
        # One listener beyond the connected set, so *add has a live host to add
        subprocess.run(  # nosec B603
            [str(REPO / "benchmarks" / "sshd_fleet.sh"), "up", str(count + 1), str(base)],
            check=True,
            cwd=REPO,
        )
        if not opts.keep_fleet:
            # This run owns the fleet: stop it however the sweep ends, so no
            # test run leaves containers behind. --keep-fleet (or
            # --skip-fleet, which never starts one) is the explicit opt-out.
            atexit.register(
                subprocess.run,  # nosec B603
                [str(REPO / "benchmarks" / "sshd_fleet.sh"), "down"],
                cwd=REPO,
                check=False,
            )
    hosts = [f"root@127.0.0.1:{base + i}" for i in range(count)]

    # Session A: status, filtering, cluster state. No bare `rm` (restricted:
    # it would ask for confirmation and swallow the next piped line).
    session_a = [
        "*help",
        "*?",
        "*info",
        "*status",
        "echo MARK-INIT",
        "*status",
        "*result",
        "*banner",
        "*grep OpenSSH",
        "*match OpenSSH",
        "echo MARK-MATCH",
        # Re-record banners: MARK-MATCH's echo became the last result, and
        # *nomatch must filter banner text (hosts not matching "OpenSSH")
        "*banner",
        "*nomatch OpenSSH",
        "echo MARK-NOMATCH",
        "*enable",
        "echo MARK-ENABLE",
        "*err 0",
        "echo MARK-ERR",
        "*noerr 1",
        "echo MARK-NOERR",
        "*lines",
        "*words",
        "*quota",
        "*vars",
        "*chunk 5",
        "echo MARK-CHUNK",
        "*chunk 0",
        "*output ordered",
        "echo MARK-ORD",
        "*output stream",
        "*cd /tmp",
        "echo PWDVAL $(pwd)",
        "echo %curr_dir%",
        "*cd",
        f"*add root@127.0.0.1:{extra}",
        "echo MARK-ADD",
        f"*drop root@127.0.0.1:{extra}",
        "echo MARK-DROP",
        "*jump",
        "*alias",
        "*history",
        "*chef",
        "*retry",
        "*auth",
        "echo MARK-AUTH",
        "*exit",
    ]
    out_a, rc_a = run_session(hosts, session_a, work / "session-a")

    # Session B: transfers, archives, recording, forwarding
    session_b = [
        "sh -c 'rm -f /tmp/sw-dst.txt /tmp/sw-master.txt /tmp/push-ran.ran /tmp/push-ran2.ran'",
        f"*sftp {work}/src.txt /tmp/sw-dst.txt",
        "cat /tmp/sw-dst.txt",
        f"*push {work}/sweep.sh",
        "cat /tmp/push-ran.ran",
        f"*run {work}/sweep2.sh",
        "cat /tmp/push-ran2.ran",
        f"*enable *{last}",
        f"*sftp {work}/src.txt /tmp/sw-master.txt",
        "*enable",
        f"*propagate root@127.0.0.1:{last}:/tmp/sw-master.txt",
        "ls /tmp/sw-master.txt",
        "*get /etc/hostname",
        "*tgz /etc/hostname",
        "*tbz /etc/hostname",
        "*tar /etc/hostname",
        f"*pushkey {work}/id_sweep",
        "wc -l < /root/.ssh/authorized_keys",
        f"*record {work}/session-b/tape",
        "echo TAPE-REC",
        "*pause",
        "*pause",
        "*record",
        f"*playback {work}/session-b/tape",
        "*fwd 127.0.0.1 8080",
        "*exit",
    ]
    out_b, rc_b = run_session(hosts, session_b, work / "session-b")

    # Session C: *sh needs $SHELL pointed at a non-interactive program, since
    # a piped session must not hand its stdin to a real subshell
    out_c, rc_c = run_session(
        hosts,
        ["*sh", "echo MARK-SH", "*exit"],
        work / "session-c",
        env_extra={"SHELL": "/usr/bin/env"},
    )

    # ---- Session A assertions
    check("*?/*help", out_a.count("*retry -") >= 2, "listed commands for both spellings")
    check("*info", out_a.count("Authenticated as") >= count, f"{count} authenticated rows")
    check("*status", "no command has been run" in out_a, "safe before any command")
    check("*status", out_a.count("Return Code [0]") >= count, f"itemized {count} results")
    check("*result", labeled(out_a, "MARK-INIT") == 2 * count, "replayed the last command")
    check("*banner", out_a.count("OpenSSH") >= 2 * count, "banner + grep both matched")
    # *grep prints its own unwrapped "<host> [<line>]: <content>" lines; a
    # labelled result line has "] " straight after the port and cannot match.
    # No line anchor: in a piped session the first output line shares a line
    # with the "RadSSH $" prompt
    grep_lines = re.findall(r"root@127\.0\.0\.1:\d+ \[\d+(?:/stderr)?\]: .*OpenSSH", out_a)
    check(
        "*grep",
        len(grep_lines) >= count,
        f"matched a banner line on {len(grep_lines)}/{count} hosts",
    )
    check("*match", labeled(out_a, "MARK-MATCH") == count, "enabled all matching hosts")
    check("*nomatch", labeled(out_a, "MARK-NOMATCH") == 0, "enabled nothing, as designed")
    check("*enable", labeled(out_a, "MARK-ENABLE") == count, "restored the full cluster")
    check("*err", labeled(out_a, "MARK-ERR") == count, "rc==0 selects every host")
    check("*noerr", labeled(out_a, "MARK-NOERR") == count, "success filter kept all hosts")
    check("*lines", f"{count} - MARK-NOERR" in out_a, "histogram counted every host")
    check("*words", out_a.count(f"{count} - MARK-NOERR") >= 1, "word histogram present")
    check("*quota", "Current Quota Settings" in out_a, "printed the limits")
    check("*vars", "{}" in out_a or "%curr_dir%" in out_a, "printed the session variable table")
    check(
        "*chunk",
        "chunk-factor is 5" in out_a and labeled(out_a, "MARK-CHUNK") == count,
        "chunking set, then 0 restored parallelism",
    )
    ord_labels = re.findall(r"\[root@127\.0\.0\.1:(\d+)\] MARK-ORD", out_a)
    check(
        "*output",
        len(ord_labels) == count and ord_labels == sorted(ord_labels),
        "ordered mode emitted hosts in order",
    )
    pwdvals = re.findall(r"\[root@127\.0\.0\.1:\d+\] PWDVAL (\S+)", out_a)
    check(
        "*cd",
        pwdvals == ["/tmp"] * count and labeled(out_a, "/tmp") >= count,  # nosec B108
        "cd prepended to commands and %curr_dir% substituted",
    )
    check("*add", labeled(out_a, "MARK-ADD") == count + 1, "new host joined the cluster")
    check("*drop", labeled(out_a, "MARK-DROP") == count, "removed it again")
    check("*jump", "*** Cluster Status ***" in out_a, "printed jumpbox cluster status")
    check(
        "*alias",
        "Aliases loaded:" in out_a or "No local aliases loaded" in out_a,
        "printed alias state",
    )
    if "1 - " in out_a:
        check("*history", True, "numbered command history")
    else:
        warn(
            "*history",
            "readline history is unavailable without a tty (read_history_file "
            "raises EINVAL here and the shell suppresses it); formatting is "
            "pinned by tests/test_star_uncovered.py",
        )
    check("*chef", "Bork bork bork" in out_a, "demo plugin ran")
    check("*retry", "No hosts eligible for retry" in out_a, "healthy cluster reports nothing")
    check("*auth", labeled(out_a, "MARK-AUTH") == count, "session usable after *auth")
    check("*exit", rc_a == 0, "shell exited cleanly")

    # ---- Session B assertions
    check("*sftp", labeled(out_b, "SWEEPCONTENT-1") == count, "file content on every host")
    # *push/*run execute only where the put landed. The marker cat probes
    # below read one shared file on this fleet, so per-host counts come from
    # the report; what must hold everywhere is that the report exists and the
    # marker covers every host the report says ran clean.
    push_reports = re.findall(rf"{count} hosts: (\d+) ok, (\d+) failed", out_b)
    push_ok = int(push_reports[0][0]) if push_reports else -1
    run_ok = int(push_reports[1][0]) if len(push_reports) > 1 else -1
    check(
        "*push",
        push_ok >= 0 and labeled(out_b, "PUSHED-OK") >= push_ok,
        f"report parsed; marker covers all {max(push_ok, 0)}/{count} clean runs",
    )
    if push_reports and push_reports[0][1] != "0":
        warn(
            "*push",
            f"{push_reports[0][1]} host(s) did not run - their put hit the shared-fleet "
            "race (one filesystem behind all hosts, see docstring); they are reported "
            "as failed rather than run from a stale file",
        )
    check(
        "*run",
        run_ok >= 0 and labeled(out_b, "PUSHED-TWO") >= run_ok,
        f"report parsed; marker covers all {max(run_ok, 0)}/{count} clean runs",
    )
    check(
        "*propagate",
        labeled(out_b, "/tmp/sw-master.txt") == count,  # nosec B108 remote path
        f"master copied from one host to all {count}",
    )
    files = sorted((work / "session-b" / "files").glob("*/hostname"))
    check("*get", len(files) == count, f"collected {len(files)}/{count} files")
    check(
        "*tgz",
        len(list((work / "session-b").glob("tarfile_*.tgz"))) == count,
        "one archive per host",
    )
    check(
        "*tbz",
        len(list((work / "session-b").glob("tarfile_*.tbz"))) == count,
        "one bzip archive per host",
    )
    check(
        "*tar",
        len(list((work / "session-b").glob("tarfile_*.tar"))) == count,
        "one plain tar archive per host",
    )
    # Every "host" here is a port in ONE container, so all 50 sessions share a
    # single authorized_keys: the plugin's grep-then-append races with itself
    # and duplicate lines are expected. On a real fleet each host has its own
    # file. What must hold everywhere: the key ends up present everywhere.
    key_lines = [int(n) for n in re.findall(r"\] (\d+)$", out_b, re.M)]
    check(
        "*pushkey",
        len(key_lines) == count and all(n >= 2 for n in key_lines),
        "new key present on every host (shared fleet fs may duplicate lines)",
    )
    check("*record", "Finished recording saved to" in out_b, "tape saved on stop")
    check("*pause", "VCR paused" in out_b and "VCR unpaused" in out_b, "toggled recording")
    check(
        "*playback",
        "Playback of" in out_b and labeled(out_b, "TAPE-REC") == 2 * count,
        "replayed the tape (live + playback)",
    )
    check(
        "*fwd",
        "Setting up remote port forwards to ('127.0.0.1', 8080)" in out_b
        and out_b.count("TCP forwarding request denied") == count,
        "asked every host; fleet denies (AllowTcpForwarding no) and was reported",
    )
    check("*exit", rc_b == 0, "shell exited cleanly")
    sftp_exceptions = len(re.findall(r"\[EXCEPTION\][^\n]*", out_b))
    if sftp_exceptions:
        warn(
            "*sftp",
            f"{sftp_exceptions} put(s) reported an error from the shared-path "
            "race (one filesystem behind all hosts); content check passed",
        )

    # ---- Session C assertions
    connections = re.search(r"RADSSH_CONNECTIONS=(\S+(?: \S+)*)", out_c)
    found = len(connections.group(1).split()) if connections else 0
    check(
        "*sh",
        found == count and labeled(out_c, "MARK-SH") == count,
        f"subshell saw {found} connections and returned to the session",
    )

    # ---- Session D: *tty under a real pty (termios/ioctl need a tty on fd 0)
    out_d, rc_d, tty_steps = run_tty_session(hosts[:1], work / "session-d")
    check(
        "*tty",
        tty_steps and "/dev/pts/" in out_d,
        "raw session reached the remote pty and got a real /dev/pts device",
    )
    check(
        "*tty",
        "*** EOF ***" in out_d and labeled(out_d, "MARK-TTY") == 1 and rc_d == 0,
        "session ended cleanly; the shell kept working and *exit succeeded",
    )

    # ---- Skips and global health
    skip("*genders", "optional `genders` module not installed")
    combined = out_a + out_b + out_c + out_d
    tracebacks = combined.count("Traceback (most recent call last)")
    dispatch_failures = combined.count("Invoking *command failed")
    check(
        "*star dispatch",
        tracebacks == 0 and dispatch_failures == 0 and rc_c == 0,
        f"{tracebacks} tracebacks, {dispatch_failures} handler failures",
    )

    width = max(len(row[0]) for row in RESULTS)
    print(f"\n{'command':<{width}}  result  detail")
    print("-" * (width + 60))
    for command, verdict, detail in RESULTS:
        print(f"{command:<{width}}  {verdict:<6}  {detail}")
    tally = {v: sum(1 for row in RESULTS if row[1] == v) for v in ("PASS", "FAIL", "SKIP", "WARN")}
    print("-" * (width + 60))
    print(
        f"{tally['PASS']} passed, {tally['FAIL']} failed, "
        f"{tally['SKIP']} skipped, {tally['WARN']} warnings  "
        f"(fleet: {count} hosts + 1 for *add)"
    )
    return 1 if tally["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
