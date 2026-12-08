"""radssh_shell_main: argv to Cluster to the interactive prompt.

The connect path is integration-glued (settings, plugins, console, summary,
auto_tty), so Cluster and the star dispatcher are faked while everything
else - plugin discovery, console selection, the summary print - runs real.
"""

import queue
import sys
from types import SimpleNamespace

import pytest

import radssh.config as config
import radssh.console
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


def test_main_closes_the_cluster_when_shell_raises(main_env, monkeypatch):
    # Pre-fix: shell()'s playback fail-fast paths re-raise SystemExit and
    # Exception past its closing tail, and radssh_shell_main never closed on
    # its own - transports and dispatcher threads lived until interpreter
    # exit (Cluster.__exit__'s own docstring warns that can crash Python)
    monkeypatch.setattr(sys, "argv", ["radssh", "box.example.com"])
    made = []
    orig_init = _FakeCluster.__init__

    def record(self, *args, **kwargs):
        orig_init(self, *args, **kwargs)
        made.append(self)

    monkeypatch.setattr(_FakeCluster, "__init__", record)

    def boom(**kwargs):
        raise SystemExit(2)  # the playback fail-fast shape

    monkeypatch.setattr(shell_mod, "shell", boom)
    with pytest.raises(SystemExit):
        shell_mod.radssh_shell_main()
    # the session cluster (the one carrying hosts) must be closed despite
    # the raise; made[0] is jumpbox's empty plugin probe cluster
    owned = [m for m in made if m.hostlist]
    assert owned and owned[0].closed, [(m.hostlist, m.closed) for m in made]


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


def test_main_dials_the_arg_when_a_plugin_lookup_yields_nothing(
    main_env, monkeypatch, caplog, tmp_path
):
    # file_lookup returns a generator - unconditionally truthy - even when
    # the file holds nothing but comments. `if cluster:` counted that as a
    # hit, broke the plugin loop, and the for/else fallback never dialed
    # the arg: "Connecting to 0 hosts" with no explanation. The arg must
    # still be dialed literally, and the empty claim must be said out loud.
    import logging

    hosts_file = tmp_path / "hosts.txt"
    hosts_file.write_text("# only comments here\n")
    captured = []
    original_init = _FakeCluster.__init__

    def capture(self, hostlist, *args, **kwargs):
        # jumpbox.init passes auth positionally
        original_init(self, hostlist, *args, **kwargs)
        captured.append(list(self.hostlist))

    monkeypatch.setattr(_FakeCluster, "__init__", capture)
    monkeypatch.setattr(sys, "argv", ["radssh", str(hosts_file)])
    with caplog.at_level(logging.WARNING, logger="radssh"):
        shell_mod.radssh_shell_main()
    # jumpbox.init also builds an (empty) Cluster at plugin load, so look
    # for the entry in any captured hostlist, not just the first
    assert any((str(hosts_file), None) in cluster for cluster in captured)
    assert any("matched no hosts" in record.getMessage() for record in caplog.records)


def test_main_still_expands_a_plugin_lookup_that_yields_hosts(main_env, monkeypatch, tmp_path):
    # The other half of the contract: a non-empty lookup still claims the
    # arg and the literal name is NOT dialed alongside it.
    hosts_file = tmp_path / "hosts_full.txt"
    hosts_file.write_text("box1.example.org\nbox2.example.org\n")
    captured = []
    original_init = _FakeCluster.__init__

    def capture(self, hostlist, *args, **kwargs):
        # jumpbox.init passes auth positionally
        original_init(self, hostlist, *args, **kwargs)
        captured.append(list(self.hostlist))

    monkeypatch.setattr(_FakeCluster, "__init__", capture)
    monkeypatch.setattr(sys, "argv", ["radssh", str(hosts_file)])
    shell_mod.radssh_shell_main()
    expanded = [cluster for cluster in captured if cluster]
    assert expanded  # jumpbox's cluster is empty; the main one must not be
    assert ("box1.example.org", "box1.example.org") in expanded[0]
    assert ("box2.example.org", "box2.example.org") in expanded[0]
    assert str(hosts_file) not in [label for label, _host in expanded[0]]


def test_main_reports_the_session_banner_when_the_loglevel_allows_it(main_env, monkeypatch, capsys):
    # CRITICAL/ERROR is the quiet path; a visible loglevel prints the
    # startup dump an operator reads back to confirm which settings won
    main_env["loglevel"] = "INFO"
    helped = []
    monkeypatch.setattr(shell_mod.star, "star_help", lambda: helped.append(1))
    monkeypatch.setattr(sys, "argv", ["radssh", "box1.example.com"])
    shell_mod.radssh_shell_main()
    out = capsys.readouterr().out
    assert "*** Parallel Shell ***" in out
    assert "Using AuthManager:" in out
    assert helped == [1]


def test_main_points_logging_at_the_session_logdir(main_env, monkeypatch, tmp_path):
    # The session log is the record of what ran: logging must write
    # radssh.log inside the logdir the session prepared, not to stderr.
    # Fresh root handlers, so basicConfig takes effect the way it would
    # in a real process (pytest's logging plugin already holds the root).
    import logging

    logdir = tmp_path / "sess"
    main_env["logdir"] = str(logdir)
    root = logging.getLogger()
    saved = root.handlers[:]
    root.handlers = []
    try:
        monkeypatch.setattr(sys, "argv", ["radssh", "box1.example.com"])
        shell_mod.radssh_shell_main()
        written = [h.baseFilename for h in root.handlers if hasattr(h, "baseFilename")]
        assert str(logdir / "radssh.log") in written
    finally:
        for handler in root.handlers:
            if handler not in saved:
                handler.close()
        root.handlers[:] = saved


def test_main_ignores_a_non_numeric_socket_timeout(main_env, monkeypatch, capsys):
    # A typo'd socket.timeout must not raise out of startup: the session
    # runs on the interpreter's default timeout and says what it skipped
    main_env["socket.timeout"] = "soon"
    monkeypatch.setattr(sys, "argv", ["radssh", "box1.example.com"])
    shell_mod.radssh_shell_main()
    assert 'Ignoring non-numeric socket.timeout "soon"' in capsys.readouterr().out


def test_main_survives_a_non_numeric_histsize(main_env, monkeypatch, capsys, tmp_path):
    # $HISTSIZE is the user's environment, not a validated setting: an
    # exported empty string or a word must not end the session at startup
    # with a ValueError before the first prompt. History is still enabled.
    main_env["historyfile"] = str(tmp_path / "history")
    monkeypatch.setenv("HISTSIZE", "unlimited")
    monkeypatch.setattr(sys, "argv", ["radssh", "box1.example.com"])
    shell_mod.radssh_shell_main()
    out = capsys.readouterr().out
    assert 'Ignoring non-numeric HISTSIZE "unlimited"; using 1000 entries' in out
    assert "Shell exiting" in out


def test_make_console_uses_the_named_plugin_formatter():
    plugin = SimpleNamespace(colorize=lambda tag, text: iter(["ok\n"]))
    console = shell_mod._make_console(queue.Queue(1), "myplugin.colorize", {"myplugin": plugin}, 0)
    assert console.formatter is plugin.colorize


def test_make_console_colorizes_when_the_terminal_renders_ansi(monkeypatch, capsys):
    # shell.console=color is the default choice, not an explicit formatter:
    # with ANSI support the console picks up its own colorizer, escapes and all
    monkeypatch.setattr(shell_mod, "ansi_supported", lambda: True)
    monkeypatch.setattr(radssh.console, "ansi_supported", lambda: True)
    console = shell_mod._make_console(queue.Queue(1), "color", {}, 0)
    console.q.put((("h1.example.com", False), "up"))
    console.join()
    out = capsys.readouterr().out
    assert "\033[" in out
    assert "[h1.example.com] up" in out


def test_destinations_dials_literally_when_a_plugin_lookup_raises(caplog):
    # A plugin that blows up on the argument loses its claim; the argument
    # is still dialed as written instead of vanishing with the exception
    class Boom:
        def lookup(self, arg):
            raise OSError("hosts file unreadable")

    assert shell_mod._destinations(["box.example.com"], {"boom": Boom()}) == [
        ("box.example.com", None)
    ]
    assert any("Exception looking up" in record.getMessage() for record in caplog.records)
