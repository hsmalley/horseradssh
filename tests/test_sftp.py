"""*push / *run (radssh.plugins.sftp): the push-run-report-cleanup flow.

The report contract is the slice-2 design decision: every targeted host
gets exactly one HostResult — hosts whose transport the put skipped are
unreachable, a failed put outranks the exec outcome (fail closed), and
disabled hosts are never targeted. Cleanup runs by default and must not
clobber the script run's last_result.
"""

import hashlib
import threading
from contextlib import contextmanager
from types import SimpleNamespace

import paramiko
import pytest

import radssh.plugins.sftp as sftp_plugin
import radssh.ssh as ssh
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
        self.disabled_during_run = []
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
        self.disabled_during_run.append(set(self.disabled))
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
    dst = cluster.put_calls[0][1]
    assert f"Pushed {script} (sha256:{digest}," in out
    assert f"-> {dst}" in out
    assert "h1: ok [0]" in out
    assert "h2: failed [1]" in out
    assert "2 hosts: 1 ok, 1 failed, 0 unreachable" in out

    # script_exec default wraps the run; cleanup is a raw rm fan-out
    # (sh, not bash: busybox hosts have no bash - see the settings comment)
    assert cluster.run_calls == [f"sh -c '{dst} --flag'", f"rm -f {dst}"]
    # cleanup ran with output suppressed, and last_result is the script
    # run's again afterwards (so *result/log_result still see its output)
    assert cluster.settings_applied == [{"output_mode": "off"}]
    assert cluster.last_result.call == 1
    assert cluster.logged == [str(tmp_path)]


def test_keep_flag_retains_remote_script(script, capsys):
    cluster = _FakeCluster(["h1"], put_result={"h1": _ok_job()}, run_result={"h1": _ok_job()})
    _push(cluster, None, "--keep", script)

    capsys.readouterr()
    # One token, no quoting needed: sh -c takes it as the script as-is
    assert cluster.run_calls == [f"sh -c {cluster.put_calls[0][1]}"]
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


class _LiveSession:
    """Live non-paramiko session: the mitogen back end's shape."""

    def is_active(self):
        return True

    def is_authenticated(self):
        return True


class _SFTPClient:
    def __init__(self):
        self.closed = False

    def get(self, path, local):
        pass

    def stat(self, path):
        return SimpleNamespace(st_mode=0o644, st_uid=0, st_gid=0, st_size=4)

    def close(self):
        self.closed = True


def test_propagate_fetch_dials_paramiko_for_a_live_non_paramiko_source(monkeypatch, capsys):
    # Purpose: *propagate's source fetch takes the same per-host fallback
    # cluster.sftp does. History: the isinstance guard printed "has no
    # authenticated connection" for a live mitogen session - the wrong
    # condition on a host that was up and reachable.
    client = _SFTPClient()
    dials = []
    closes = []
    dialed_transport = SimpleNamespace(open_sftp_client=lambda: client)

    def dial(host, conn, auth, sshconfig):
        dials.append((host, conn))
        return dialed_transport

    monkeypatch.setattr(ssh, "connection_worker", dial)
    monkeypatch.setattr(ssh, "close_connection", closes.append)

    put = []
    cluster = SimpleNamespace(
        connections={"h1": _LiveSession()},
        host_specs={"h1": "192.0.2.10"},
        auth=object(),
        get_ssh_config=lambda label, spec=None: {},
        locate=lambda name: "h1",
        sftp=lambda src, dst, attrs=None: put.append((dst, attrs)),
    )

    sftp_plugin.propagate_file(cluster, None, "*propagate", "h1:/etc/motd")

    out = capsys.readouterr().out
    assert "Fetching master copy" in out and "Pushing master copy" in out
    assert dials == [("h1", "192.0.2.10")]
    assert put and put[0][0] == "/etc/motd"
    assert closes == [dialed_transport]  # the one-shot dial closed
    assert client.closed


def test_propagate_fetches_from_a_live_paramiko_source_without_dialing(monkeypatch):
    # Purpose: the reworked close path must not change the original one -
    # a live paramiko source transfers in place, borrowed, never dialed.
    client = _SFTPClient()
    dials = []
    monkeypatch.setattr(ssh, "connection_worker", lambda *args: dials.append(args))

    class _Live(paramiko.Transport):
        def __init__(self):
            threading.Thread.__init__(self)

        def is_authenticated(self):
            return True

        def open_sftp_client(self):
            return client

    put = []
    cluster = SimpleNamespace(
        connections={"h1": _Live()},
        locate=lambda name: "h1",
        sftp=lambda src, dst, attrs=None: put.append(dst),
    )

    sftp_plugin.propagate_file(cluster, None, "*propagate", "h1:/etc/motd")

    assert dials == []  # the live transport was borrowed, not redialed
    assert put == ["/etc/motd"]
    assert client.closed


def test_propagate_refuses_a_parked_failure_by_name(monkeypatch, capsys):
    # Purpose: a failed connect parks an Exception - refuse by name rather
    # than raising AttributeError out of open_sftp_client(), and never
    # dial for a host the cluster already failed to reach.
    monkeypatch.setattr(
        ssh, "connection_worker", lambda *args: pytest.fail("must not dial a parked failure")
    )
    cluster = SimpleNamespace(
        connections={"h1": Exception("Failed to connect/Ctrl-C")},
        locate=lambda name: "h1",
    )

    sftp_plugin.propagate_file(cluster, None, "*propagate", "h1:/etc/motd")

    assert "has no authenticated connection" in capsys.readouterr().out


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


def test_push_arguments_arrive_in_the_script_verbatim(tmp_path, capsys):
    # Pre-fix: args were space-joined inside sh -c "..." — "a b" split into
    # two arguments, $(whoami) evaluated on the remote host, and an
    # embedded double quote broke the command line. End-to-end proof
    # through a real sh, exactly as sshd would run the command.
    import subprocess

    echoargs = tmp_path / "echoargs.sh"
    echoargs.write_text('#!/bin/sh\nfor a in "$@"; do printf "[%s]\\n" "$a"; done\n')
    echoargs.chmod(0o755)

    cmd = sftp_plugin._remote_command(str(echoargs), ["a b", "$(whoami)", 'it"s', "it's"])
    done = subprocess.run(cmd, shell=True, capture_output=True, text=True, check=True)

    assert done.stdout.splitlines() == ["[a b]", "[$(whoami)]", '[it"s]', "[it's]"]
    capsys.readouterr()


def test_remote_command_quotes_the_line_for_the_wrapper(script, capsys):
    # The wrapper's %s receives the whole line as one quoted token — the
    # default template itself carries no quotes to fight with
    cmd = sftp_plugin._remote_command(str(script), ["a b", "$(id)"])
    assert sftp_plugin.settings["script_exec"] == "sh -c %s"
    assert cmd.startswith("sh -c '") and cmd.endswith("'")
    assert "'$(id)'" in cmd  # single-quoted: the remote shell cannot expand it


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
    assert cluster.run_calls[0] == cluster.put_calls[0][1]


def test_push_destination_is_not_the_predictable_basename(script, capsys):
    # /tmp is shared: a name derived only from the local basename can be
    # pre-planted by anyone on the target host before the push runs, and a
    # planted file then executes instead of (or ahead of) the pushed script
    first = _FakeCluster(["h1"], put_result={"h1": _ok_job()}, run_result={"h1": _ok_job()})
    second = _FakeCluster(["h1"], put_result={"h1": _ok_job()}, run_result={"h1": _ok_job()})
    _push(first, None, "--keep", script)
    _push(second, None, "--keep", script)
    dst1, dst2 = first.put_calls[0][1], second.put_calls[0][1]
    assert dst1 != f"/tmp/{script.name}"
    assert dst1 != dst2
    assert dst1.startswith("/tmp/") and script.name in dst1
    capsys.readouterr()


def test_failed_put_host_never_executes_the_script(script, capsys):
    # The fan-out skips the host whose put failed, so a stale or planted
    # file at that path never runs - only the report says "failed"
    cluster = _FakeCluster(
        ["h1", "h2"],
        put_result={"h1": _ok_job(), "h2": _raised_job(OSError("SFTP denied"))},
        run_result={"h1": _ok_job(), "h2": _ok_job()},
    )
    _push(cluster, None, script)

    assert cluster.disabled_during_run[0] == {"h2"}
    # The session's enabled set is restored afterwards: the cleanup rm and
    # everything later see exactly the pre-push state
    assert cluster.disabled == set()
    assert cluster.disabled_during_run[1] == set()
    assert "h2: failed" in capsys.readouterr().out


def test_both_names_register_the_same_handler():
    assert "*push" in sftp_plugin.star_commands
    assert "*run" in sftp_plugin.star_commands
    assert sftp_plugin.star_commands["*push"].handler is sftp_plugin.star_commands["*run"].handler


def test_cleanup_quotes_the_remote_path(script, tmp_path, monkeypatch, capsys):
    # rm -f {dstfile} went to the remote shell unquoted: a temp_dir with
    # whitespace or metacharacters was word-split (or worse) by the remote
    # shell. The path must arrive as exactly one argument.
    import shlex

    spaced = tmp_path / "sp ace;dir"
    monkeypatch.setitem(sftp_plugin.settings, "temp_dir", str(spaced))
    cluster = _FakeCluster(["h1"], put_result={"h1": _ok_job()}, run_result={"h1": _ok_job()})
    _push(cluster, None, script)
    capsys.readouterr()

    dst = cluster.put_calls[0][1]
    rm_call = cluster.run_calls[-1]
    assert rm_call == "rm -f " + shlex.quote(dst)
    assert shlex.split(rm_call) == ["rm", "-f", dst]  # one path argument


def test_sftp_completer_local_remote_boundaries():
    # after_space separates "still on arg 1" from "arg 2": "*sftp " must
    # complete REMOTE and "*sftp /data " LOCAL, not the reverse
    calls = []
    fake = SimpleNamespace(
        complete_local_path=lambda *a: calls.append("local"),
        complete_remote_path=lambda *a: calls.append("remote"),
    )
    sftp_plugin.custom_completer(fake, "*sftp ", "/data", "", 0)
    assert calls == ["local"]  # first argument not started yet
    calls.clear()
    sftp_plugin.custom_completer(fake, "*sftp /da", "/da", "", 0)
    assert calls == ["local"]  # first argument partial
    calls.clear()
    sftp_plugin.custom_completer(fake, "*sftp /data ", "/ot", "", 0)
    assert calls == ["remote"]  # second argument
    calls.clear()
    sftp_plugin.custom_completer(fake, "*sftp --keep ", "/d", "", 0)
    assert calls == ["local"]  # --keep shifts, still first path
