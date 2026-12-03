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


def test_windows_needs_colorama(monkeypatch):
    clean_env(monkeypatch)
    monkeypatch.setattr(radssh.console.sys, "platform", "win32")
    monkeypatch.setattr(radssh.console, "colorama_active", False)
    assert ansi_supported(FakeStream(True)) is False
    monkeypatch.setattr(radssh.console, "colorama_active", True)
    assert ansi_supported(FakeStream(True)) is True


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
