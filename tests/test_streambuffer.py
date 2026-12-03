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
