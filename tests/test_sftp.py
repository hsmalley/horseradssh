"""*push / *run (radssh.plugins.sftp): the push-run-report-cleanup flow.

The report contract is the slice-2 design decision: every targeted host
gets exactly one HostResult — hosts whose transport the put skipped are
unreachable, a failed put outranks the exec outcome (fail closed), and
disabled hosts are never targeted. Cleanup runs by default and must not
clobber the script run's last_result.
"""

import hashlib
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

import radssh.plugins.sftp as sftp_plugin
from radssh.dispatcher import JobSummary
from radssh.ssh import CommandResult


def _ok_job(rc=0):
    result = CommandResult(
        command="run", return_code=rc, status="*** Complete ***", stdout=b"", stderr=b""
    )
    return JobSummary(True, 0, result, 1000.0)


def _raised_job(exc):
    return JobSummary(False, 1, exc, 1000.0)


class _FakeCluster:
    """Enough Cluster for script_file_runner: iteration, disabled, sftp/run/log/settings."""

    def __init__(self, hosts, put_result=None, run_result=None):
        self._hosts = list(hosts)
        self.disabled = set()
        self.put_result = put_result if put_result is not None else {}
        self.run_result = run_result if run_result is not None else {}
        self.put_calls = []
        self.run_calls = []
        self.logged = []
        self.settings_applied = []
        self.last_result = None

    def __iter__(self):
        return iter(self._hosts)

    def sftp(self, src, dst=None, attrs=None):
        self.put_calls.append((src, dst))
        return self.put_result

    def run_command(self, template, initial_input=None):
        self.run_calls.append(template)
        # A distinct object per call, so a missing restore of the exec
        # phase's last_result is observable
        self.last_result = SimpleNamespace(call=len(self.run_calls))
        return {} if template.startswith("rm -f") else self.run_result

    def log_result(self, logdir, **kwargs):
        self.logged.append(logdir)

    @contextmanager
    def settings(self, **kwargs):
        self.settings_applied.append(kwargs)
        yield


@pytest.fixture
def script(tmp_path):
    path = tmp_path / "deploy.sh"
    path.write_text("#!/bin/sh\ntrue\n")
    path.chmod(0o755)
    return path


def _push(cluster, logdir, *args):
    sftp_plugin.script_file_runner(cluster, logdir, "*push", *[str(a) for a in args])


def test_push_reports_every_target_then_cleans_up(script, tmp_path, capsys):
    cluster = _FakeCluster(
        ["h1", "h2"],
        put_result={"h1": _ok_job(), "h2": _ok_job()},
        run_result={"h1": _ok_job(), "h2": _ok_job(rc=1)},
    )
    _push(cluster, str(tmp_path), script, "--flag")

    out = capsys.readouterr().out
    digest = hashlib.sha256(script.read_bytes()).hexdigest()[:12]
    assert f"Pushed {script} (sha256:{digest}," in out
    assert "-> /tmp/deploy.sh" in out
    assert "h1: ok [0]" in out
    assert "h2: failed [1]" in out
    assert "2 hosts: 1 ok, 1 failed, 0 unreachable" in out

    # script_exec default wraps the run; cleanup is a raw rm fan-out
    assert cluster.run_calls == ['bash -c "/tmp/deploy.sh --flag"', "rm -f /tmp/deploy.sh"]
    # cleanup ran with output suppressed, and last_result is the script
    # run's again afterwards (so *result/log_result still see its output)
    assert cluster.settings_applied == [{"output_mode": "off"}]
    assert cluster.last_result.call == 1
    assert cluster.logged == [str(tmp_path)]


def test_keep_flag_retains_remote_script(script, capsys):
    cluster = _FakeCluster(["h1"], put_result={"h1": _ok_job()}, run_result={"h1": _ok_job()})
    _push(cluster, None, "--keep", script)

    capsys.readouterr()
    assert cluster.run_calls == ['bash -c "/tmp/deploy.sh"']
    assert cluster.logged == []


def test_failed_put_outranks_a_successful_looking_exec(script, capsys):
    # A stale copy at the same path can still execute: the push did not
    # deliver THIS script, so the record must say failed, with the put error
    cluster = _FakeCluster(
        ["h1", "h2"],
        put_result={"h1": _ok_job(), "h2": _raised_job(OSError("SFTP denied"))},
        run_result={"h1": _ok_job(), "h2": _ok_job()},
    )
    _push(cluster, None, script)

    out = capsys.readouterr().out
    assert "h2: failed" in out
    assert "SFTP denied" in out
    assert "1 ok, 1 failed, 0 unreachable" in out


def test_host_skipped_by_put_is_unreachable(script, capsys):
    # cluster.sftp() drops hosts with unusable transports silently — they
    # are absent from put_result but still targeted, so the report owes
    # them a record
    cluster = _FakeCluster(
        ["h1", "h2"],
        put_result={"h1": _ok_job()},
        run_result={"h1": _ok_job(), "h2": _ok_job()},
    )
    _push(cluster, None, script)

    out = capsys.readouterr().out
    assert "h2: unreachable" in out
    assert "1 ok, 0 failed, 1 unreachable" in out


def test_disabled_hosts_are_never_targeted(script, capsys):
    cluster = _FakeCluster(
        ["h1", "h2"],
        put_result={"h1": _ok_job(), "h2": _ok_job()},
        run_result={"h1": _ok_job(), "h2": _ok_job()},
    )
    cluster.disabled = {"h2"}
    _push(cluster, None, script)

    out = capsys.readouterr().out
    assert "h2" not in out
    assert "1 hosts: 1 ok, 0 failed, 0 unreachable" in out


def test_missing_script_reports_and_touches_nothing(capsys):
    cluster = _FakeCluster(["h1"])
    _push(cluster, None, "/nonexistent/deploy.sh")

    out = capsys.readouterr().out
    assert "deploy.sh" in out
    assert cluster.put_calls == []
    assert cluster.run_calls == []


def test_non_executable_script_reports_and_touches_nothing(tmp_path, capsys):
    script = tmp_path / "deploy.sh"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o644)
    cluster = _FakeCluster(["h1"])
    _push(cluster, None, script)

    assert "not executable" in capsys.readouterr().out
    assert cluster.put_calls == []


def test_keep_without_script_prints_usage(capsys):
    cluster = _FakeCluster(["h1"])
    sftp_plugin.script_file_runner(cluster, None, "*push --keep", "--keep")

    assert "Usage: *push [--keep]" in capsys.readouterr().out
    assert cluster.put_calls == []


def test_empty_script_exec_setting_runs_the_path_raw(script, monkeypatch, capsys):
    monkeypatch.setitem(sftp_plugin.settings, "script_exec", "")
    cluster = _FakeCluster(["h1"], put_result={"h1": _ok_job()}, run_result={"h1": _ok_job()})
    _push(cluster, None, script)

    capsys.readouterr()
    assert cluster.run_calls[0] == "/tmp/deploy.sh"


def test_both_names_register_the_same_handler():
    assert "*push" in sftp_plugin.star_commands
    assert "*run" in sftp_plugin.star_commands
    assert sftp_plugin.star_commands["*push"].handler is sftp_plugin.star_commands["*run"].handler
