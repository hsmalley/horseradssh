"""ANSI gating: escapes are written only where they will be rendered."""

import radssh.console
from radssh.console import RadSSHConsole, ansi_supported, colorizer, monochrome


class FakeStream:
    def __init__(self, tty):
        self.tty = tty

    def isatty(self):
        return self.tty


def clean_env(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("TERM", raising=False)


def test_ansi_supported_on_plain_tty(monkeypatch):
    clean_env(monkeypatch)
    assert ansi_supported(FakeStream(True)) is True


def test_ansi_supported_requires_tty(monkeypatch):
    clean_env(monkeypatch)
    assert ansi_supported(FakeStream(False)) is False


def test_no_color_disables(monkeypatch):
    clean_env(monkeypatch)
    monkeypatch.setenv("NO_COLOR", "1")
    assert ansi_supported(FakeStream(True)) is False


def test_empty_no_color_still_allows(monkeypatch):
    # no-color.org: present but empty does not disable color
    clean_env(monkeypatch)
    monkeypatch.setenv("NO_COLOR", "")
    assert ansi_supported(FakeStream(True)) is True


def test_dumb_terminal_disables(monkeypatch):
    clean_env(monkeypatch)
    monkeypatch.setenv("TERM", "dumb")
    assert ansi_supported(FakeStream(True)) is False


def test_default_formatter_tracks_ansi_support(monkeypatch):
    monkeypatch.setattr(radssh.console, "ansi_supported", lambda stream=None: False)
    assert RadSSHConsole().formatter is monochrome
    monkeypatch.setattr(radssh.console, "ansi_supported", lambda stream=None: True)
    assert RadSSHConsole().formatter is colorizer


def test_status_suppressed_without_ansi(monkeypatch, capsys):
    monkeypatch.setattr(radssh.console, "ansi_supported", lambda stream=None: False)
    RadSSHConsole(formatter=monochrome).status("Ready")
    assert capsys.readouterr().out == ""


def test_status_written_with_ansi(monkeypatch, capsys):
    monkeypatch.setattr(radssh.console, "ansi_supported", lambda stream=None: True)
    RadSSHConsole(formatter=monochrome).status("Ready")
    assert "\x1b]2;Ready\x07" in capsys.readouterr().out


def test_console_thread_survives_a_broken_stdout(monkeypatch):
    # A broken stdout must not take the reporter down: if the handler's
    # own print() dies with the stream, every later q.join() (quiet,
    # join, the shell's per-command drain) hangs forever
    import queue
    import sys as sys_mod
    import time

    class BrokenStream:
        def write(self, *_args):
            raise OSError("stdout is gone")

        def flush(self):
            raise OSError("stdout is gone")

    q = queue.Queue()
    console = RadSSHConsole(q, formatter=monochrome)
    monkeypatch.setattr(sys_mod, "stdout", BrokenStream())
    q.put((("h", False), "hello"))
    deadline = time.time() + 5
    while q.unfinished_tasks and time.time() < deadline:
        time.sleep(0.05)
    assert not q.unfinished_tasks, "console thread died with the queue undrained"
    assert console.background_thread.is_alive()


def test_pre_filled_queue_reaches_recent_history(capsys):
    # Ordering pin for the F-002 fix: retain_recent/recent_history used to
    # be assigned AFTER the console thread started, so a queue item consumed
    # during construction hit a missing attribute (swallowed by the thread's
    # reporter) and lost its history entry. The ordering itself is verified
    # by inspection (no seam pauses __init__ mid-construction); this pins the
    # observable contract instead
    import queue

    q = queue.Queue()
    q.put((("h1", False), "early line"))
    console = RadSSHConsole(q, formatter=monochrome, retain_recent=1)
    console.join()
    console.replay_recent("h1")
    assert "early line" in capsys.readouterr().out


def test_colorizer_color_survives_hash_randomization():
    # str.__hash__ is randomized per process (PYTHONHASHSEED): with the
    # old hash(label) the same host drew a different color every session,
    # so an operator's color-to-tier mapping died on restart. Two runs
    # under different seeds must print the same color.
    import os
    import subprocess
    import sys

    script = (
        "from radssh.console import colorizer;"
        "print(list(colorizer(('web1.example.org', False), 'x'))[0][:6], end='')"
    )
    outputs = set()
    for seed in ("0", "424242"):
        run = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONHASHSEED": seed},
        )
        assert run.returncode == 0, run.stderr
        outputs.add(run.stdout)
    assert len(outputs) == 1
