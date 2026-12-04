"""StreamBuffer regression tests: line accounting in the presplit=False
path (the one exec_command uses for captured stdout/stderr)."""

import queue

from radssh.streambuffer import StreamBuffer


def test_presplit_false_counts_every_terminated_line():
    # push() counted pending[:pos] - a slice that stops SHORT of the
    # delimiter at pos - so every flush undercounted one line: pushing
    # b"line1\nline2\n" left line_count at 1 (quota.lines_exceeded and the
    # dropped-output report both read this counter).
    q: queue.Queue = queue.Queue()
    sb = StreamBuffer(q, ("h", False), blocksize=5)
    sb.push(b"line1\nline2\n")
    assert sb.line_count == 2
    sb.close()
    assert sb.line_count == 2  # close() must not double-count the flush


def test_presplit_false_flush_delivers_the_lines_counted():
    # The count must match what the reader actually receives
    q: queue.Queue = queue.Queue()
    sb = StreamBuffer(q, ("h", False), blocksize=4)
    sb.push(b"aa\nbb\ncc\n")
    delivered = []
    while not q.empty():
        delivered.append(q.get_nowait()[1])
    assert "".join(delivered).split("\n") == ["aa", "bb", "cc"]
    assert sb.line_count == 3


def test_discards_count_lines_not_chunks():
    # discards fed the "N lines of output dropped" report, but in the
    # presplit=False path it incremented once per dropped CHUNK - one
    # queue.Full could silently swallow many lines while reporting one.
    q: queue.Queue = queue.Queue(maxsize=1)
    sb = StreamBuffer(q, ("h", False), blocksize=4)
    sb.push(b"a\nb\nc\nd\n")  # first chunk fills the queue
    sb.push(b"e\nf\ng\nh\n")  # second chunk is dropped whole
    assert sb.discards == 4
    assert sb.line_count == 8


def test_close_keeps_a_payload_ending_in_the_delimiter():
    # *get/*tar write CommandResult.stdout straight to disk: a binary
    # payload whose last byte is 0x0a lost that byte in close() and the
    # archive/file arrived corrupted.
    q: queue.Queue = queue.Queue()
    payload = b"\x1f\x8bpacked-bytes\n"
    sb = StreamBuffer(q, ("h", False), blocksize=4096)
    sb.push(payload)
    sb.close()
    assert sb.buffer == payload  # byte-exact
    # the console still gets the line without its trailing delimiter
    # (text queue: invalid bytes arrive replaced, as everywhere else)
    assert q.get_nowait()[1] == payload[:-1].decode("utf-8", "replace")
    assert q.empty()


def test_line_count_advances_without_a_queue():
    # ordered/off output modes pass streamQ=None; counting only at queue
    # flush left line_count pinned at 0, so quota.lines never fired there
    sb = StreamBuffer(None, ("h", False), blocksize=4096)
    sb.push(b"one\ntwo\nthree\n")
    assert sb.line_count == 3
    sb.close()
    assert sb.line_count == 3  # close's partial-line +1 must not double-count


def test_close_returns_when_the_console_queue_is_full():
    # push() handles backpressure with put_nowait plus a discard count,
    # but close()'s final flush used a bare blocking put: a full queue
    # while the console thread waits on console_mutex (held by progress()
    # during a write to a full stdout pipe) stalled the worker mid-close.
    import threading

    q: queue.Queue = queue.Queue(maxsize=1)
    q.put(("other", "filler"))  # queue is already full
    sb = StreamBuffer(q, ("h", False), blocksize=4096)
    sb.push(b"tail without newline")  # no delimiter: stays buffered

    closer = threading.Thread(target=sb.close, daemon=True)
    closer.start()
    closer.join(timeout=2)
    assert not closer.is_alive()  # close must not block on backpressure
    assert sb.discards == 1  # the dropped tail is counted, not silent
    assert sb.line_count == 1  # produced by the remote: still counted
    assert not sb.active
