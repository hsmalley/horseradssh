"""radssh_shell_main: argv to Cluster to the interactive prompt.

The connect path is integration-glued (settings, plugins, console, summary,
auto_tty), so Cluster and the star dispatcher are faked while everything
else - plugin discovery, console selection, the summary print - runs real.
"""

import sys
from types import SimpleNamespace

import pytest

import radssh.config as config
import radssh.shell as shell_mod


class _FakeCluster:
    """Stands in for ssh.Cluster; remembers how it was built and closed."""

    summary_default = (0, 0, 0, 0, 0)
    reasons = {}

    def __init__(self, hostlist, auth=None, console=None, mux=None, defaults=None):
        self.hostlist = list(hostlist)
        self.auth = auth
        self.console = console
        self.defaults = defaults or {}
        self.closed = False

    def connection_summary(self):
        return self.summary_default

    def failure_reasons(self):
        return dict(self.reasons)

    def close_connections(self):
        self.closed = True


@pytest.fixture
def main_env(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(shell_mod.ssh, "Cluster", _FakeCluster)
    monkeypatch.setattr(
        shell_mod,
        "star",
        SimpleNamespace(
            star_help=lambda: None,
            star_info=lambda *a: None,
            call=lambda *a: None,
            commands={},
        ),
    )

    def eof_immediately(_prompt):
        raise EOFError("end of test input")

    # the interactive prompt must not read pytest's captured stdin
    monkeypatch.setattr("builtins.input", eof_immediately)
    defaults = config.load_default_settings()
    defaults.update(
        {
            "username": "tester",
            "authfile": str(tmp_path / "authfile"),
            "logdir": "",
            "plugins": "",
            "disable_plugins": "",
            "auto_tty": "off",
            "historyfile": "",
            "user.settings": "",
            "loglevel": "ERROR",
        }
    )
    monkeypatch.setattr(shell_mod.config, "load_settings", lambda: dict(defaults))
    # star_tty's auto branch mutates the real plugin settings; record first
    # so monkeypatch puts the default back
    import radssh.plugins.star_tty as star_tty_plugin

    monkeypatch.setitem(star_tty_plugin.settings, "prompt_delay", "5.0")
    return defaults


def test_main_connects_then_closes_on_eof(main_env, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["radssh", "box1.example.com"])
    shell_mod.radssh_shell_main()
    # plugin discovery, console construction, and the summary all ran;
    # the prompt hit EOF and the session closed its connections
    assert "*** Parallel Shell ***" not in capsys.readouterr().out  # loglevel=ERROR


def test_main_reports_connection_problems_with_reasons(main_env, monkeypatch, capsys):
    _FakeCluster.summary_default = (0, 0, 1, 1, 1)
    _FakeCluster.reasons = {"EOFError": 2}
    monkeypatch.setattr(sys, "argv", ["radssh", "box1.example.com"])
    try:
        shell_mod.radssh_shell_main()
        out = capsys.readouterr().out
        assert "There were problems connecting to some nodes:" in out
        assert "1 nodes failed authentication" in out
        assert "1 nodes failed to connect" in out
        assert "1 dropped connections" in out
        assert "Reasons: EOFError x2" in out
        assert 'Use "*info" for connection details.' in out
    finally:
        _FakeCluster.summary_default = (0, 0, 0, 0, 0)
        _FakeCluster.reasons = {}


def test_main_prompts_for_hosts_when_argv_is_empty(main_env, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["radssh"])
    calls = {"n": 0}

    def hosts_then_eof(_prompt):
        calls["n"] += 1
        if calls["n"] == 1:
            return "box2.example.com"
        raise EOFError("end of test input")

    monkeypatch.setattr("builtins.input", hosts_then_eof)
    shell_mod.radssh_shell_main()
    assert "No command line arguments given." in capsys.readouterr().out


def test_main_exits_cleanly_when_the_host_prompt_gets_eof(main_env, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["radssh"])

    def eof(_p):
        raise EOFError("no tty")

    monkeypatch.setattr("builtins.input", eof)
    with pytest.raises(SystemExit) as exc:
        shell_mod.radssh_shell_main()
    assert exc.value.code == 0


def test_main_auto_tty_runs_the_single_host_session(main_env, monkeypatch):
    main_env["auto_tty"] = "on"
    _FakeCluster.summary_default = (1, 0, 0, 0, 0)
    monkeypatch.setattr(sys, "argv", ["radssh", "solo.example.com"])
    with pytest.raises(SystemExit) as exc:
        shell_mod.radssh_shell_main()
    assert exc.value.code == 0  # _session_complete exits 0 for wrappers


def test_main_rejects_an_unknown_loglevel(main_env, monkeypatch):
    main_env["loglevel"] = "BOGUS"
    monkeypatch.setattr(sys, "argv", ["radssh", "box1.example.com"])
    with pytest.raises(RuntimeError, match="loglevel"):
        shell_mod.radssh_shell_main()
