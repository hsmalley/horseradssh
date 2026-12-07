"""*lines/*words histograms: what counts as a row.

stdout keeps its trailing newline (StreamBuffer.close contract), so a
split(b"\\n") invented a phantom empty final row - the same trap the
*grep variant had already fixed with splitlines().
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


def test_words_counts_real_words_only(capsys):
    # Characterization pin (green before and after: the phantom final line
    # contributed no words, only *lines rendered it as a row): *words walks
    # the same splitlines() contract now
    words(_cluster(b"a b\na\n"), None, "*words")
    rows = capsys.readouterr().out.strip().splitlines()
    assert len(rows) == 2
