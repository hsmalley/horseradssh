"""The interactive shell loop contains local command-loop
failures instead of ending the session (and skipping close_connections),
while playback stays fail-fast: a scripted line that errors surfaces to
its caller instead of silently skipping ahead of the tape.

These drive the real shell() loop with scripted stdin, like
test_shell_safeguards.py, but target the exception boundaries added
around the REPL.
"""

import pytest

import radssh.shell
from radssh import config
from radssh.console import RadSSHConsole, monochrome
from radssh.ssh import Cluster


def _make_shell(monkeypatch, lines, run_command):
    """Build a Cluster with scripted input and a mocked run_command;
    returns (cluster, closed) where closed records close_connections()."""
    defaults = config.load_default_settings()
    defaults["show_altered_commands"] = "off"
    scripted = iter(lines)

    def fake_input(prompt=""):
        try:
            return next(scripted)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr("builtins.input", fake_input)
    cluster = Cluster(
        [],
        console=RadSSHConsole(formatter=monochrome),
        defaults={"ssh_config": "", "output_mode": "stream"},
    )
    monkeypatch.setattr(cluster, "run_command", run_command)
    closed: list[bool] = []
    monkeypatch.setattr(cluster, "close_connections", lambda: closed.append(True))
    return cluster, closed, defaults


def test_local_exception_keeps_session_alive_and_closes_on_exit(monkeypatch):
    # Pre-fix: ValueError from run_command escaped the loop, killed the
    # process ("cmd2" never ran), and skipped close_connections() entirely
    calls: list[str] = []

    def run(cmd, initial_input=None):
        calls.append(cmd)
        if len(calls) == 1:
            raise ValueError("plugin bug")
        return {}

    cluster, closed, defaults = _make_shell(monkeypatch, ["cmd1", "cmd2"], run)
    radssh.shell.shell(cluster, logdir=None, defaults=defaults)
    assert calls == ["cmd1", "cmd2"]  # the first failure did not end the loop
    assert closed == [True]  # normal EOF exit still closes the cluster


def test_system_exit_mid_loop_closes_and_returns(monkeypatch, capsys):
    # A plugin calling sys.exit() mid-command must end the session AND
    # close the transports through the normal tail - not escape the loop
    # (no close, message lost behind the traceback)
    def run(cmd, initial_input=None):
        raise SystemExit("plugin said goodbye")

    cluster, closed, defaults = _make_shell(monkeypatch, ["somecmd"], run)
    radssh.shell.shell(cluster, logdir=None, defaults=defaults)
    # shell() caught the SystemExit, printed its message, broke the loop,
    # and closed the cluster instead of propagating it
    assert closed == [True]
    assert "plugin said goodbye" in capsys.readouterr().out


def test_unexpected_exception_under_playback_still_raises(monkeypatch):
    # Playback stays fail-fast: a diverging tape surfaces the error to the
    # caller (star.call's printer) instead of being skipped line by line
    def run(cmd, initial_input=None):
        raise ValueError("tape diverges")

    cluster, closed, _defaults = _make_shell(monkeypatch, [], run)
    with pytest.raises(ValueError, match="tape diverges"):
        radssh.shell.shell(
            cluster,
            logdir=None,
            playbackfile=iter(["cmd1"]),
            defaults=config.load_default_settings(),
        )
    # playback is a nested session: it must NOT close the outer cluster
    assert closed == []
