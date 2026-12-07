"""*lines/*words histograms: what counts as a row.

stdout keeps its trailing newline, so split(b"\n") invented a phantom
empty final row - the *grep variant's splitlines() fix, applied here too.
"""

from types import SimpleNamespace

from radssh.plugins.lines import lines, words
from radssh.ssh import CommandResult


def _cluster(stdout):
    result = CommandResult(
        command="uptime", return_code=0, status="*** Complete ***", stdout=stdout, stderr=b""
    )
    job = SimpleNamespace(completed=True, result=result)
    return SimpleNamespace(
        last_result={"h1": job},
        connections={"h1": object()},
        defaults={"character_encoding": "utf-8"},
    )


def test_lines_counts_real_lines_only(capsys):
    # Pre-fix: b"a\nb\n" split on b"\n" yielded ["a", "b", ""] and *lines
    # printed the phantom empty final line as its own histogram row
    lines(_cluster(b"a\nb\n"), None, "*lines")
    rows = capsys.readouterr().out.strip().splitlines()
    assert len(rows) == 2
    assert not any(row.endswith("- ") for row in rows)


def test_words_counts_repeated_words(capsys):
    # The count contract, pinned by value: the phantom final line added no
    # words here, so this asserts what *words exists to report
    words(_cluster(b"a b\na\n"), None, "*words")
    rows = capsys.readouterr().out.strip().splitlines()
    assert [row.strip() for row in rows] == ["2 - a", "1 - b"]
