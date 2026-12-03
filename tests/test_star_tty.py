"""*tty must restore the terminal state when the session ends early.

setcbreak leaves ISIG enabled, so Ctrl-C during a session raises
KeyboardInterrupt, which no except-Exception in radssh_tty catches: it
propagates to the shell handler. Without the finally block, termios state
and the stdin flags would stay mutated (a raw terminal) for the rest of
the shell session.
"""

import pytest

import radssh.plugins.star_tty as star_tty


class _InterruptingCluster:
    """Raises KeyboardInterrupt where radssh_tty resolves the first host."""

    def locate(self, name):
        raise KeyboardInterrupt


class _FakeStdin:
    def fileno(self):
        return 0


def test_terminal_state_restored_when_session_is_interrupted(monkeypatch):
    restored = {}
    fcntl_ops = []

    def fake_fcntl(fd, op, *rest):
        fcntl_ops.append(op)
        return 0

    def fake_tcsetattr(fd, when, mode):
        restored["mode"] = mode

    monkeypatch.setattr(star_tty, "terminal_size", lambda: (80, 24))
    monkeypatch.setattr(star_tty.sys, "stdin", _FakeStdin())
    monkeypatch.setattr(star_tty.termios, "tcgetattr", lambda fd: "OLDMODE")
    monkeypatch.setattr(star_tty.termios, "tcsetattr", fake_tcsetattr)
    monkeypatch.setattr(star_tty.tty, "setraw", lambda fd: None)
    monkeypatch.setattr(star_tty.tty, "setcbreak", lambda fd: None)
    monkeypatch.setattr(star_tty.fcntl, "fcntl", fake_fcntl)

    with pytest.raises(KeyboardInterrupt):
        star_tty.radssh_tty(_InterruptingCluster(), None, "*tty", "host1")

    # Terminal mode restored, and stdin flags restored (F_SETFL written twice:
    # once to go non-blocking, once to put the original flags back)
    assert restored.get("mode") == "OLDMODE"
    assert fcntl_ops.count(star_tty.fcntl.F_SETFL) == 2


def test_settings_carries_the_rc_commands_default():
    # R15: rc_commands was created only in init(), so *tty through the API
    # (or a loader skip) raised KeyError at the first rc consumption
    assert star_tty.settings.get("rc_commands") == []


def test_terminal_size_falls_back_when_stdin_is_not_a_tty(monkeypatch):
    # R16: fd 0 under piped stdin (cron, CI, API embeds) - the ioctl raised
    # OSError before *tty's restore path even existed
    def boom(*args, **kwargs):
        raise OSError(25, "Inappropriate ioctl for device")

    monkeypatch.setattr(star_tty.fcntl, "ioctl", boom)
    assert star_tty.terminal_size() == (80, 24)


def test_terminal_size_reads_the_window_size(monkeypatch):
    import struct

    monkeypatch.setattr(
        star_tty.fcntl,
        "ioctl",
        lambda fd, req, buf: struct.pack("HHHH", 24, 80, 0, 0),
    )
    assert star_tty.terminal_size() == (80, 24)  # (cols, lines)
