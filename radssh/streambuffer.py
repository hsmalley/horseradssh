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
StreamBuffer Module
Class definition for converting a stream of input data into chunks,
typically newline delimited, into a python queue object. Pushed
data is acculumulated and delivered to the queue per selectable
thresholds.
"""

import queue
from typing import Any


class StreamBuffer:
    """StreamBuffer Class"""

    def __init__(
        self,
        out_queue: queue.Queue[tuple[Any, str]] | None = None,
        tag: str | tuple[str, bool] | None = None,
        delimiter: bytes = b"\n",
        blocksize: int = 1024,
        presplit: bool = False,
        encoding: str = "utf-8",
    ) -> None:
        if tag:
            self.tag = tag
        else:
            self.tag = f"{id(self):d}"
        self.queue = out_queue
        self.delimiter = delimiter
        self.blocksize = blocksize
        # Local data: empty buffer with reset marker position
        self.buffer = b""
        self.marker = 0
        self.line_count = 0
        self.active = True
        self.discards = 0
        self.pre_split = presplit
        self.encoding = encoding

    def push(self, data: bytes | str) -> None:
        """Appends data to buffer, and adds records (lines of text) to queue"""
        if not self.active:
            raise EOFError
        flush_needed = False
        if not isinstance(data, bytes):
            # If we're fed some unicode string, normalize buffer content back to encoded bytes
            data = data.encode(self.encoding, "xmlcharrefreplace")
        if data:
            self.buffer += data
            # Count on arrival: the flush below only runs when a queue
            # exists, but quota.lines must count in ordered/off modes too
            # (they pass streamQ=None)
            self.line_count += data.count(self.delimiter)
            if len(self.buffer) - self.marker > self.blocksize:
                flush_needed = True
        else:
            # If empty push call, and there is queued data, flush what we collected
            # regardless of blocksize length specified
            if len(self.buffer) - self.marker > 0:
                flush_needed = True

        if self.queue and flush_needed:
            pending = self.buffer[self.marker :]
            if self.pre_split:
                # Put multiple items on queue
                # split on delimiter before queueing
                lines = pending.split(self.delimiter)
                for x in lines[0:-1]:
                    # line_count was already credited on arrival
                    try:
                        self.queue.put_nowait((self.tag, x.decode(self.encoding, "replace")))
                    except queue.Full:
                        self.discards += 1
                # Place back to a partial last line
                self.marker = len(self.buffer) - len(lines[-1])
            else:
                # put single item on queue
                # reader will be responsible for splitting
                pos = pending.rfind(self.delimiter)
                if pos >= 0:
                    # Count through the delimiter at pos for the DISCARDS
                    # report: the chunk carries every line it terminates
                    # (line_count itself is credited on arrival now)
                    flushed = pending[: pos + 1].count(self.delimiter)
                    try:
                        self.queue.put_nowait(
                            (self.tag, pending[:pos].decode(self.encoding, "replace"))
                        )
                    except queue.Full:
                        self.discards += flushed
                    self.marker += 1 + pos

    def close(self) -> None:
        """Signal end of writes - flushes queue; the raw buffer stays exact.

        CommandResult.stdout feeds *get/*tar writes: a payload ending in
        the delimiter must KEEP it - stripping a byte corrupts any file
        whose last byte happens to be 0x0a. The console presentation is
        unchanged: the final queued chunk drops its trailing delimiter,
        like every other flushed chunk already does.
        """
        if self.queue and len(self.buffer) > self.marker:
            self.push(b"")
            if len(self.buffer) > self.marker:
                # Flush partial last line
                pending = self.buffer[self.marker :]
                if pending.endswith(self.delimiter):
                    pending = pending[: -len(self.delimiter)]
                if pending:
                    try:
                        self.queue.put_nowait((self.tag, pending.decode(self.encoding, "replace")))
                    except queue.Full:
                        # push() never blocks on backpressure, and neither
                        # may the final flush: a full queue with the console
                        # thread waiting on console_mutex (held while the
                        # main thread writes to a full stdout pipe) stalled
                        # the worker here. The line still counts - it was
                        # produced by the remote; the queue only presents.
                        self.discards += 1
                    self.line_count += 1
        self.marker = len(self.buffer)
        self.active = False

    def __len__(self) -> int:
        """Count of bytes (not characters) in buffer"""
        return len(self.buffer)

    def __str__(self) -> str:
        return f"<{self.__class__.__name__}-{self.tag}>"


if __name__ == "__main__":
    q: queue.Queue[tuple[Any, str]] = queue.Queue()
    b = StreamBuffer(q, tag="TestMode:", blocksize=20, presplit=True, encoding="utf-8")
    print(b)
    b.push(b"one\ntwo\nthree\nfour")
    b.push(" - \u2119\u01b4\u2602\u210c\u00f8\u1f24")
    try:
        while True:
            tag, text = q.get(block=False)
            print(tag, text)
    except queue.Empty:
        print("-------\n")
    b.push("...(line continuation for 4)\n\nCan I have\nA little more")
    try:
        while True:
            tag, text = q.get(block=False)
            print(tag, text)
    except queue.Empty:
        print("-------\n")
    b.close()
    try:
        while True:
            tag, text = q.get(block=False)
            print(tag, text)
    except queue.Empty:
        print("-------\n")
