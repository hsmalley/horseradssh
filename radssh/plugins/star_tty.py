#
# Copyright (c) 2014, 2016, 2018, 2020 LexisNexis Risk Data Management Inc.
#
# This file is part of the RadSSH software package.
#
# RadSSH is free software, released under the Revised BSD License.
# You are permitted to use, modify, and redistribute this software
# according to the Revised BSD License, a copy of which should be
# included with the distribution as file LICENSE.txt
#

"""Sequentially invoke single TTY ssh sessions"""

import codecs
import fcntl
import os
import select
import struct
import sys
import termios
import time
import tty
from typing import Any

import paramiko

from radssh import ssh

settings: dict[str, Any] = {"prompt_delay": "5.0", "rc_file": None, "rc_commands": []}


def init(**kwargs: Any) -> None:
    # If user has set an rc_file, read in the contents
    settings["rc_commands"] = []
    if rc_file := settings.get("rc_file"):
        try:
            with open(os.path.expanduser(rc_file), encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line.startswith("#"):
                        settings["rc_commands"].append(line)
        # An unreadable or malformed rc_file just contributes no commands
        except Exception:  # nosec B110
            pass


def posix_shell(chan: Any, encoding: str = "UTF-8") -> None:
    # Incremental decoder with "replace": a multi-byte character split
    # across recv() calls decodes when its bytes arrive, and an
    # undecodable byte becomes U+FFFD instead of raising - the old
    # partial_buf kept every bad byte and re-failed on EACH later read,
    # stalling output for the rest of the session.
    decoder = codecs.getincrementaldecoder(encoding)("replace")
    try:
        while True:
            r, w, _ = select.select([chan, sys.stdin], [], [])
            if chan in r:
                x = chan.recv(1024)
                if len(x) == 0:
                    # break unconditionally: gating on stdout writability
                    # would spin recv() forever when stdout is not writable
                    sys.stdout.write("\r\n*** EOF ***\r\n")
                    break
                text = decoder.decode(x)
                if text:
                    r1, w1, e1 = select.select([], [sys.stdout], [])
                    if sys.stdout in w1:
                        print(text, end="")
                        sys.stdout.flush()
            if sys.stdin in r:
                # os.read, not sys.stdin.read(): fd 0 runs O_NONBLOCK here
                # (*tty sets it), and a TextIOWrapper over it can raise
                # BlockingIOError or buffer bytes select() cannot see
                data = os.read(sys.stdin.fileno(), 1024)
                if not data:
                    break  # stdin EOF (pipe/redirect): the session is over
                # sendall: send() may write fewer bytes than given, and the
                # count was discarded - keystrokes could truncate mid-paste
                chan.sendall(data)
    except Exception as e:
        print(f"Exception in TTY session\n{e!r}\n")


def terminal_size() -> tuple[int, int]:
    """(cols, lines) of the real terminal, 80x24 when there is not one.

    fd 0 under piped stdin (cron, CI, an API embed) is not a tty: the
    ioctl raises OSError before *tty's restore path exists.
    """
    try:
        h, w, _hp, _wp = struct.unpack(
            "HHHH", fcntl.ioctl(0, termios.TIOCGWINSZ, struct.pack("HHHH", 0, 0, 0, 0))
        )
    except OSError:
        return 80, 24
    return w, h


def radssh_tty(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """Invoke a TTY single session"""
    cols, lines_ = terminal_size()
    # *args is a tuple; the no-argument path builds the target list in a
    # local instead (a tuple cannot append)
    targets = list(args)
    if not targets:
        for k in cluster:
            if k not in cluster.disabled:
                targets.append(str(k))

    if not sys.stdin.isatty():
        # termios below raises termios.error on a pipe (cron, CI, a
        # redirected stdin): name the requirement instead of crashing
        print("*tty needs an interactive terminal on stdin (pipe or redirect detected)\r")
        return
    oldtty = termios.tcgetattr(sys.stdin)
    old_fcntl = fcntl.fcntl(sys.stdin, fcntl.F_GETFL)
    try:
        # Within this tinkering with stdin, output seems
        # to require \r\n for end of line.
        # setcbreak, not setraw: setraw clears ISIG, and Ctrl-C during the
        # skip-prompt wait must raise SIGINT, not arrive as a keystroke.
        tty.setcbreak(sys.stdin.fileno())
        fcntl.fcntl(sys.stdin, fcntl.F_SETFL, old_fcntl | os.O_NONBLOCK)
        try:
            prompt_delay = float(settings["prompt_delay"])
        except ValueError, KeyError:
            prompt_delay = 5.0

        for x in targets:
            if not cluster.locate(x):
                print(f"Skipping TTY request for {str(x)} (not found)\r")
                continue
            if prompt_delay:
                try:
                    print(f"Starting TTY session for [{x}] in {prompt_delay:g} seconds...\r")
                    print(
                        "(Press 'S' to skip, 'X' to abort, any other key to connect immediately)",
                        end="",
                    )
                    sys.stdout.flush()
                    r, w, _ = select.select([sys.stdin], [], [], prompt_delay)
                    print("\r\n")
                    if r:
                        # os.read: fd 0 is O_NONBLOCK here - TextIOWrapper
                        # can raise BlockingIOError or hide buffered bytes
                        # from the select() above
                        keystroke = os.read(sys.stdin.fileno(), 64).decode("utf-8", "replace")
                        if keystroke in ("s", "S"):
                            continue
                        if keystroke in ("x", "X"):
                            break
                except Exception as e:
                    print(e)
            session = None
            try:
                t = cluster.connections[cluster.locate(x)]
                if not isinstance(t, paramiko.Transport):
                    # A failed connect parks an Exception here; calling
                    # .is_authenticated() on it raised AttributeError into
                    # the exception printer instead of a clean skip
                    reason = (
                        "needs a paramiko session"
                        if ssh.session_without_sftp(t)
                        else "not connected"
                    )
                    print(f"Skipping TTY request for {str(x)} ({reason})\r")
                    continue
                if not t.is_authenticated():
                    print(f"Skipping TTY request for {str(x)} (not authenticated)\r")
                    continue
                session = t.open_session()
                session.get_pty(width=cols, height=lines_)
                if prompt_delay:
                    print(f"Starting TTY session for {str(x)}\r")
                session.invoke_shell()
                rc_commands = settings.get("rc_commands", [])
                if rc_commands:
                    print("# sending commands from {}\r".format(settings["rc_file"]))
                    for line in rc_commands:
                        session.send((line + "\n").encode(cluster.defaults["character_encoding"]))
                    # Attempt to quietly consume output from the sent commands
                    time.sleep(0.2)
                    # Drain what arrived WITHOUT blocking: a host whose rc
                    # commands printed nothing left recv(65536) waiting
                    # forever before the session even started
                    while session.recv_ready():
                        session.recv(65536)
                    # And send an additional newline, to force new prompt line
                    session.send("\n")
                posix_shell(session, cluster.defaults["character_encoding"])
                if prompt_delay:
                    print(f"TTY session for {str(x)} completed\r")
            except Exception as e:
                print(f"Exception occurred while trying TTY for {str(x)}\r")
                print(repr(e))
            finally:
                # close on EVERY exit, including KeyboardInterrupt (ISIG
                # stays on under setcbreak and no except-Exception catches
                # it): a leaked channel lives until the transport drops
                if session is not None:
                    session.close()
    finally:
        # Nothing above catches KeyboardInterrupt: setcbreak leaves ISIG enabled,
        # so Ctrl-C raises it, and the except-Exception blocks let it through to
        # the shell's handler. Without this finally, an interrupted session would
        # leave the terminal raw for the rest of the shell.
        termios.tcsetattr(sys.stdin, termios.TCSADRAIN, oldtty)
        fcntl.fcntl(sys.stdin, fcntl.F_SETFL, old_fcntl)


star_commands = {"*tty": radssh_tty}
