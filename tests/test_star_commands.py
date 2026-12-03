"""Regression tests for radssh.star_commands reporting output."""

from types import SimpleNamespace

from radssh.ssh import Quota
from radssh.star_commands import star_quota


def test_quota_report_names_each_limit_separately(capsys):
    star_quota(SimpleNamespace(quota=Quota()), None, "*quota")
    report = capsys.readouterr().out
    # Pre-fix: the disabled line-limit branch printed the byte-limit label
    assert "Output Line Limit: Unlimited" in report
    assert report.count("Output Byte Limit") == 1
    assert "Idle (not Total) Time" in report


def test_starcommand_argument_message_is_singular_for_one(capsys):
    # *sftp/*run declare min_args=1; "takes at least 1 arguments" reads wrong
    from radssh.plugins import StarCommand

    def handler(cluster, logdir, cmd, *args):
        raise AssertionError("handler must not run without its argument")

    command = StarCommand(handler, min_args=1, help_text="pass a file")
    command(None, None, "*sftp")
    out = capsys.readouterr().out
    assert "*sftp takes at least 1 argument" in out
    assert "1 arguments" not in out


class _FakeCluster(list):
    disabled = ()


def _fake_cluster(names, disabled=()):
    cluster = _FakeCluster(names)
    cluster.disabled = list(disabled)
    return cluster


def test_star_shell_spawns_explicit_shell_scoped_to_the_child(monkeypatch):
    # Audit 2.4: os.system handed the line to /bin/sh; subprocess.run on an
    # argument list hands it to nothing, and $SHELL picks the subshell.
    import radssh.star_commands as star_commands

    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs

    monkeypatch.setattr(star_commands.subprocess, "run", fake_run)
    monkeypatch.setenv("SHELL", "/usr/bin/fish")
    star_commands.star_shell(_fake_cluster(["huey", "dewey", "louie"], ["louie"]), None, "*sh")

    assert captured["args"] == ["/usr/bin/fish"]
    assert "shell" not in captured["kwargs"]  # no shell parses anything
    env = captured["kwargs"]["env"]
    assert env["RADSSH_CONNECTIONS"] == "huey dewey"
    assert env["PS1"] == "(RadSSH subshell) $ "


def test_star_shell_falls_back_to_bash_without_shell(monkeypatch):
    import radssh.star_commands as star_commands

    captured = {}
    monkeypatch.setattr(
        star_commands.subprocess, "run", lambda args, **kwargs: captured.update(args=args)
    )
    monkeypatch.delenv("SHELL", raising=False)
    star_commands.star_shell(_fake_cluster(["huey"]), None, "*sh")
    assert captured["args"] == ["bash"]
