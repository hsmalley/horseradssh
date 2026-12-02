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
