#
# Copyright (c) 2014, 2016, 2018, 2020 LexisNexis Risk Data Management Inc.
#
# This file is part of the RadSSH software package.
#
# RadSSH is free software, released under the Revised BSD License. You are
# permitted to use, modify, and/or redistribute this software according to
# the terms contained in the file LICENSE.txt
#

"""Target-side helpers for the optional Mitogen back end.

This module is imported ON THE TARGET: the master calls into it through a
Mitogen context, which transfers this file's source to the remote
interpreter. Everything at module scope therefore runs on the target, so:

- stdlib only, no imports from RadSSH (the target has no RadSSH installed);
- no side effects beyond the imports themselves.

A Mitogen context runs one call at a time (`mitogen.core.Router._invoke`
executes a call inline), so start_command() returns as soon as the process
exists and hands the streaming to a worker thread. A call that waited for
the command would block every later call to this target - including the
terminate the master sends on an abort or a quota cut.

Chunks sent back on the streaming channel:

    (b"stdout",  <bytes>)               as output arrives
    (b"stderr",  <bytes>)               as output arrives
    (b"rc",      <exit status>)         last thing before the close
    (b"error",   <text>)                instead of rc, if streaming failed

The reply to the call itself is the process id, so the master knows what to
signal before the first byte of output arrives. The sender is closed in a
`finally`, so a target-side failure still ends the stream: the master reads
the error from the (b"error", ...) chunk instead of waiting on a channel
that never closes.
"""

import contextlib
import threading
from typing import IO, Any, cast


def start_command(cmd: str, sender: Any = None, stdin: bytes | None = None) -> int:
    """Start cmd through this target's shell in a worker thread; return its pid.

    shell=True is the point: cmd is a shell command string, exactly what the
    paramiko path hands to the channel's exec.

    `start_new_session` gives the command its own process group, so
    terminate_group() can stop a whole pipeline when a command is aborted or
    cut by a quota, without touching the Mitogen interpreter that spawned it.

    stdin is written by the worker, then closed: this back end has no
    interactive stdin, and closing gives a command that reads one an EOF
    instead of a hang.
    """
    import subprocess  # nosec B404

    try:
        proc = subprocess.Popen(  # nosec B602 - shell=True is the documented contract
            cmd,
            shell=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except Exception:
        # The call is about to fail, and the master is waiting on this
        # stream: end it, so the failure arrives as the reply rather than
        # as a channel that never closes
        if sender is not None:
            with contextlib.suppress(Exception):
                sender.close()
        raise
    worker = threading.Thread(target=_stream, args=(proc, sender, stdin), daemon=True)
    worker.start()
    return proc.pid


def _stream(proc: Any, sender: Any, stdin: bytes | None) -> None:
    """Worker thread: write stdin, stream both pipes, then report the status.

    Sending is safe from this thread: Context.send defers to the child's
    broker thread. Nothing follows the close, and the close itself is best
    effort - a dead context ends the stream by disconnecting anyway.
    """
    import os
    import select

    try:
        # stdin=PIPE/stdout=PIPE/stderr=PIPE always yield the three pipes;
        # Popen's typing still calls each one optional
        stdin_w = cast("IO[bytes]", proc.stdin)
        stdout_r = cast("IO[bytes]", proc.stdout)
        stderr_r = cast("IO[bytes]", proc.stderr)
        if stdin:
            stdin_w.write(stdin)
        stdin_w.close()
        fds: list[IO[bytes]] = [stdout_r, stderr_r]
        names = {stdout_r.fileno(): b"stdout", stderr_r.fileno(): b"stderr"}
        while fds:
            # No timeout on purpose: a wake-up here is data or end-of-file.
            # Silence is governed by the master's quota clock, and an abort
            # kills the group, which closes these pipes.
            readable, _, _ = select.select(fds, [], [])
            for stream in readable:
                data = os.read(stream.fileno(), 65536)
                if data:
                    if sender is not None:
                        sender.send((names[stream.fileno()], data))
                else:
                    fds.remove(stream)
        if sender is not None:
            sender.send((b"rc", str(proc.wait()).encode("ascii")))
    except Exception as error:
        if sender is not None:
            with contextlib.suppress(Exception):
                sender.send((b"error", f"{type(error).__name__}: {error}".encode()))
    finally:
        if sender is not None:
            with contextlib.suppress(Exception):
                sender.close()


def terminate_group(pid: int) -> bool:
    """SIGTERM the process group start_command started; True when signalled.

    Best effort: a group that has already exited has nothing left to stop,
    and that is a success, not a failure.
    """
    import os
    import signal

    with contextlib.suppress(OSError):
        # OSError: the group has already exited - nothing left to stop
        os.killpg(int(pid), signal.SIGTERM)
    return True
