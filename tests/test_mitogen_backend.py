"""The optional Mitogen back end.

Paramiko stays the default and the floor; these tests pin the pieces that
make the opt-in safe to offer: the ssh_config mapping (host-key modes,
caller ssh_args, identity files), Mitogen's errors coming back as RadSSH's
classifications, and the exec contract (streaming, quotas, abort, statuses)
against recorded Mitogen traffic rather than a live fleet. Live delivery
belongs to the real-SSH sweep, not here.

Timing lives in benchmarks/, never here: the quota clocks below are driven
by a recorded receiver that raises on demand, so no test waits on wall time.
"""

import logging
import queue
import select
import signal
import subprocess
import threading

import mitogen.core
import mitogen.ssh
import paramiko
import pytest

import radssh.mitogen_backend as mb
import radssh.ssh as ssh
from radssh.authmgr import AuthManager
from radssh.known_hosts import HostKeyError
from radssh.mitogen_target import start_command as target_start_command
from radssh.mitogen_target import terminate_group

# ---------------------------------------------------------------- ssh_config


def test_host_key_mode_maps_strict_host_key_checking_onto_sshs_three_modes():
    # Purpose: RadSSH's posture carries over to the only modes ssh has.
    # History: yes/ask refuse a missing entry without a terminal (ask is the
    # default and this back end has no terminal to prompt on); accept-new,
    # no and off accept a new key but still refuse a changed one, which is
    # ssh's accept. "ignore" is never reachable: it would accept a changed
    # key, which no RadSSH mode does.
    assert mb.host_key_mode({}) == "enforce"
    assert mb.host_key_mode({"stricthostkeychecking": "ask"}) == "enforce"
    assert mb.host_key_mode({"stricthostkeychecking": "yes"}) == "enforce"
    assert mb.host_key_mode({"stricthostkeychecking": "ASK"}) == "enforce"
    assert mb.host_key_mode({"stricthostkeychecking": "nonsense"}) == "enforce"
    assert mb.host_key_mode({"stricthostkeychecking": "accept-new"}) == "accept"
    assert mb.host_key_mode({"stricthostkeychecking": "no"}) == "accept"
    assert mb.host_key_mode({"stricthostkeychecking": "off"}) == "accept"
    assert "ignore" not in {mb.host_key_mode({"stricthostkeychecking": v}) for v in ("yes", "no")}


def test_harden_ssh_args_drops_every_option_that_would_rewrite_host_key_mode(caplog):
    # Purpose: docs/TODO.md's criterion - caller ssh_args cannot weaken a
    # host-key mode. Mitogen opens a pty for acceptance and omits BatchMode
    # there, so a caller's BatchMode=yes is the only one on the command
    # line: it killed the acceptance prompt, and accept refused twice on
    # the spike. History: harden_ssh_args() drops exactly these names, both
    # spellings.
    with caplog.at_level(logging.WARNING, logger="radssh.mitogen"):
        kept = mb.harden_ssh_args(
            [
                "-i",
                "/key",
                "-o",
                "BatchMode=yes",
                "-oStrictHostKeyChecking=no",
                "-o",
                "UserKnownHostsFile=/dev/null",
                "-o",
                "GlobalKnownHostsFile=/dev/null",
                "-o",
                "CheckHostIP=no",
                "-o",
                "HostKeyAlias=other.test",
                "-o",
                "Compression=no",
            ]
        )
    assert kept == ("-i", "/key", "-o", "Compression=no")
    warning = " ".join(record.message for record in caplog.records)
    assert "batchmode" in warning and "stricthostkeychecking" in warning
    assert "Compression=no" not in warning


def test_harden_ssh_args_keeps_a_dangling_dash_o_and_other_flags():
    # History: an -o with nothing after it is the caller's, not a mode to
    # strip; dropping it would silently discard an unrelated trailing token.
    assert mb.harden_ssh_args(["-o"]) == ("-o",)
    assert mb.harden_ssh_args([]) == ()
    assert mb.harden_ssh_args(["-vv", "-o", "Foo=bar"]) == ("-vv", "-o", "Foo=bar")


def test_ssh_options_carries_the_connection_settings_paramiko_resolves():
    # Purpose: the knobs connection_worker and auth.authenticate honor on
    # the paramiko path reach ssh here, in an order where ours win.
    sshconfig = {
        "stricthostkeychecking": "accept-new",
        "userknownhostsfile": "/tmp/user_hosts",
        "globalknownhostsfile": "/tmp/global_hosts",
        "identityfile": ["/tmp/first_key", "/tmp/second_key"],
        "identitiesonly": "yes",
        "proxycommand": "ssh -W %h:%p bastion.test",
        "connecttimeout": "7",
        "ciphers": "aes256-gcm@openssh.com",
        "kexalgorithms": "curve25519-sha256",
        "macs": "hmac-sha2-256",
    }
    options = mb.ssh_options(
        "web1.example.org",
        2222,
        "deploy",
        sshconfig,
        ["/tmp/first_key", "/tmp/second_key"],
        ["-o", "Caller=1"],
        "python3",
        180,
        ssh_config="/tmp/radssh_ssh_config",
    )
    assert options["hostname"] == "web1.example.org"
    assert options["port"] == 2222
    assert options["username"] == "deploy"
    assert options["check_host_keys"] == "accept"
    assert options["identity_file"] == "/tmp/first_key"
    # IdentitiesOnly=yes reaches ssh as mitogen's own flag
    assert options["identities_only"] is True
    assert options["python_path"] == "python3"
    assert options["keepalive_interval"] == 180
    args = list(options["ssh_args"])
    # ssh reads the file RadSSH resolved itself, never ~/.ssh/config on the
    # side - then RadSSH's known_hosts files, the BatchMode off for accept
    # mode, every remaining identity, the connection knobs, then caller
    # args last
    assert args[:2] == ["-F", "/tmp/radssh_ssh_config"]
    assert args[2:10] == [
        "-o",
        "UserKnownHostsFile=/tmp/user_hosts",
        "-o",
        "GlobalKnownHostsFile=/tmp/global_hosts",
        "-o",
        "BatchMode=no",
        "-i",
        "/tmp/first_key",
    ]
    assert args[10:12] == ["-i", "/tmp/second_key"]
    assert "-o" in args and "ProxyCommand=ssh -W %h:%p bastion.test" in args
    assert "ConnectTimeout=7" in args
    assert "Ciphers=aes256-gcm@openssh.com" in args
    assert "KexAlgorithms=curve25519-sha256" in args
    assert "MACs=hmac-sha2-256" in args
    assert args[-2:] == ["-o", "Caller=1"]


def test_ssh_options_omits_absent_and_invalid_connection_settings():
    # History: connection_worker ignores a bad ConnectTimeout with a logged
    # error instead of failing the connect, and 0 means "no timeout".
    options = mb.ssh_options(
        "web1.example.org", 22, "root", {"connecttimeout": "soon"}, [], [], "python3", 0
    )
    assert not [a for a in options["ssh_args"] if "ConnectTimeout" in a]
    # keepalive=0 keeps Mitogen's own ServerAliveInterval default
    assert options["keepalive_interval"] == 15
    assert options["identity_file"] is None
    # No ssh_config setting means no config file at all: -F /dev/null keeps
    # ssh from reading ~/.ssh/config behind RadSSH's back
    assert options["ssh_args"] == ("-F", "/dev/null")


def test_ssh_options_clears_batchmode_for_accept_so_a_filed_yes_cannot_refuse_it():
    # Purpose: criterion 4's other arrival path. The -F file is RadSSH's own
    # resolved ssh_config, and its BatchMode yes - the scripted pairing with
    # StrictHostKeyChecking no - killed mitogen's acceptance prompt before it
    # was asked: every accept-mode host refused with "Host key verification
    # failed" (seen on the lifetime spike run against a live fleet).
    # Command line beats the file; mitogen answers the prompt itself.
    accept = mb.ssh_options(
        "web1.example.org", 22, "root", {"stricthostkeychecking": "no"}, [], [], "python3", 180
    )
    assert "BatchMode=no" in accept["ssh_args"]
    assert accept["check_host_keys"] == "accept"

    enforce = mb.ssh_options(
        "web1.example.org", 22, "root", {"stricthostkeychecking": "yes"}, [], [], "python3", 180
    )
    # Enforce never prompts, so the file's BatchMode stays as it was and
    # mitogen's own StrictHostKeyChecking yes is untouched
    assert "BatchMode=no" not in enforce["ssh_args"]
    assert enforce["check_host_keys"] == "enforce"


def test_proxyjump_refuses_the_same_way_the_paramiko_path_does():
    # Purpose: a ProxyJump stanza must not silently become a direct
    # connection on either back end - same refusal, same translation hint.
    sshconfig = {"proxyjump": "bastion.test"}
    with pytest.raises(ValueError) as mitogen_error:
        mb.ssh_options("web1.example.org", 22, "root", sshconfig, [], [], "python3", 0)
    with pytest.raises(ValueError) as paramiko_error:
        ssh.connection_worker("web1", "web1.example.org", AuthManager("root", None), sshconfig)
    assert str(mitogen_error.value) == str(paramiko_error.value)
    assert "ProxyCommand ssh -W %h:%p bastion.test" in str(mitogen_error.value)


def test_identity_files_prefer_ssh_config_then_authfile_and_skip_missing(tmp_path):
    # History: paramiko's authenticate() tries ssh_config IdentityFile paths
    # first, then loaded authfile keys only when IdentitiesOnly is off, and
    # skips paths that do not exist.
    key_a = tmp_path / "id_a"
    key_a.write_text("placeholder")
    key_b = tmp_path / "id_b"
    key_b.write_text("placeholder")
    authfile = tmp_path / "authfile"
    authfile.write_text(f"keyfile|{key_a}\nkeyfile|{tmp_path / 'absent'}\n")
    authfile.chmod(0o600)
    auth = AuthManager("root", auth_file=str(authfile))

    sshconfig = {"identityfile": [str(key_b)]}
    assert mb.identity_files(sshconfig, auth) == [str(key_b), str(key_a)]
    # IdentitiesOnly gates the authfile keys exactly as it gates them for
    # paramiko: ssh is told to use only the configured files
    assert mb.identity_files({**sshconfig, "identitiesonly": "yes"}, auth) == [str(key_b)]
    # A listed file that does not exist is skipped, never offered to ssh
    plain = AuthManager("root", auth_file=None)
    assert mb.identity_files({"identityfile": [str(tmp_path / "absent")]}, plain) == []


# ---------------------------------------------------------- error mapping


def _sshconfig(strict="ask"):
    return {"stricthostkeychecking": strict}


def test_host_key_failure_becomes_radshs_own_refusal_and_is_never_retried():
    # Purpose: docs/TODO.md's criterion - Mitogen's one generic sentence for
    # a changed and an unknown key surfaces as RadSSH's message, on the
    # exception class the retry logic already treats as a security decision.
    mapped = mb.translate_connect_error(
        mitogen.ssh.HostKeyError(
            "Host key checking is enabled, and SSH reported "
            "an unrecognized or mismatching host key."
        ),
        "web1.example.org",
        _sshconfig("ask"),
    )
    assert isinstance(mapped, HostKeyError)
    assert "Host key verification failed for web1.example.org" in str(mapped)
    # The ask-mode refusal says what to do about it, since this back end
    # cannot prompt
    assert "StrictHostKeyChecking=accept-new" in str(mapped)
    assert not ssh.is_retryable(mapped)


def test_host_key_failure_under_yes_names_the_strict_mode_it_failed_under():
    mapped = mb.translate_connect_error(
        mitogen.ssh.HostKeyError("generic sentence"), "web1.example.org", _sshconfig("yes")
    )
    assert isinstance(mapped, HostKeyError)
    assert "StrictHostKeyChecking=yes" in str(mapped)
    assert "web1.example.org" in str(mapped)


def test_auth_failure_becomes_an_authentication_exception_that_is_not_retried():
    # History: Mitogen reports PasswordError for every auth failure, so the
    # class carries RadSSH's "credentials, do not retry" classification and
    # the message carries the host.
    mapped = mb.translate_connect_error(
        mitogen.ssh.PasswordError("SSH authentication is incorrect"), "web1.example.org", {}
    )
    assert isinstance(mapped, paramiko.AuthenticationException)
    assert "web1.example.org" in str(mapped)
    assert not ssh.is_retryable(mapped)


def test_a_requested_password_says_the_back_end_cannot_offer_one():
    # Purpose: an actionable message instead of an opaque auth failure -
    # the fleet is key-authenticated or it is not coming up at all.
    mapped = mb.translate_connect_error(
        mitogen.ssh.PasswordError("SSH password was requested, but none specified"),
        "web1.example.org",
        {},
    )
    assert isinstance(mapped, paramiko.AuthenticationException)
    assert "no password authentication" in str(mapped)
    assert "paramiko back end" in str(mapped)


def test_connection_level_failures_stay_retryable():
    # History: is_retryable() retries end-of-file, reset, refused and
    # timeouts. Mitogen's TimeoutError is not the builtin, so an unmapped
    # one would have been filed as a permanent failure.
    eof = mb.translate_connect_error(
        mitogen.core.StreamError("Connection closed by remote host"), "web1.example.org", {}
    )
    assert isinstance(eof, paramiko.SSHException)
    assert "web1.example.org" in str(eof)
    assert ssh.is_retryable(eof)

    timed_out = mb.translate_connect_error(
        mitogen.core.TimeoutError("connect timed out"), "web1.example.org", {}
    )
    assert isinstance(timed_out, TimeoutError)
    assert ssh.is_retryable(timed_out)


def test_an_unrecognized_failure_passes_through_unchanged():
    # Purpose: mapping must not swallow a class RadSSH classifies elsewhere.
    original = OSError("no route to host")
    assert mb.translate_connect_error(original, "web1.example.org", {}) is original


# ------------------------------------------------------------------- exec


class _Message:
    def __init__(self, payload):
        self.payload = payload

    def unpickle(self):
        return self.payload


class _Receiver:
    """A recorded streaming channel: events become get() outcomes.

    "closed" is the target closing its sender; "idle" is a quiet interval.
    """

    def __init__(self, events):
        self.events = list(events)
        self.closed = False

    def get(self, timeout=None):
        if not self.events:
            raise mitogen.core.ChannelError("stream closed")
        event = self.events.pop(0)
        if event == "idle":
            raise mitogen.core.TimeoutError("idle")
        if isinstance(event, BaseException):
            raise event
        return _Message(event)

    def close(self):
        self.closed = True


class _Reply:
    def __init__(self, result=4242, error=None):
        self.result = result
        self.error = error

    def get(self, timeout=None):
        if self.error is not None:
            raise self.error
        return _Message(self.result)


@pytest.fixture
def call(monkeypatch):
    """Record start/terminate for one run and hand back what they saw."""
    state = {"events": [], "reply": _Reply(), "starts": [], "killed": []}

    def start(session, cmd, stdin):
        state["starts"].append((cmd, stdin))
        return _Receiver(state["events"]), state["reply"]

    monkeypatch.setattr(mb, "start_call", start)
    monkeypatch.setattr(mb, "terminate", lambda session, pid: state["killed"].append(pid))
    return state


def _exec(session, quota=None, streamQ=None, initial_input=None, abort=None):
    return mb.run_command(
        session,
        "huey.test",
        "uname -a",
        quota or ssh.Quota(),
        streamQ,
        "UTF-8",
        initial_input,
        abort or threading.Event(),
    )


def test_exec_streams_both_streams_and_reports_the_return_code(call):
    # Purpose: output arrives on the console queue while the command runs,
    # stdout and stderr stay separated, and the result carries both plus rc.
    # History: the drain loop pushes each chunk as it arrives; an idle
    # interval flushes what is queued, exactly as the paramiko path does.
    streamq = queue.Queue()
    call["events"] = [
        (b"stdout", b"first line\n"),
        (b"stderr", b"a warning\n"),
        "idle",
        (b"stdout", b"second line\n"),
        (b"rc", b"0"),
    ]
    call["reply"] = _Reply(result=4242)

    result = _exec(_mitogen_session(), streamQ=streamq)

    assert result.status == "*** Complete ***"
    assert result.return_code == 0
    assert result.stdout == b"first line\nsecond line\n"
    assert result.stderr == b"a warning\n"
    presented = [text for _tag, text in streamq.queue]
    assert "first line" in presented and "a warning" in presented
    assert call["killed"] == []  # a clean finish leaves the command alone
    assert call["starts"][0][0] == "uname -a"


def test_exec_writes_initial_input_to_stdin(call):
    # History: initial_input reaches the target as bytes in the session's
    # encoding, and there is no persistent session to withhold it from.
    call["events"] = [(b"stdout", b"hunter2\n"), (b"rc", b"0")]
    _exec(_mitogen_session(), initial_input="hunter2\n")
    assert call["starts"][0][1] == b"hunter2\n"


def test_byte_limit_cuts_the_command_and_reports_the_paramiko_status(call):
    # History: quota.bytes bounds stdout and stderr together, and a cut
    # reports the paramiko path's own status string with no return code.
    call["events"] = [(b"stdout", b"0123456789012345678901234567890\n")]
    call["reply"] = _Reply(result=99)
    result = _exec(_mitogen_session(), quota=ssh.Quota({"quota.bytes": 8}))
    assert result.status == "*** Byte Limit (8) Reached ***"
    assert result.return_code is None
    # The cut is a real cut: the remote process group is signalled
    assert call["killed"] == [99]


def test_line_limit_cuts_the_command(call):
    call["events"] = [(b"stdout", b"one\ntwo\nthree\n")]
    call["reply"] = _Reply(result=11)
    result = _exec(_mitogen_session(), quota=ssh.Quota({"quota.lines": 2}))
    assert result.status == "*** Line Limit (2) Reached ***"
    assert result.return_code is None
    assert call["killed"] == [11]


def test_time_limit_bounds_silence_not_runtime(call):
    # Purpose: quota.time bounds quiet time, so one recorded idle interval
    # over the limit cuts the command - no wall clock is involved here.
    call["events"] = ["idle", "idle"]
    call["reply"] = _Reply(result=12)
    result = _exec(_mitogen_session(), quota=ssh.Quota({"quota.time": 0.1}))
    assert result.status == "*** Time Limit (0.1) Reached ***"
    assert result.return_code is None
    assert call["killed"] == [12]


def test_abort_stops_the_command_and_keeps_its_output(call):
    # History: run_command passes the cluster's abort event, and an aborted
    # run never reports a return code (consumers that trust rc alone must
    # not read it as success).
    abort = threading.Event()
    abort.set()
    call["events"] = [(b"stdout", b"partial\n")]
    call["reply"] = _Reply(result=13)
    result = _exec(_mitogen_session(), abort=abort)
    assert result.status == "*** <Ctrl-C> Abort ***"
    assert result.return_code is None
    assert result.stdout == b"partial\n"
    assert call["killed"] == [13]


def test_a_start_failure_is_the_commands_failure(call):
    # Purpose: a target-side failure (a shell that will not start, a dead
    # interpreter) is the command's failure, not a hang or a silent success.
    # History: the call's reply is the pid, so a start that raised is known
    # before any output could arrive, and there is no pid to signal.
    call["events"] = []
    call["reply"] = _Reply(error=mitogen.core.CallError("boom"))
    result = _exec(_mitogen_session())
    assert result.status.startswith("*** Failed: ")
    assert "boom" in result.status
    assert result.return_code is None
    assert call["killed"] == []


def test_a_context_that_dies_mid_command_fails_the_command(call):
    # History: a receive error (the target went away) keeps the captured
    # output under a status that names what died, and still tries to stop
    # the command rather than assuming it is gone.
    call["events"] = [(b"stdout", b"before the drop\n"), OSError("broken pipe")]
    call["reply"] = _Reply(result=15)
    result = _exec(_mitogen_session())
    assert result.status.startswith("*** Failed: OSError: broken pipe")
    assert result.return_code is None
    assert result.stdout == b"before the drop\n"
    assert call["killed"] == [15]


def test_an_unauthenticated_session_is_skipped_not_executed(call):
    session = _mitogen_session()
    session.close()
    result = _exec(session)
    assert result.status == "*** Skipped ***"
    assert result.return_code is None
    assert call["starts"] == []


def test_discarded_console_lines_are_reported_on_the_mitogen_path(call):
    # History: report_discards() is shared with the paramiko path - the
    # inline status suffix and the blocking console notice both land.
    class _Saturated:
        def __init__(self):
            self.blocking = []

        def put_nowait(self, item):
            raise queue.Full

        def put(self, item):
            self.blocking.append(item)

    payload = b"".join(b"line-%d\n" % i for i in range(400))
    call["events"] = [(b"stdout", payload)]
    saturated = _Saturated()

    result = _exec(_mitogen_session(), streamQ=saturated)

    assert "discards" in result.status, result.status
    notices = [text for _tag, text in saturated.blocking if "console queue full" in text]
    assert notices and "lines of output dropped" in notices[0]


# --------------------------------------------------- dispatch and lifecycle


def test_a_paramiko_session_on_this_back_end_takes_the_paramiko_path(monkeypatch):
    # Purpose: hosts that fall back (a tunneled socket, a target without
    # python3) stay first-class: exec, persistent-session query and close
    # route to the paramiko functions for anything that is not a
    # MitogenSession.
    seen = []

    monkeypatch.setattr(ssh, "exec_command", lambda *args: seen.append(("exec", args[1])))
    monkeypatch.setattr(ssh, "_uses_persistent_session", lambda t: seen.append(("tty", t)) or True)
    monkeypatch.setattr(ssh, "close_connection", lambda t, signoff="": seen.append(("close", t)))

    backend = mb.MitogenBackend()
    transport = object()
    assert backend.exec_command("h", transport, "true", ssh.Quota(), None) is None
    assert backend.uses_persistent_session(transport) is True
    backend.close(transport, "exit")
    assert seen == [("exec", transport), ("tty", transport), ("close", transport)]


def test_connect_adopts_a_session_lent_in_from_another_cluster():
    lent = _mitogen_session()
    backend = mb.MitogenBackend()
    assert backend.connect("huey.test", lent, AuthManager("root", None), {}) is lent


def test_connect_falls_back_to_paramiko_for_a_socket(monkeypatch):
    # Purpose: tunnel_connections hands Cluster a raw socket, which Mitogen
    # cannot dial - that host stays on paramiko, and exec dispatches on the
    # session it gets back.
    calls = []
    sentinel = object()
    monkeypatch.setattr(ssh, "connection_worker", lambda *args: calls.append(args) or sentinel)
    backend = mb.MitogenBackend()
    sock = object()  # sock-like, not a session and not a string
    auth = AuthManager("root", None)
    assert backend.connect("huey.test", sock, auth, {}) is sentinel
    assert calls and calls[0][1] is sock


def test_connect_builds_options_and_translates_a_failure(monkeypatch):
    class _Router:
        def __init__(self, error=None):
            self.error = error
            self.options = None

        def ssh(self, **options):
            self.options = options
            if self.error is not None:
                raise self.error
            return _Context()

    class _Context:
        def shutdown(self):
            pass

    router = _Router(error=mitogen.ssh.PasswordError("SSH authentication is incorrect"))

    class _Broker:
        # shutdown/join exist so the interpreter-exit hook this back end
        # registers finds a broker it can stop, even at suite teardown
        def shutdown(self):
            pass

        def join(self):
            pass

    monkeypatch.setattr(mb.mitogen.master, "Broker", _Broker)
    monkeypatch.setattr(mb.mitogen.master, "Router", lambda broker: router)

    backend = mb.MitogenBackend(python_path="python3", ssh_args=("-o", "BatchMode=yes"))
    auth = AuthManager("root", None)
    with pytest.raises(paramiko.AuthenticationException):
        backend.connect("huey.test", "192.0.2.10", auth, {"stricthostkeychecking": "accept-new"})
    # The options the failed attempt was built from were hardened and mapped
    assert router.options["check_host_keys"] == "accept"
    assert router.options["python_path"] == "python3"
    assert "BatchMode=yes" not in router.options["ssh_args"]


def test_connect_returns_a_session_on_the_session_surface(monkeypatch):
    class _Context:
        def __init__(self):
            self.shutdowns = 0

        def shutdown(self):
            self.shutdowns += 1

    context = _Context()

    class _Broker:
        def shutdown(self):
            pass

        def join(self):
            pass

    class _Router:
        def ssh(self, **options):
            return context

    monkeypatch.setattr(mb.mitogen.master, "Broker", _Broker)
    monkeypatch.setattr(mb.mitogen.master, "Router", lambda broker: _Router())

    backend = mb.MitogenBackend()
    session = backend.connect("huey.test", "192.0.2.10", AuthManager("root", None), {})
    # The surface is_session() and Cluster's introspection read
    assert session.is_authenticated() and session.is_active()
    assert session.get_username() == "root"
    assert session.radssh_peer == ("192.0.2.10", 22)
    assert session.remote_version == "Mitogen"  # never matches a force_tty id
    session.set_keepalive(180)
    assert session.keepalive == 180

    backend.close(session)
    assert not session.is_authenticated() and not session.is_active()
    assert context.shutdowns == 1
    session.close()  # idempotent
    assert context.shutdowns == 1


def test_the_broker_starts_lazily_and_ends_once_every_session_is_closed(monkeypatch):
    made = []

    class _Broker:
        def __init__(self):
            self.shutdowns = 0
            made.append(self)

        def shutdown(self):
            self.shutdowns += 1

        def join(self):
            pass

    class _Context:
        def shutdown(self):
            pass

    class _Router:
        def __init__(self, broker):
            self.broker = broker

        def ssh(self, **options):
            return _Context()

    monkeypatch.setattr(mb.mitogen.master, "Broker", _Broker)
    monkeypatch.setattr(mb.mitogen.master, "Router", _Router)

    backend = mb.MitogenBackend()
    assert made == []  # no broker until a connect needs one
    auth = AuthManager("root", None)
    first = backend.connect("huey.test", "192.0.2.10", auth, {})
    second = backend.connect("dewey.test", "192.0.2.11", auth, {})
    assert len(made) == 1  # sessions share one broker

    # A derived cluster closing one of two shared sessions must not end the
    # broker the other session still runs on
    backend.close(first)
    assert made[0].shutdowns == 0
    backend.close(second)
    assert made[0].shutdowns == 1

    backend.shutdown()  # idempotent: nothing left to end
    assert made[0].shutdowns == 1
    backend.connect("huey.test", "192.0.2.10", auth, {})  # a fresh session
    assert len(made) == 2


def test_shutdown_keeps_a_broker_that_still_has_live_sessions(monkeypatch):
    class _Broker:
        def __init__(self):
            self.shutdowns = 0

        def shutdown(self):
            self.shutdowns += 1

        def join(self):
            pass

    class _Context:
        def shutdown(self):
            pass

    class _Router:
        def __init__(self, broker):
            self.broker = broker

        def ssh(self, **options):
            return _Context()

    broker = _Broker()
    monkeypatch.setattr(mb.mitogen.master, "Broker", lambda: broker)
    monkeypatch.setattr(mb.mitogen.master, "Router", _Router)

    backend = mb.MitogenBackend()
    backend.connect("huey.test", "192.0.2.10", AuthManager("root", None), {})
    backend.shutdown()
    assert broker.shutdowns == 0  # the live session still owns it


# ------------------------------------------------------------- target side


class _TargetSender:
    """Records the target's chunks and signals when the stream closes."""

    def __init__(self):
        self.chunks = []
        self.closed = threading.Event()

    def send(self, chunk):
        self.chunks.append(chunk)

    def close(self):
        self.closed.set()

    def wait(self, timeout=10):
        # Synchronization, not a timing claim: bounded so a target that
        # never finishes fails the test instead of hanging it
        return self.closed.wait(timeout)

    def payloads(self):
        return dict(self.chunks)


def test_target_start_command_returns_the_pid_and_streams_both_streams():
    # Purpose: the target half's contract - the call answers with the pid as
    # soon as the process exists (a context runs one call at a time), then a
    # worker streams both tagged streams and reports the shell's status.
    sender = _TargetSender()

    pid = target_start_command("echo to-stdout; echo to-stderr >&2; exit 3", sender)

    assert pid > 0
    assert sender.wait(), "the target never closed the stream"
    payloads = sender.payloads()
    assert payloads[b"rc"] == b"3"
    assert payloads[b"stdout"] == b"to-stdout\n"
    assert payloads[b"stderr"] == b"to-stderr\n"
    assert not any(stream == b"error" for stream, _ in sender.chunks)


def test_target_start_command_writes_stdin_then_closes_it():
    # History: initial_input is written, then stdin closes, so a command
    # that reads stdin gets the input and then EOF instead of a hang - a
    # cat that never saw EOF would leave this test's wait() timing out.
    sender = _TargetSender()

    pid = target_start_command("cat", sender, stdin=b"ping\n")

    assert pid > 0
    assert sender.wait(), "stdin never closed: the command is still reading"
    payloads = sender.payloads()
    assert payloads[b"stdout"] == b"ping\n"
    assert payloads[b"rc"] == b"0"


def test_target_terminate_group_stops_a_running_command():
    # Purpose: a cut command must not keep running on the target - the
    # mechanism every quota and abort cut depends on. It only works because
    # start_command returns before the command does: one call at a time on a
    # context means a start that waited would swallow the terminate.
    sender = _TargetSender()

    pid = target_start_command("sleep 30; echo finished", sender)
    assert pid > 0
    assert terminate_group(pid)
    assert sender.wait(), "the target never closed the stream after the signal"
    payloads = sender.payloads()
    # SIGTERM'd, so the command never reached its echo
    assert payloads[b"rc"] != b"0"
    assert b"finished" not in payloads.get(b"stdout", b"")


def test_a_process_that_cannot_start_ends_the_stream_and_raises(monkeypatch):
    # Purpose: the call is about to fail, so the stream must end with it -
    # the master waits on both, and a channel that never closes reads as a
    # hang instead of a failure.
    def boom(*args, **kwargs):
        raise OSError("cannot run the shell")

    monkeypatch.setattr(subprocess, "Popen", boom)
    sender = _TargetSender()
    with pytest.raises(OSError):
        target_start_command("echo hi", sender)
    assert sender.wait(5), "the stream must close so the master reads the failure"


def test_a_worker_that_dies_reports_it_instead_of_going_silent(monkeypatch):
    # Purpose: a streaming worker that raises must say so on the channel -
    # a silent close would read as a clean finish with no status at all.
    def boom(*args, **kwargs):
        raise OSError("select exploded")

    monkeypatch.setattr(select, "select", boom)
    sender = _TargetSender()
    pid = target_start_command("echo hi", sender)
    assert pid > 0
    assert sender.wait(5), "the worker never closed the stream"
    errors = [data for stream, data in sender.chunks if stream == b"error"]
    assert errors and b"OSError" in errors[0], sender.chunks
    assert not any(stream == b"rc" for stream, _ in sender.chunks)


# ------------------------------------------------- session and call plumbing


class _Context:
    """A context stub: only the calls this back end makes of it."""

    def __init__(self):
        self.shutdowns = 0
        self.calls = []

    def shutdown(self):
        self.shutdowns += 1

    def call_async(self, fn, *args):
        self.calls.append(("async", fn, args))
        return _Reply(result=0)

    def call_no_reply(self, fn, *args):
        self.calls.append(("no_reply", fn, args))


def _mitogen_session(context=None):
    return mb.MitogenSession(
        "huey.test", context or _Context(), object(), "root", ("192.0.2.10", 22)
    )


def test_known_hosts_files_may_be_a_list_of_paths():
    # History: OpenSSH accepts several known_hosts paths, and the resolved
    # value may arrive as a list - which ssh takes space-separated.
    options = mb.ssh_options(
        "web1.example.org", 22, "root", {"userknownhostsfile": ["/a", "/b"]}, [], [], "python3", 0
    )
    assert "UserKnownHostsFile=/a /b" in options["ssh_args"]


def test_a_zero_connect_timeout_is_omitted_not_passed_as_zero():
    # History: OpenSSH reads ConnectTimeout 0 as "no timeout"; a socket
    # timeout of 0 would be non-blocking, so 0 becomes an omitted option.
    options = mb.ssh_options(
        "web1.example.org", 22, "root", {"connecttimeout": "0"}, [], [], "python3", 0
    )
    assert not [arg for arg in options["ssh_args"] if "ConnectTimeout" in arg]


def test_a_duplicate_identity_path_is_offered_to_ssh_once(tmp_path):
    key = tmp_path / "id"
    key.write_text("placeholder")
    plain = AuthManager("root", auth_file=None)
    assert mb.identity_files({"identityfile": [str(key), str(key)]}, plain) == [str(key)]


def test_start_call_registers_the_stream_and_dispatches_the_target_helper(monkeypatch):
    # Purpose: the streaming channel names its respondent (so a target that
    # dies ends the stream instead of going quiet), and the target-side
    # helper is what the call runs.
    opened = {}

    class _Receiver:
        def __init__(self, router, respondent=None):
            opened["router"] = router
            opened["respondent"] = respondent

        def to_sender(self):
            return "the-sender"

    monkeypatch.setattr(mb.mitogen.core, "Receiver", _Receiver)

    session = _mitogen_session()
    receiver, reply = mb.start_call(session, "true", b"input\n")

    assert isinstance(receiver, _Receiver)
    assert opened["respondent"] is session.context
    kind, fn, args = session.context.calls[0]
    assert (kind, fn) == ("async", mb.mitogen_target.start_command)
    assert args == ("true", "the-sender", b"input\n")
    assert reply is not None


def test_terminate_signals_the_process_group_and_swallows_a_dead_target():
    # Purpose: a cut must reach the target, and a target that is already
    # gone must not turn a cut into an error out of exec_command.
    session = _mitogen_session()
    mb.terminate(session, 4242)
    kind, fn, args = session.context.calls[0]
    assert (kind, fn, args) == ("no_reply", mb.mitogen_target.terminate_group, (4242,))

    class _Gone:
        def call_no_reply(self, fn, *args):
            raise RuntimeError("context is dead")

    mb.terminate(_mitogen_session(_Gone()), 4243)  # must not raise


def test_read_start_reads_the_pid_and_names_a_start_that_failed():
    # Purpose: the reply is the pid - the target acknowledges as soon as the
    # process exists - so a start that never answered or raised is named as
    # the command's failure instead of leaving an unknown state behind.
    assert mb.read_start(_Reply(result=7)) == (7, None)

    class _Unanswered:
        def get(self, timeout=None):
            raise mitogen.core.TimeoutError("no answer")

    assert mb.read_start(_Unanswered()) == (
        None,
        "the target did not acknowledge the command",
    )
    failing = _Reply(error=mitogen.core.CallError("no such shell"))
    pid, why = mb.read_start(failing)
    assert pid is None
    assert "CallError" in why


def test_a_target_disconnect_ends_the_session():
    # Purpose: a dead session must read as dropped, never as authenticated.
    # History: the router fires 'disconnect' on the context when the target
    # or the ssh client goes away.
    session = _mitogen_session()
    assert session.is_authenticated() and session.is_active()
    mitogen.core.fire(session.context, "disconnect")
    assert not session.is_active()
    assert not session.is_authenticated()


def test_closing_a_session_that_cannot_be_reached_still_closes():
    # History: close() flips the session's own state first, so an unreachable
    # context cannot leave a session that reports itself alive.
    class _Unreachable:
        def shutdown(self):
            raise RuntimeError("context is dead")

    session = _mitogen_session(_Unreachable())
    session.close()
    assert not session.is_authenticated() and not session.is_active()


def test_connect_without_an_sshconfig_or_a_conn_dials_the_label(monkeypatch):
    # History: connection_worker's rule carried over - an empty spec dials
    # the label, and a caller that passes no ssh_config gets an empty dict
    # rather than a TypeError.
    class _Router:
        def __init__(self, broker):
            self.options = None

        def ssh(self, **options):
            self.options = options
            return _Context()

    router = _Router(object())
    monkeypatch.setattr(mb.mitogen.master, "Broker", object)
    monkeypatch.setattr(mb.mitogen.master, "Router", lambda broker: router)

    backend = mb.MitogenBackend()
    session = backend.connect("huey.test", None, AuthManager("root", None), None)
    assert router.options["hostname"] == "huey.test"
    assert router.options["port"] == 22
    assert session.radssh_peer == ("huey.test", 22)


def test_exec_command_runs_a_mitogen_session_through_this_back_ends_exec(monkeypatch):
    # Purpose: the dispatch direction that matters - a real MitogenSession
    # takes this back end's exec, everything else takes paramiko's.
    seen = []
    monkeypatch.setattr(mb, "run_command", lambda *args: seen.append(args) or "the-result")
    backend = mb.MitogenBackend()
    session = _mitogen_session()
    result = backend.exec_command("huey.test", session, "true", ssh.Quota(), None)
    assert result == "the-result"
    assert seen and seen[0][0] is session


def test_a_real_mitogen_session_never_reports_a_persistent_tty_session():
    # History: force_tty shells are paramiko's; withholding initial_input
    # only matters for a session that has one.
    assert mb.MitogenBackend().uses_persistent_session(_mitogen_session()) is False


def test_force_tty_is_a_no_op_so_no_sentinel_has_to_dodge_a_match():
    # Purpose: the match lives behind the seam now. History: the force_tty
    # arm ran inline in update_connections against every authenticated
    # session - an id matching this session's remote_version would have
    # called paramiko's channel API on a session that has none, and the
    # AttributeError filed a live host as a failed connect. The id below is
    # the one that matched the "Mitogen" sentinel under the old inline arm.
    messages = []

    class _Console:
        def message(self, *args):
            messages.append(args)

    mb.MitogenBackend().apply_force_tty(
        "huey.test", _mitogen_session(), {"force_tty": "Mitogen"}, _Console()
    )

    # No FORCE TTY message, and no open_session call on a session that has
    # none (that would raise out of here, not pass silently)
    assert messages == []


def test_an_error_chunk_fails_the_command_and_still_signals_the_pid(call):
    # Purpose: a worker that dies after the command started reports itself
    # on the channel - the caller sees that failure instead of a silent
    # finish, and the process it left behind is signalled.
    call["events"] = [(b"stdout", b"partial\n"), (b"error", b"OSError: select exploded")]
    call["reply"] = _Reply(result=77)

    result = _exec(_mitogen_session())

    assert result.status == "*** Failed: OSError: select exploded ***"
    assert result.return_code is None
    assert result.stdout == b"partial\n"
    assert call["killed"] == [77]


# ------------------------------------------------------------ exit paths


def test_an_interpreter_exit_stops_a_broker_whose_sessions_are_live(
    monkeypatch, record_mitogen_exit_hooks
):
    # Purpose: docs/TODO.md's abrupt-exit criterion. The measured leak:
    # SIGTERM to the master with contexts open left 79 python3 processes on
    # the targets, because nothing ran the broker's teardown - and the
    # ordinary shutdown() rightly refuses to stop a broker that still has
    # live sessions. The exit path must not inherit that refusal.
    # History: the recorded atexit callbacks, invoked as interpreter
    # shutdown would invoke them.
    made = []

    class _Broker:
        def __init__(self):
            self.stopped = False
            made.append(self)

        def shutdown(self):
            self.stopped = True

        def join(self):
            pass

    class _Context:
        def shutdown(self):
            pass

    class _Router:
        def ssh(self, **options):
            return _Context()

    monkeypatch.setattr(mb.mitogen.master, "Broker", _Broker)
    monkeypatch.setattr(mb.mitogen.master, "Router", lambda broker: _Router())

    backend = mb.MitogenBackend()
    session = backend.connect("huey.test", "192.0.2.10", AuthManager("root", None), {})
    assert session.is_authenticated()  # still live when the exit runs

    callbacks = record_mitogen_exit_hooks.atexit.callbacks
    assert callbacks
    for callback in callbacks:
        callback()

    assert made and made[0].stopped


def test_sigterm_and_sighup_become_exits_that_run_the_hooks(record_mitogen_exit_hooks):
    # Purpose: the default action for either signal ends the process without
    # atexit - how the spike's 79 interpreters were orphaned. The installed
    # handlers turn both signals into exits that reach the hooks; 128+N is
    # the shell's death-by-signal convention.
    # Query: the handlers the construction actually installed.
    mb.MitogenBackend()
    installed = record_mitogen_exit_hooks.signal.installed
    assert set(installed) == {signal.SIGTERM, signal.SIGHUP}
    for event, expected in ((signal.SIGTERM, 143), (signal.SIGHUP, 129)):
        with pytest.raises(SystemExit) as raised:
            installed[event](event, None)
        assert raised.value.code == expected


def test_a_signal_handler_the_caller_installed_keeps_that_signal(record_mitogen_exit_hooks):
    # Purpose: a host process with its own SIGTERM policy keeps it - the
    # back end arms only signals still at their default.
    theirs = object()
    record_mitogen_exit_hooks.signal.installed[signal.SIGTERM] = theirs

    mb.MitogenBackend()

    assert record_mitogen_exit_hooks.signal.installed[signal.SIGTERM] is theirs
    assert signal.SIGHUP in record_mitogen_exit_hooks.signal.installed


def test_a_backend_built_in_a_worker_thread_keeps_the_atexit_cover(record_mitogen_exit_hooks):
    # Purpose: connects run on worker threads, so a construction can happen
    # off the main thread, where the real signal module raises ValueError.
    # The atexit cover still arms; installing skips.
    built = []
    thread = threading.Thread(target=lambda: built.append(mb.MitogenBackend()))
    thread.start()
    thread.join()

    assert built
    assert record_mitogen_exit_hooks.atexit.callbacks
    assert not record_mitogen_exit_hooks.signal.installed
