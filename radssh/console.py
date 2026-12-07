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

"""
RadSSH Console
==============
Handle output text streamed to a Queue to present on terminal.

Messages are expected to be tagged as to their origin, expected
to be a pair (label, stderr), where label is typically a hostname
and stderr is a boolean indicating if the message content came from
stderr (highlight) or not.
"""

import contextlib
import getpass
import os
import queue
import sys
import threading
import zlib
from collections import defaultdict, deque
from collections.abc import Callable, Iterator
from typing import Any, TextIO

console_mutex = threading.Lock()


def ansi_supported(stream: TextIO | None = None) -> bool:
    """True when ANSI escapes will be rendered, not dumped as literal garbage.

    Honors the NO_COLOR convention (https://no-color.org — present and
    non-empty) and TERM=dumb, and requires a terminal.
    """
    if stream is None:
        stream = sys.stdout
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("TERM", "") == "dumb":
        return False
    return stream.isatty()


def new_console_queue(host_count: int) -> queue.Queue[Any]:
    """The console output queue: 4 pending items per host, floored at 300.

    A fixed-size queue overflows when N concurrent jobs flush output at once
    (StreamBuffer then discards on queue.Full), and queue.Queue(0) would be
    unbounded rather than empty.
    """
    return queue.Queue(max(300, 4 * host_count))


def user_input(prompt: str) -> str:
    with console_mutex:
        answer = input(prompt)
    return answer


def user_password(prompt: str) -> str:
    with console_mutex:
        answer = getpass.getpass(prompt)
    return answer


def monochrome(tag: tuple[Any, bool], text: str) -> Iterator[str]:
    """Basic Formatter for plain (monochrome) output"""
    label, hilight = tag
    for line in text.split("\n"):
        yield f"[{label}] {line}\n"


def colorizer(tag: tuple[Any, bool], text: str) -> Iterator[str]:
    """Basic ANSI colorized output - host hash value map to 7-color palette, stderr bold"""
    label, hilight = tag
    # crc32, not hash(): str.__hash__ is randomized per process
    # (PYTHONHASHSEED), so the same host drew a different color every
    # session and an operator's "teal means the app tier" mapping died
    # on restart
    color = 1 + zlib.crc32(str(label).encode()) % 7
    for line in text.split("\n"):
        if hilight:
            yield f"\033[30;4{int(color)}m[{label}]\033[0;1;3{int(color)}m {line}\033[0m\n"
        else:
            yield f"\033[3{int(color)}m[{label}] {line}\033[0m\n"


class RadSSHConsole:
    """
    Combine a Queue object with a daemon thread that pulls message
    output from the queue and pretties it up for on screen display.
    When run in a terminal window, uses ANSI escape sequences to
    colorize output, and use the window/tab title for status messages.
    """

    def __init__(
        self,
        q: queue.Queue[tuple[Any, str]] | None = None,
        formatter: Callable[[tuple[Any, bool], str], Iterator[str]] | None = None,
        retain_recent: int = 0,
    ) -> None:
        self.q = q if q is not None else new_console_queue(0)
        if formatter is None:
            formatter = colorizer if ansi_supported() else monochrome
        self.formatter = formatter
        self.quietmode = False

        def limit_deque() -> deque[str]:
            return deque[str]([], retain_recent)

        # The state console_thread reads must exist before it runs: a queue
        # item consumed during construction used to hit a missing attribute
        # (swallowed by the thread's reporter) and lose its history entry
        self.retain_recent = retain_recent
        self.recent_history: defaultdict[str, deque[str]] = defaultdict(limit_deque)
        self.background_thread = threading.Thread(
            target=self.console_thread, args=(), daemon=True, name="Console Output"
        )
        self.background_thread.start()

    def quiet(self, enable: bool = True) -> bool:
        """Set (or clear) console quietmode. Returns prior setting."""
        # Wait for queue to drain before taking effect
        self.q.join()
        retval = self.quietmode
        self.quietmode = enable
        return retval

    def status(self, message: str) -> None:
        """Set console (titlebar) status message"""
        # The OSC title sequence is only meaningful — and only safe to write —
        # on a terminal that renders it; anywhere else it is file garbage.
        if not self.quietmode and ansi_supported():
            # Jam into window title bar
            print(f"\x1b]2;{message}\x07", end="")
            sys.stdout.flush()

    def join(self, clear_history: bool = False) -> None:
        self.q.join()
        if clear_history:
            # Same lock the appender holds: console_thread appends between
            # q.join() and an unlocked clear just as easily
            with console_mutex:
                self.recent_history.clear()

    def message(self, message: Any, label: str = "CONSOLE") -> None:
        """Main thread can submit CONSOLE messages directly through instance"""
        self.q.put(((label, True), str(message)))

    def progress(self, s: str) -> None:
        """For progress-bar like output; no newlines"""
        if not self.quietmode:
            with console_mutex:
                print(s, end="")
                sys.stdout.flush()

    def replay_recent(self, label: str) -> None:
        """Output the recent lines sent tagged from "label" - Used for Ctrl-C handler"""
        if not self.retain_recent:
            return
        self.join()
        # Snapshot under the mutex the appender holds: a dispatcher thread
        # queuing output mid-replay let console_thread append during this
        # iteration - RuntimeError: deque mutated during iteration
        with console_mutex:
            recent = list(self.recent_history.get(str(label), ()))
        for line in recent:
            print("STALLED: " + line, end="")

    def console_thread(self) -> None:
        """Background-able thread to pull from outputQ and format and print to screen"""
        while True:
            got = False
            tag: Any = None
            text: str | None = None
            try:
                tag, text = self.q.get()
                got = True
                if not self.quietmode:
                    with console_mutex:
                        # Tag is tuple of (label, stderr_flag)
                        for line in self.formatter(tag, text):
                            print(line, end="")
                            if self.retain_recent:
                                self.recent_history[str(tag[0])].append(line)
                        sys.stdout.flush()
            except BaseException as e:
                # The reporter must not take the thread down: a broken stdout
                # makes its own print() raise, the thread dies, and every
                # later q.join() hangs forever. os.write(2) bypasses the
                # failed wrapper; signals only reach the main thread anyway.
                try:
                    print(f"Console Thread Exception: {str(e)}\n")
                    print(f"({tag}): {text}\n")
                except BaseException:
                    with contextlib.suppress(Exception):
                        os.write(
                            2,
                            f"Console Thread Exception: {e} ({tag}): {text}\n".encode(
                                "utf-8", "replace"
                            ),
                        )
            finally:
                # Only for a successful get(): an unmatched task_done() raises
                # ValueError, and a missing one hangs q.join() forever. tag and
                # text are pre-bound so the handler above cannot raise NameError.
                if got:
                    self.q.task_done()


if __name__ == "__main__":
    c = RadSSHConsole()
    c.message("Begin Console Output")
    c.status("Title Bar Set")
    for x in range(20):
        c.q.put((("Loop", False), str(x)))
    print("Loop complete\n", end="")
    c.join()
    print("Console output complete")
    sys.stdout.flush()
