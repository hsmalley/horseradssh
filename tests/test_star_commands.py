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
