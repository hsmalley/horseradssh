"""Regression tests for radssh.star_commands reporting output."""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from radssh.console import RadSSHConsole, monochrome
from radssh.plugins import StarCommand
from radssh.ssh import Cluster, Quota
from radssh.star_commands import star_get, star_quota


def test_quota_report_names_each_limit_separately(capsys):
    star_quota(SimpleNamespace(quota=Quota()), None, "*quota")
    report = capsys.readouterr().out
    # Pre-fix: the disabled line-limit branch printed the byte-limit label
    assert "Output Line Limit: Unlimited" in report
    assert report.count("Output Byte Limit") == 1
    assert "Idle (not Total) Time" in report


def test_starcommand_argument_message_is_singular_for_one(capsys):
    # *sftp/*run declare min_args=1; "takes at least 1 arguments" reads wrong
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


def test_quota_set_is_atomic_against_a_bad_value(capsys):
    quota = Quota()
    quota.time_limit, quota.byte_limit, quota.line_limit = 1, 2, 3
    star_quota(SimpleNamespace(quota=quota), None, "*quota", "10", "not-a-number")
    # Pre-fix: time_limit had already been overwritten before int() raised,
    # leaving the quota half-changed with no warning of which part stuck
    assert (quota.time_limit, quota.byte_limit, quota.line_limit) == (1, 2, 3)
    assert "Usage: *quota" in capsys.readouterr().out


def test_quota_partial_set_leaves_unmentioned_limits_alone(capsys):
    quota = Quota()
    quota.byte_limit = 7
    star_quota(SimpleNamespace(quota=quota), None, "*quota", "30")
    assert quota.time_limit == 30.0
    assert quota.byte_limit == 7
    assert quota.line_limit == 0


def _transfer_cluster(monkeypatch, results):
    """Real Cluster whose run_command is a recorder: captures the byte cap
    in force at call time, then returns the scripted per-host jobs."""
    cluster = Cluster(
        [],
        console=RadSSHConsole(formatter=monochrome),
        defaults={"ssh_config": ""},
    )
    seen: dict[str, int] = {}

    def fake_run(template, initial_input=None):
        seen["byte_limit"] = cluster.quota.byte_limit
        return results

    monkeypatch.setattr(cluster, "run_command", fake_run)
    return cluster, seen


def test_star_get_suspends_the_byte_cap_for_the_transfer(tmp_path, monkeypatch):
    # File bytes ride captured stdout; a byte abort leaves return_code unset
    # and the disk write below never happens, so the cap must be suspended
    # for the transfer and restored afterwards
    host = "node1.example.test"
    job = SimpleNamespace(
        completed=True, result=SimpleNamespace(return_code=0, stdout=b"file-bytes")
    )
    cluster, seen = _transfer_cluster(monkeypatch, {host: job})
    star_get(cluster, str(tmp_path), "*get /etc/hosts", "/etc/hosts")
    assert seen["byte_limit"] == 0  # suspended for the run
    assert cluster.quota.byte_limit == 4194304  # restored to the default
    saved = tmp_path / "files" / host / "hosts"
    assert saved.read_bytes() == b"file-bytes"


def test_star_get_disambiguates_colliding_basenames(tmp_path, monkeypatch):
    # Pre-fix: *get /etc/hosts /tmp/hosts wrote both to files/<host>/hosts,
    # the second silently eating the first - evidence loss in the command
    # that exists to gather evidence (F-040)
    host = "node1.example.test"
    job = SimpleNamespace(
        completed=True, result=SimpleNamespace(return_code=0, stdout=b"file-bytes")
    )
    cluster, seen = _transfer_cluster(monkeypatch, {host: job})
    star_get(cluster, str(tmp_path), "*get /etc/hosts /tmp/hosts", "/etc/hosts", "/tmp/hosts")
    assert (tmp_path / "files" / host / "hosts").read_bytes() == b"file-bytes"
    assert (tmp_path / "files" / host / "hosts.2").read_bytes() == b"file-bytes"


def test_tar_suspends_the_byte_cap_for_the_transfer(tmp_path, monkeypatch):
    # Same contract as *get: an archive cut mid-stream is a corrupt archive
    from radssh.plugins.tar import tar_command

    host = "node1.example.test"
    job = SimpleNamespace(
        completed=True,
        result=SimpleNamespace(status="*** Complete ***", return_code=0, stdout=b"tar-bytes"),
    )
    cluster, seen = _transfer_cluster(monkeypatch, {host: job})
    tar_command(cluster, str(tmp_path), "*tar /etc/hosts", "/etc/hosts")
    assert seen["byte_limit"] == 0
    assert cluster.quota.byte_limit == 4194304
    archives = list(tmp_path.glob("tarfile_*_*.tar"))
    assert len(archives) == 1
    assert archives[0].read_bytes() == b"tar-bytes"


def test_result_readers_report_no_prior_run_instead_of_crashing(capsys):
    # last_result is None until a command runs; every reader that
    # dereferenced it directly surfaced as
    # "Invoking *command failed: 'NoneType' object has no attribute 'get'"
    from radssh.plugins.grep import star_grep, star_match
    from radssh.plugins.lines import lines as star_lines
    from radssh.plugins.lines import words as star_words
    from radssh.star_commands import star_result

    cluster = SimpleNamespace(last_result=None, enable=lambda hosts: None)
    star_grep(cluster, None, "*grep needle")
    star_match(cluster, None, "*match needle")
    star_lines(cluster, None, "*lines")
    star_words(cluster, None, "*words")
    star_result(cluster, None, "*result")
    out = capsys.readouterr().out
    assert out.count("no command has been run yet") == 5


def test_match_without_results_never_disables_the_cluster(capsys):
    # The dangerous variant: an empty enable list means "no host matched",
    # and Cluster.enable([]) disables everything. Guard must return first.
    enabled = []
    cluster = SimpleNamespace(last_result=None, enable=enabled.append)
    from radssh.plugins.grep import star_match

    star_match(cluster, None, "*nomatch anything")
    assert enabled == []


class _QuietConsole:
    """Stands in for RadSSHConsole's quiet() save/restore contract."""

    def __init__(self):
        self.mode = False

    def quiet(self, enable=True):
        prior = self.mode
        self.mode = enable
        return prior


def test_tar_reports_the_jobs_outcome_instead_of_none_type(tmp_path, capsys):
    import radssh.plugins.tar as tar_plugin

    console = _QuietConsole()
    cluster = SimpleNamespace(
        console=console,
        settings=lambda **overrides: nullcontext(cluster),
        run_command=lambda cmd: {"h1": SimpleNamespace(completed=False, result=ValueError("boom"))},
    )
    tar_plugin.tar_command(cluster, str(tmp_path), "*tar", "somefile")

    # Pre-fix: the failure branch ran traceback.print_exc() outside any
    # handler, printing "NoneType: None" instead of the job's actual error
    out = capsys.readouterr().out
    assert "ValueError" in out
    assert "NoneType" not in out
    # This path also leaves quiet off, as it always did
    assert console.mode is False


def test_tar_restores_console_quiet_when_run_command_raises(tmp_path):
    # The path the finally block exists for: an exception mid-command used
    # to skip the restore entirely, and every later command in the session
    # printed nothing with no explanation
    import radssh.plugins.tar as tar_plugin

    console = _QuietConsole()

    def boom(cmd):
        raise RuntimeError("dispatch exploded")

    cluster = SimpleNamespace(
        console=console,
        settings=lambda **overrides: nullcontext(cluster),
        run_command=boom,
    )
    with pytest.raises(RuntimeError):
        tar_plugin.tar_command(cluster, str(tmp_path), "*tar", "somefile")
    assert console.mode is False


def test_tar_skips_an_aborted_force_tty_result_and_saves_the_normal_one(tmp_path, capsys):
    # force_tty reports rc 0 whatever ended the command: without the
    # marker check, a Ctrl-C'd run's partial stdout was saved as a
    # complete archive
    import radssh.plugins.tar as tar_plugin

    console = _QuietConsole()
    aborted = SimpleNamespace(
        completed=True,
        result=SimpleNamespace(
            return_code=0,
            stdout=b"partial tar bytes",
            status="*** <Ctrl-C> Abort ***",
        ),
    )
    ok = SimpleNamespace(
        completed=True,
        result=SimpleNamespace(
            return_code=0,
            stdout=b"complete tar bytes",
            status="*** Complete ***",
        ),
    )
    cluster = SimpleNamespace(
        console=console,
        settings=lambda **overrides: nullcontext(cluster),
        run_command=lambda cmd: {"h1": aborted, "h2": ok},
    )

    tar_plugin.tar_command(cluster, str(tmp_path), "*tar", "somefile")

    out = capsys.readouterr().out
    saved = sorted(p.name for p in tmp_path.glob("tarfile_*"))
    assert len(saved) == 1 and "h2" in saved[0]
    assert (tmp_path / saved[0]).read_bytes() == b"complete tar bytes"
    assert "h1: tar archive not saved - *** <Ctrl-C> Abort ***" in out
    assert console.mode is False


def test_starcommand_help_text_fallback_without_docstring():
    # write-a-plugin.md quotes this placeholder text verbatim; keep the doc
    # claim honest
    def undocumented(cluster, logdir, cmd, *args):
        pass

    command = StarCommand(undocumented)
    assert command.synopsis == "Synopsis not provided and no docstring available"
    assert command.help_text == "Help not provided and no docstring available"


def test_tar_quotes_arguments_and_passes_option_flags_through(tmp_path, capsys):
    # *tar must quote its arguments: "/x; reboot" is one path, not two
    # remote commands
    import radssh.plugins.tar as tar_plugin

    captured = []
    cluster = SimpleNamespace(
        console=_QuietConsole(),
        settings=lambda **overrides: nullcontext(cluster),
        run_command=lambda cmd: captured.append(cmd) or {},
    )
    tar_plugin.tar_command(cluster, str(tmp_path), "*tar", "f.tgz", "/etc/shadow; reboot")
    tar_plugin.tar_command(cluster, str(tmp_path), "*tgz", "--exclude=logs", "dir with space")
    assert captured == [
        "tar -cv f.tgz '/etc/shadow; reboot'",
        # shlex's safe set leaves option flags alone - *tar options still work
        "tar -cvz --exclude=logs 'dir with space'",
    ]
    capsys.readouterr()


def test_tar_without_a_logdir_prints_a_message_and_runs_nothing(capsys):
    # with the empty (stdout-only) logdir the archive path would resolve
    # to the cwd; with None os.path.join raises TypeError mid-command -
    # refuse instead
    import radssh.plugins.tar as tar_plugin

    captured = []
    console = _QuietConsole()
    cluster = SimpleNamespace(console=console, run_command=lambda cmd: captured.append(cmd) or {})
    tar_plugin.tar_command(cluster, "", "*tar", "f.tgz")
    out = capsys.readouterr().out
    assert "*tar needs a session logdir" in out
    assert captured == []
    assert console.mode is False  # guard runs before the quiet() toggle


def test_record_without_a_logdir_refuses_instead_of_raising(capsys):
    # the relative-tape fallback must not join an absent logdir
    # unconditionally
    import radssh.plugins.vcr as vcr_plugin

    vcr_plugin.vcr = None
    cluster = SimpleNamespace(user_vars={})
    vcr_plugin.record(cluster, None, "*record", "tape1")
    out = capsys.readouterr().out
    assert "*record needs a session logdir" in out
    assert vcr_plugin.vcr is None  # nothing started, no TypeError
    # an explicit path with a directory still works without a logdir
    vcr_plugin.record(cluster, None, "*record", "/tmp/definitely-not-reached.tape")
    started = vcr_plugin.vcr
    assert started is not None and started.filename == "/tmp/definitely-not-reached.tape"
    vcr_plugin.vcr = None
    started.filename += ".stop"  # keep eject() from writing the tape at exit


def test_record_saves_variables_with_secret_names_redacted(tmp_path, capsys):
    # user_vars fills from input() at % prompts, so a %PASSWORD% must not
    # land in <tape>.vars verbatim; an explicit tape path can also land
    # outside the 0700 session logdir
    import radssh.plugins.vcr as vcr_plugin

    vcr_plugin.vcr = None
    cluster = SimpleNamespace(user_vars={"PASSWORD": "s3cret", "PATH": "/bin"})
    vcr_plugin.record(cluster, str(tmp_path), "*record", "tape.vcr")
    vcr_plugin.vcr.feed("uptime")
    vcr_plugin.vcr.save()

    out = capsys.readouterr().out
    assert ".vars" in out and "redacted" in out
    vars_text = (tmp_path / "tape.vcr.vars").read_text()
    assert "s3cret" not in vars_text
    assert "<redacted>" in vars_text and "/bin" in vars_text
    assert cluster.user_vars["PASSWORD"] == "s3cret"  # live dict untouched
    vcr_plugin.vcr = None


def test_vcr_save_terminates_lines_and_empties_the_buffer(tmp_path, capsys):
    # save() joined buffered lines with "\n" and kept them: a later save to
    # the same tape glued onto the unterminated last line ("a\nbc"), and a
    # second save (record stop, then the atexit eject) duplicated entries.
    import radssh.plugins.vcr as vcr_plugin

    vcr_plugin.vcr = None
    tape = tmp_path / "tape.vcr"
    rec = vcr_plugin.Recorder(str(tape))
    rec.feed("uptime")
    rec.feed("df -h")

    assert rec.save() == 2
    assert rec.data == []  # drained: a repeat save writes nothing
    assert rec.save() == 0
    assert tape.read_text() == "uptime\ndf -h\n"

    rec2 = vcr_plugin.Recorder(str(tape))
    rec2.feed("whoami")
    rec2.save()
    assert tape.read_text() == "uptime\ndf -h\nwhoami\n"  # no glue
    capsys.readouterr()


def test_call_reports_a_command_that_raises_instead_of_propagating(monkeypatch, capsys, caplog):
    # call() is the shell's *command dispatcher: one plugin command blowing
    # up must print the failure and return, not unwind into the shell loop
    import logging

    from radssh.star_commands import call, commands

    def boom(cluster, logdir, cmd, *args):
        raise RuntimeError("plugin bug")

    monkeypatch.setitem(commands, "*boom", boom)
    with caplog.at_level(logging.DEBUG, logger="radssh"):
        assert call(None, None, "*boom arg") is None

    out = capsys.readouterr().out
    assert "Invoking *command failed: RuntimeError('plugin bug')" in out
    # the traceback is logged at debug for the operator, error for the console
    assert "Traceback (most recent call last)" in caplog.text


def test_call_routes_an_unknown_command_to_help(capsys):
    # No match means the full *help listing, not an error
    from radssh.star_commands import call

    assert call(None, None, "*nonsense here") is None
    out = capsys.readouterr().out
    assert "*retry -" in out
    assert "Invoking *command failed" not in out


def test_vars_accepts_digit_names_prep_command_actually_substitutes(capsys, monkeypatch):
    # *vars validated only start/end "%", while prep_command scanned
    # %[a-zA-Z_]+%: %host1% could be defined here and was then sent to
    # the remote host as a literal. One shared class accepts digits on
    # both sides now (the expander side is pinned in test_ssh.py).
    from radssh.star_commands import star_vars

    cluster = SimpleNamespace(user_vars={})
    monkeypatch.setattr("builtins.input", lambda prompt: "alpha")
    star_vars(cluster, None, "*vars %host1%", "%host1%")
    assert cluster.user_vars == {"%host1%": "alpha"}

    capsys.readouterr()
    star_vars(cluster, None, "*vars %not a name%", "%not a name%")
    assert 'must start and end with "%"' in capsys.readouterr().out
    assert "%not a name%" not in cluster.user_vars  # rejected before prompting


def _filter_cluster(outputs):
    """Cluster stand-in for *match/*nomatch: records what enable() was given."""

    def job(output):
        return SimpleNamespace(completed=True, result=SimpleNamespace(stdout=output, stderr=b""))

    class FakeCluster:
        defaults = {"character_encoding": "UTF-8"}

        def __init__(self, outputs):
            self.last_result = {host: job(out) for host, out in outputs.items()}
            self.enabled = None

        def __iter__(self):
            return iter(self.last_result)

        def enable(self, hosts):
            self.enabled = hosts

    return FakeCluster(outputs)


def test_match_with_results_but_no_hits_leaves_enable_alone(capsys):
    # With results present but nothing matching, enable([]) would disable
    # every host in the cluster. *match must print and make no change -
    # the same contract *err already has - while a real hit still enables.
    from radssh.plugins.grep import star_match

    miss = _filter_cluster({"h1": b"all good\n", "h2": b"still fine\n"})
    star_match(miss, None, "*match needle")
    assert miss.enabled is None  # no enable() call at all
    out = capsys.readouterr().out
    assert "No hosts matched" in out and "No change to *enable" in out

    hit = _filter_cluster({"h1": b"a needle here\n", "h2": b"all good\n"})
    star_match(hit, None, "*match needle")
    assert hit.enabled == ["h1"]
    assert "Enabling:" in capsys.readouterr().out


def test_nomatch_selects_the_complement_even_when_it_is_empty(capsys):
    # *nomatch enables the hosts that did NOT match: when every host matched,
    # the requested state is an empty enabled set, not "keep running" - the
    # zero-match *match guard must not apply here. The star sweep pins the
    # same behavior against a live fleet (*nomatch OpenSSH).
    from radssh.plugins.grep import star_match

    all_match = _filter_cluster({"h1": b"OpenSSH_9.0\n", "h2": b"OpenSSH_9.2\n"})
    star_match(all_match, None, "*nomatch OpenSSH")
    assert all_match.enabled == []
    assert "Enabling:" in capsys.readouterr().out

    partial = _filter_cluster({"h1": b"OpenSSH_9.0\n", "h2": b"dropbear\n"})
    star_match(partial, None, "*nomatch OpenSSH")
    assert partial.enabled == ["h2"]
