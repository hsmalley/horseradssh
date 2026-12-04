"""The interactive shell loop over a playback file: safeguards, *commands,
sudo preparation, listener rewrites, and the clean exit paths."""

from types import SimpleNamespace

import pytest

import radssh.config as config
import radssh.shell as shell_mod


class _RecordingCluster:
    def __init__(self):
        self.ran = []
        self.messages = []
        self.closed = False
        self.console = SimpleNamespace(
            message=lambda text, *a: self.messages.append(text),
            join=lambda *a: None,
        )

    def run_command(self, cmd, initial_input=None):
        self.ran.append((cmd, initial_input))
        return {}

    def close_connections(self):
        self.closed = True


@pytest.fixture
def defaults():
    d = config.load_default_settings()
    d["commands.forbidden"] = "reboot"
    d["commands.restricted"] = "shutdown"
    d["show_altered_commands"] = "on"
    return d


def _run(cluster, lines, defaults, monkeypatch, answers=()):
    """Drive the loop over a playback file (the *playback entry path)."""
    monkeypatch.setattr(shell_mod, "star", SimpleNamespace(call=lambda *a: None))
    answers = iter(answers)
    monkeypatch.setattr("builtins.input", lambda _p: next(answers, "no"))
    shell_mod.shell(
        cluster,
        logdir=None,
        # a recorded file yields lines with their newline; input() does not,
        # and the newline is incidental to what this test pins
        playbackfile=(line.rstrip("\n") for line in lines),
        defaults=defaults,
    )


def _run_interactive(cluster, typed, defaults, monkeypatch, answers=()):
    """Drive the loop through input() - the path command listeners run on."""
    monkeypatch.setattr(shell_mod, "star", SimpleNamespace(call=lambda *a: None))
    commands = iter(typed)
    confirmations = iter(answers)

    def fake_input(prompt):
        if "Enter '100%'" in prompt:
            return next(confirmations, "no")
        try:
            return next(commands)
        except StopIteration:
            raise EOFError("end of scripted input") from None

    monkeypatch.setattr("builtins.input", fake_input)
    shell_mod.shell(cluster, logdir=None, defaults=defaults)


def test_loop_runs_plain_comments_and_star_lines(defaults, monkeypatch, capsys):
    cluster = _RecordingCluster()
    _run(
        cluster,
        ["# a comment\n", "*lookup something\n", "uptime\n", "\n"],
        defaults,
        monkeypatch,
    )
    assert cluster.ran == [("uptime", None)]  # comment, *command, blank skipped
    # End of a playback file returns out of shell() without closing: the only
    # real caller is *playback nested inside a live session, and killing the
    # parent's connections there would end the session mid-script
    assert not cluster.closed


def test_forbidden_command_is_refused_without_running(defaults, monkeypatch, capsys):
    cluster = _RecordingCluster()
    _run(cluster, ["reboot now\n", "uptime\n"], defaults, monkeypatch)
    assert "You really don't want to run reboot" in capsys.readouterr().out
    assert cluster.ran == [("uptime", None)]


def test_restricted_command_needs_the_exact_confirmation(defaults, monkeypatch, capsys):
    cluster = _RecordingCluster()
    _run(
        cluster,
        ["shutdown -h\n", "shutdown -h\n"],
        defaults,
        monkeypatch,
        answers=["almost", "100%"],
    )
    out = capsys.readouterr().out
    assert "listed as a restricted command" in out
    assert cluster.ran == [("shutdown -h", None)]  # only the confirmed one


def test_sudo_line_gets_dash_s_and_stdin_password(defaults, monkeypatch):
    cluster = _RecordingCluster()
    monkeypatch.setattr(shell_mod, "user_password", lambda _p: "hunter2")
    _run(cluster, ["sudo id\n"], defaults, monkeypatch)
    assert cluster.ran == [("sudo -S id", "hunter2\n")]


def test_sudo_line_without_a_password_sends_nothing(defaults, monkeypatch):
    cluster = _RecordingCluster()
    monkeypatch.setattr(shell_mod, "user_password", lambda _p: "")
    _run(cluster, ["sudo id\n"], defaults, monkeypatch)
    assert cluster.ran == [("sudo -S id", None)]


def test_command_listener_rewrite_is_announced_and_used(defaults, monkeypatch, capsys):
    cluster = _RecordingCluster()
    shell_mod.command_listeners.append(lambda cmd: cmd.replace("foo", "bar"))
    try:
        _run_interactive(cluster, ["foo -l"], defaults, monkeypatch)
    finally:
        shell_mod.command_listeners.clear()
    assert cluster.ran == [("bar -l", None)]
    assert any('Command modified from "foo -l" to "bar -l"' in m for m in cluster.messages)
    assert cluster.closed  # the input() path exits through close_connections


def test_keyboard_interrupt_in_listener_is_survived(defaults, monkeypatch, capsys):
    cluster = _RecordingCluster()

    def interrupt(_cmd):
        raise KeyboardInterrupt

    shell_mod.command_listeners.append(interrupt)
    try:
        _run_interactive(cluster, ["hostname"], defaults, monkeypatch)
    finally:
        shell_mod.command_listeners.clear()
    assert "Ctrl-C: command aborted." in capsys.readouterr().out
    assert cluster.ran == []  # the interrupted line never ran
    assert cluster.closed  # loop kept going until input() ended


def test_listener_returning_empty_string_swallows_the_line(defaults, monkeypatch):
    # A listener returning "" swallows the line: the check is is-not-None,
    # not truthiness - "" must not fall through as "no change"
    cluster = _RecordingCluster()
    shell_mod.command_listeners.append(lambda cmd: "")
    try:
        _run_interactive(cluster, ["hostname"], defaults, monkeypatch)
    finally:
        shell_mod.command_listeners.clear()
    assert cluster.ran == []
    assert cluster.closed
