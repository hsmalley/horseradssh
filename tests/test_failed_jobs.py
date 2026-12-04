"""Failed jobs must not take down the readers that follow them.

A failed job's JobSummary.result is the exception itself, not a
CommandResult. Several readers assumed .stdout/.return_code and raised
AttributeError, which abandoned the hosts queued behind the failure:
ordered output stopped printing, and *grep/*lines/*match aborted.
"""

import warnings
from types import SimpleNamespace

import radssh.plugins.jumpbox as jumpbox
import radssh.ssh as ssh
from radssh.authmgr import AuthManager
from radssh.console import RadSSHConsole, monochrome
from radssh.plugins.grep import star_grep, star_match
from radssh.plugins.lines import lines as star_lines


class _FakeCluster:
    """Only the surface star_grep/star_match/lines touch."""

    def __init__(self):
        self.defaults = {"character_encoding": "utf-8"}
        self.last_result = {
            "good": SimpleNamespace(
                completed=True,
                result=SimpleNamespace(
                    stdout=b"match me\n",
                    stderr=b"",
                    status="*** Complete ***",
                    return_code=0,
                ),
            ),
            "bad": SimpleNamespace(completed=False, result=ValueError("connection failed")),
        }
        self.connections = dict.fromkeys(self.last_result)
        self.enabled = None

    def __iter__(self):
        return iter(self.last_result)

    def enable(self, hosts):
        self.enabled = hosts


def test_star_grep_scans_good_hosts_and_skips_failed(capsys):
    star_grep(_FakeCluster(), None, "*grep match")
    assert "match me" in capsys.readouterr().out


def test_star_lines_histogram_skips_failed(capsys):
    star_lines(_FakeCluster(), None, "*lines")
    out = capsys.readouterr().out
    assert "match me" in out
    assert "ValueError" not in out


def test_star_lines_and_words_exclude_an_aborted_force_tty_run(capsys):
    # force_tty reports return code 0 whatever ended the command: the
    # marker must decide, or a Ctrl-C'd partial output counts as a full
    # result in the histogram
    from radssh.plugins.lines import words as star_words

    cluster = _FakeCluster()
    cluster.last_result["aborted"] = SimpleNamespace(
        completed=True,
        result=SimpleNamespace(
            stdout=b"partial junk\n",
            stderr=b"",
            status="*** <Ctrl-C> Abort ***",
            return_code=0,
        ),
    )
    cluster.connections = dict.fromkeys(cluster.last_result)

    star_lines(cluster, None, "*lines")
    star_words(cluster, None, "*words")

    out = capsys.readouterr().out
    assert "match me" in out
    assert "partial junk" not in out
    assert "junk" not in out


def test_star_match_enables_only_hosts_with_results():
    cluster = _FakeCluster()
    star_match(cluster, None, "*match match")
    assert cluster.enabled == ["good"]


def test_ordered_mode_drains_past_failed_jobs(monkeypatch, capsys):
    # Pre-fix: the first failed result raised AttributeError inside the
    # ordered-consumption loop, so every host queued behind it lost its output
    def boom(*args, **kwargs):
        raise RuntimeError("dispatch failed")

    monkeypatch.setattr(ssh, "exec_command", boom)
    console = RadSSHConsole(formatter=monochrome)
    cluster = ssh.Cluster(
        [],
        console=console,
        defaults={"output_mode": "ordered", "ordered_placeholder": "on", "ssh_config": ""},
    )
    try:
        cluster.connections = {"alpha": object(), "beta": object()}
        result = cluster.run_command("uptime")
        assert len(result) == 2
        out = capsys.readouterr().out
        assert out.count("[No Output]") == 2, out
    finally:
        cluster.close_connections()


def test_ordered_mode_skips_hosts_with_no_submitted_command(monkeypatch, capsys):
    # Pre-fix: a host whose command line failed substitution stayed in
    # ordered_list and blocked every host behind it forever
    monkeypatch.setattr(
        ssh.Cluster,
        "prep_command",
        lambda self, cmd, target: None if target == "alpha" else cmd,
    )
    submitted = []

    def record(host, *args):
        submitted.append(host)
        raise RuntimeError("stop here")

    monkeypatch.setattr(ssh, "exec_command", record)
    console = RadSSHConsole(formatter=monochrome)
    cluster = ssh.Cluster(
        [],
        console=console,
        defaults={"output_mode": "ordered", "ordered_placeholder": "on", "ssh_config": ""},
    )
    try:
        cluster.connections = {"alpha": object(), "beta": object()}
        cluster.run_command("uptime")
        assert submitted == ["beta"]
        assert "[No Output]" in capsys.readouterr().out
    finally:
        cluster.close_connections()


def test_jumpbox_add_survives_connection_failure(monkeypatch):
    # Pre-fix: the finally block assigned t when connection_worker had raised,
    # so UnboundLocalError masked the real connection error
    jumpbox.init(defaults={"ssh_config": ""}, auth=AuthManager(auth_file=None, try_auth_none=False))

    def boom(*args, **kwargs):
        raise OSError("no route to host")

    monkeypatch.setattr(jumpbox.ssh, "connection_worker", boom)
    jumpbox.add_jumpbox("badhop")
    assert "badhop" not in jumpbox.jb.cluster.connections


def test_jumpbox_reauth_carries_the_typed_password_without_deprecated_kwargs(monkeypatch):
    # Pre-fix: include_agent=False/include_userkeys=False warned
    # (FutureWarning) and were ignored — the code claimed a keyless reauth
    # it did not perform, and the interactive jump path printed the warning
    jumpbox.init(defaults={"ssh_config": ""}, auth=AuthManager(auth_file=None, try_auth_none=False))
    try:
        attempts = []
        closed = []

        def always_unauthenticated(host, transport, auth, sshconfig=None):
            attempts.append((auth, sshconfig))
            # a real failed attempt is a paramiko Transport; close() must run
            # on the one being replaced by the next attempt
            return SimpleNamespace(
                is_authenticated=lambda: False, close=lambda: closed.append(host)
            )

        monkeypatch.setattr(jumpbox.ssh, "connection_worker", always_unauthenticated)
        monkeypatch.setattr("builtins.input", lambda _prompt: "jane")
        monkeypatch.setattr(jumpbox.getpass, "getpass", lambda _prompt: "typed-pw")

        with warnings.catch_warnings():
            warnings.simplefilter("error", FutureWarning)
            jumpbox.add_jumpbox("hop1")

        # One initial attempt plus three prompted retries, each reauth
        # carrying the password the operator typed
        assert len(attempts) == 4
        # ~/.ssh/config reaches the jump connection: the stanza's
        # User/Port/HostName used to be ignored (bare label, port 22)
        assert all(isinstance(sshconfig, dict) for _auth, sshconfig in attempts)
        assert all(a.default_user == "jane" for a, _ in attempts[1:])
        # default_password lands in default_passwords (add_password without
        # a filter keeps at most one default)
        assert all(str(a.default_passwords[None]) == "typed-pw" for a, _ in attempts[1:])
        # the three replaced attempts were closed, not leaked
        assert closed == ["hop1"] * 3
    finally:
        jumpbox.jb.cluster.close_connections()


def test_err_with_a_non_numeric_argument_prints_usage(capsys):
    # R22: int() blew up before the guarded loop and surfaced as
    # "Invoking *command failed: ValueError" with no usage hint
    from radssh.plugins.grep import star_error

    star_error(_FakeCluster(), None, "*err", "abc")
    assert "Usage: *err" in capsys.readouterr().out


def test_pattern_comes_from_the_typed_name_not_a_fixed_offset():
    # R22: cmdline[6:]/[7:]/[9:] encoded each command's name length - a
    # renamed or aliased handler would silently shift the pattern
    from radssh.plugins.grep import _pattern_from

    assert _pattern_from("*grep foo  bar") == ("*grep", "foo  bar")
    assert _pattern_from("*nomatch x y") == ("*nomatch", "x y")
    assert _pattern_from("*match") == ("*match", "")


def test_add_jumpbox_redials_a_dropped_jumpbox(monkeypatch, capsys):
    # locate() truthiness returned early forever: a dropped/dead jumpbox
    # entry could never be redialed (round-2 review M11)
    jumpbox.init(defaults={"ssh_config": ""}, auth=AuthManager(auth_file=None, try_auth_none=False))
    dialed = []

    def worker(host, conn, auth, sshconfig=None):
        dialed.append(host)
        return SimpleNamespace(is_authenticated=lambda: True, is_active=lambda: True)

    monkeypatch.setattr(jumpbox.ssh, "connection_worker", worker)
    try:
        jumpbox.jb.cluster.connections["bastion"] = OSError("dropped")  # not a live transport
        jumpbox.add_jumpbox("bastion")
        assert dialed == ["bastion"]
        capsys.readouterr()
    finally:
        jumpbox.jb.cluster.close_connections()
