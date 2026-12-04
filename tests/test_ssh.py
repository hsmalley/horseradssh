"""Regression tests for radssh.ssh: prompt read and Cluster construction.

The defects these cover only surfaced on a slow host (prompt-read timeout),
an interrupt during connection setup, or an API caller supplying partial or
no settings — paths the interactive shell never takes.
"""

import logging
import socket
import threading
from types import SimpleNamespace

import paramiko
import pytest

import radssh.ssh as ssh
from radssh.plugins.grep import star_grep
from radssh.ssh import prime_persistent_session


class _StubChannel:
    """recv() drains a scripted list; an empty list means a read timeout."""

    def __init__(self, recv_results=(), ready=False):
        self.recv_results = list(recv_results)
        self.ready = ready
        self.sent = []
        self.timeout = None

    def recv_ready(self):
        return self.ready

    def recv(self, size):
        if not self.recv_results:
            raise TimeoutError("stub timeout")
        result = self.recv_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def sendall(self, data):
        self.sent.append(data)

    def settimeout(self, timeout):
        self.timeout = timeout


class _StubStdout:
    def __init__(self):
        self.pushed = []

    def push(self, text):
        self.pushed.append(text)


@pytest.fixture(autouse=True)
def _no_prompt_delay(monkeypatch):
    monkeypatch.setattr(ssh.time, "sleep", lambda seconds: None)


def test_prompt_read_timeout_reports_failure_instead_of_nameerror():
    # Pre-fix: a recv() timeout left `data` unbound and the except block
    # raised NameError, failing the whole command instead of degrading
    channel = _StubChannel()
    out = _StubStdout()
    assert prime_persistent_session(channel, out) is None
    assert "Failed to read prompt [b'']" in out.pushed[0]
    assert channel.sent == ["\n\n\n\n\n"]


def test_prompt_read_blank_response_returns_none():
    # recv() yielding only blank lines means no prompt: split on the
    # bytes delimiter and return None instead of raising
    channel = _StubChannel(recv_results=[b"\r\n\r\n"])
    out = _StubStdout()
    assert prime_persistent_session(channel, out) is None
    assert "Failed to read prompt" in out.pushed[0]


def test_prompt_read_returns_last_nonblank_line():
    channel = _StubChannel(recv_results=[b"old output\r\nrouter1# \r\n"])
    out = _StubStdout()
    assert prime_persistent_session(channel, out) == b"router1#"
    assert "Prompt is [b'router1#']" in out.pushed[0]


def test_partial_defaults_are_completed_not_fatal():
    # Pre-fix: a partial dict raised TypeError/KeyError on max_threads and
    # output_mode, although api.md documents `defaults` as optional/merged;
    # the merge then also wrote every default back into the caller's dict
    settings = {"output_mode": "off", "ssh_config": ""}
    cluster = ssh.Cluster([], defaults=settings)
    try:
        assert cluster.defaults is not settings  # filled on a copy
        assert cluster.defaults["output_mode"] == "off"
        assert cluster.defaults["max_threads"]
        assert "character_encoding" in cluster.defaults
        # the caller's dict is left exactly as passed
        assert settings == {"output_mode": "off", "ssh_config": ""}
    finally:
        cluster.close_connections()


def test_close_connections_stops_the_dispatcher_threads():
    # Pre-fix: workers parked in inQ.get() forever after close, so every
    # Cluster leaked its pool (up to max_threads daemons) and each derived
    # cluster added another pool per call
    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    workers = cluster.dispatcher.workers
    assert workers and all(t.is_alive() for t in workers)

    cluster.close_connections()

    # The terminate is one-way and intentional: close_connections is the
    # documented end of a cluster, so submit() must refuse work afterwards
    assert cluster.dispatcher.terminated.is_set()
    with pytest.raises(RuntimeError):
        cluster.dispatcher.submit(lambda: None)
    for worker in workers:
        worker.join(timeout=5)
    assert not any(worker.is_alive() for worker in workers)


def test_close_connections_gives_up_on_a_stuck_dispatch_job(monkeypatch, caplog):
    # dispatcher.wait() was inQ.join(): one close job parked forever (an
    # interactive password prompt, a socket with no timeout) held the
    # session open at shutdown with no way out. The drain is bounded now,
    # and the stragglers are abandoned with a warning.
    import logging

    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    stuck = threading.Event()
    cluster.dispatcher.submit(stuck.wait)
    monkeypatch.setattr(ssh, "CLOSE_DRAIN_TIMEOUT", 0.2)

    finished = threading.Event()

    def close():
        cluster.close_connections()
        finished.set()

    with caplog.at_level(logging.WARNING, logger="radssh"):
        closer = threading.Thread(target=close, daemon=True)
        closer.start()
        # Generous against the 0.2s bound: on regression (the unbounded
        # join) this comes back False instead of hanging the suite forever
        closed = finished.wait(timeout=5)
    stuck.set()  # release the worker so it can consume its terminate sentinel
    assert closed
    assert cluster.dispatcher.terminated.is_set()
    assert any("abandoning" in record.getMessage() for record in caplog.records)


def test_cluster_without_auth_builds_when_the_environment_has_no_user(monkeypatch):
    # Pre-fix: Cluster(auth=None) constructs AuthManager(), which read
    # os.environ["USER"] directly and raised KeyError on cron/systemd/
    # container/Windows environments — the documented no-auth API path
    for name in ("SSH_USER", "USER", "USERNAME", "LOGNAME"):
        monkeypatch.delenv(name, raising=False)
    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    try:
        assert cluster.auth.default_user
    finally:
        cluster.close_connections()


def test_ssh_config_is_parsed_when_defaults_are_omitted(monkeypatch, tmp_path):
    # Pre-fix: the gate tested the local `defaults` argument, which is {}
    # when omitted, so API callers never loaded the ssh_config file
    user_config = tmp_path / "config"
    user_config.write_text("Host *\n    Port 2222\n")
    base = dict(ssh.config.load_default_settings())
    base["ssh_config"] = str(user_config)
    monkeypatch.setattr(ssh.config, "load_default_settings", lambda: dict(base))
    parsed = []
    monkeypatch.setattr(
        paramiko.SSHConfig, "parse", lambda self, handle: parsed.append(handle.name)
    )
    cluster = ssh.Cluster([])
    try:
        assert str(user_config) in parsed
    finally:
        cluster.close_connections()


def test_unparsable_ssh_config_degrades_instead_of_killing_the_session(tmp_path, caplog):
    # ConfigParseError subclasses SSHException, NOT OSError: catching only
    # OSError let it escape Cluster.__init__ and kill the shell with a raw
    # paramiko traceback before a single host was contacted. A broken config
    # must degrade to "no config", naming the file, not end the session.
    import logging

    from paramiko.ssh_exception import ConfigParseError

    user_config = tmp_path / "config"
    user_config.write_text("ThisLineIsGarbage\nHost example\n    User bob\n")
    # The fixture really is fatal to paramiko's parser
    with pytest.raises(ConfigParseError), user_config.open(encoding="utf-8") as fh:
        paramiko.SSHConfig().parse(fh)
    with caplog.at_level(logging.WARNING, logger="radssh"):
        cluster = ssh.Cluster([], defaults={"ssh_config": str(user_config)})
    try:
        # Construction survived; the broken file contributed nothing. The
        # lookup may still hold system-config/paramiko defaults, so assert
        # on our file's marker directive, not an empty dict.
        assert cluster.sshconfig.lookup("example").get("user") != "bob"
        # ...and the warning names the offending file, not just the error
        assert any(str(user_config) in rec.getMessage() for rec in caplog.records)
    finally:
        cluster.close_connections()


def test_zero_max_threads_still_schedules_jobs():
    # Pre-fix: max_threads=0 (or an empty hostlist) built a pool with no
    # workers, so submitted jobs never ran
    cluster = ssh.Cluster([], defaults={"max_threads": "0", "ssh_config": ""})
    try:
        ran = threading.Event()
        cluster.dispatcher.submit(ran.set)
        assert ran.wait(5), "job never ran: dispatcher has no worker threads"
    finally:
        cluster.close_connections()


def test_limit_transport_algorithms_keeps_supported_entries():
    transport = SimpleNamespace(_preferred_ciphers=("aes256-ctr",))
    arguments = (transport, "ciphers", "_preferred_ciphers", "Ciphers", "cipher")
    ssh.limit_transport_algorithms({"ciphers": "aes256-ctr,unsupported-cipher"}, *arguments)
    assert transport._preferred_ciphers == ("aes256-ctr",)
    # an absent setting must not touch the transport's preferences
    ssh.limit_transport_algorithms({}, *arguments)
    assert transport._preferred_ciphers == ("aes256-ctr",)


def test_log_result_writes_aggregate_and_per_host_files(tmp_path):
    # Pins the log_result rewrite: identical bytes to the four hand-rolled
    # write blocks it replaced
    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    try:
        cluster.last_result = {
            "alpha": SimpleNamespace(
                result=ssh.CommandResult(
                    command="uptime",
                    return_code=0,
                    status="*** Complete ***",
                    stdout=b"line1\nline2",
                    stderr=b"",
                )
            ),
            "beta": SimpleNamespace(result=ValueError("boom")),
        }
        cluster.log_result(str(tmp_path))
        assert (tmp_path / "out.log").read_text() == (
            '[alpha] === "uptime" *** Complete *** [0] ===\n[alpha]line1\n[alpha]line2\n'
        )
        assert (tmp_path / "err.log").read_text() == "[beta]boom\n"
        assert (tmp_path / "alpha.log").read_text() == (
            '=== "uptime" *** Complete *** [0] ===\nline1\nline2\n'
        )
        assert (tmp_path / "beta.log").read_text() == "boom\n"
        assert not (tmp_path / "alpha.stderr").exists()
    finally:
        cluster.close_connections()


def test_run_command_abandons_batch_when_result_polling_keeps_failing():
    # A results path that raises on every poll can never drain self.pending:
    # run_command must give up loudly instead of spinning forever - a
    # catch-all that logs and loops turns any persistent bug in the
    # results path into an infinite hot loop over the console queue.
    from radssh.console import RadSSHConsole, monochrome

    console = RadSSHConsole(formatter=monochrome)
    cluster = ssh.Cluster([], console=console, defaults={"ssh_config": ""})
    try:
        messages = []
        cluster.console.q.put = lambda item: messages.append(item)
        cluster.connections = {"alpha": object()}

        def broken_poll():
            raise RuntimeError("poll path is broken")

        original_dispatcher = cluster.dispatcher
        cluster.dispatcher.async_results = broken_poll

        result = cluster.run_command("uptime")

        # Returned instead of hanging, said so on the console, dropped the
        # uncollectable batch, and swapped in a clean dispatcher
        assert result == {}
        assert cluster.pending == {}
        assert cluster.dispatcher is not original_dispatcher
        assert any("Abandoned" in text for _tag, text in messages)
    finally:
        cluster.close_connections()


def test_sftp_ctrl_c_reports_then_stops_waiting_on_the_second_press():
    # The old handler swallowed the interrupt: "SFTP Transfer ignored."
    # printed and the loop went straight back to waiting - a Ctrl-C that
    # changed nothing while claiming the transfer had been called off.
    # First press now reports what is still running; the second (within
    # 2s, same as run_command) stops the wait and swaps the dispatcher so
    # the abandoned jobs' late results cannot surface in a later batch.
    from radssh.console import RadSSHConsole, monochrome

    console = RadSSHConsole(formatter=monochrome)
    cluster = ssh.Cluster([], console=console, defaults={"ssh_config": ""})
    try:
        messages = []
        cluster.console.q.put = lambda item: messages.append(item)
        cluster.pending = {1: "alpha", 2: "beta"}  # transfers "in flight"

        presses = {"n": 0}

        def interrupting():
            presses["n"] += 1
            if presses["n"] > 2:
                # Old code swallowed both presses and looped forever;
                # surface instead of spinning the test suite
                raise RuntimeError("still waiting after two interrupts")
            raise KeyboardInterrupt

        original_dispatcher = cluster.dispatcher
        cluster.dispatcher.async_results = interrupting

        result = cluster.sftp("somefile")

        assert result == {}
        assert presses["n"] == 2  # both presses ran: first one kept waiting
        assert cluster.pending == {}  # second press abandoned the wait
        assert cluster.dispatcher is not original_dispatcher
        assert original_dispatcher.terminated.is_set()
        texts = [text for _tag, text in messages]
        assert any("alpha, beta" in text and "again" in text for text in texts)  # press 1
        assert any("Stopped waiting for 2" in text for text in texts)  # press 2
        assert not any("ignored" in text for text in texts)
    finally:
        cluster.close_connections()


def test_prep_command_substitutes_mux_bytes_instead_of_skipping_the_host():
    from radssh.console import RadSSHConsole, monochrome

    cluster = ssh.Cluster(
        [], console=RadSSHConsole(formatter=monochrome), defaults={"ssh_config": ""}
    )
    try:
        cluster.connections = {"node1": object()}
        # multiplex() stores raw stdout fragments: bytes
        cluster.mux = {"node1": b"/mnt/brickA /mnt/brickB"}
        # Pre-fix: replace() got bytes, raised TypeError, and prep_command
        # returned None — run_command then skipped the host entirely, so any
        # template using %mux% ran on none of the multiplexed hosts
        assert cluster.prep_command("mount %mux%", "node1") == "mount /mnt/brickA /mnt/brickB"
    finally:
        cluster.close_connections()


def test_prep_command_names_the_missing_version_for_a_transport_that_never_identified():
    from radssh.console import RadSSHConsole, monochrome

    class _SilentTransport(paramiko.Transport):
        # Transport.__init__ never ran (no socket), so remote_version is unset
        def __init__(self):
            self.remote_version = None

        def getpeername(self):
            return ("192.0.2.9", 22)

    cluster = ssh.Cluster(
        [], console=RadSSHConsole(formatter=monochrome), defaults={"ssh_config": ""}
    )
    try:
        cluster.connections = {"node1": _SilentTransport()}
        # Pre-fix: remote_version None went straight into replace() and raised
        assert cluster.prep_command("echo %ssh_version%", "node1") == "echo No Connection"
    finally:
        cluster.close_connections()


class _FakeChannel:
    """Scripted channel: recv() drains the script, then reports EOF."""

    def __init__(self, recv_script=(), stderr_script=(), exit_code=0, name="session"):
        self.recv_script = list(recv_script)
        self.stderr_script = list(stderr_script)
        self.exit_code = exit_code
        self.name = name
        self.status_event = threading.Event()
        self.sent = []
        self.sent_all = []
        self.executed = None
        self.closed = False

    def set_name(self, name):
        self.name = name

    def get_name(self):
        return self.name

    def exec_command(self, cmd):
        self.executed = cmd

    def settimeout(self, timeout):
        self.timeout = timeout

    def recv(self, nbytes):
        if self.recv_script:
            item = self.recv_script.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return b""

    def recv_stderr(self, nbytes):
        if self.stderr_script:
            return self.stderr_script.pop(0)
        return b""

    def recv_ready(self):
        # prime_persistent_session drains "accumulated" output first; none here
        return False

    def exit_status_ready(self):
        return not self.recv_script

    def recv_exit_status(self):
        return self.exit_code

    def send(self, data):
        self.sent.append(data)

    def sendall(self, data):
        self.sent_all.append(data)

    def close(self):
        self.closed = True


class _FakeTransport(paramiko.Transport):
    """Transport subclass (exec_command type-checks isinstance) with no socket."""

    def __init__(self, session=None, authenticated=True, channels=None):
        # Transport is a Thread subclass: its name property asserts
        # Thread.__init__ ran. No thread is started.
        threading.Thread.__init__(self)
        self._session = session
        self._auth = authenticated
        self._channels = channels if channels is not None else {}
        self.remote_version = "SSH-2.0-OpenSSH_9.6"
        self.name = "node1"

    def is_authenticated(self):
        return self._auth

    def open_session(self):
        return self._session


def test_abort_event_is_per_cluster():
    # Pre-fix: a module-global Event meant Ctrl-C in one cluster aborted
    # in-flight commands of every other cluster in the process — reachable
    # through *get's nested run, multiplex(), tunnel_connections(), and the
    # jumpbox plugin's own Cluster
    first = ssh.Cluster([], defaults={"ssh_config": ""})
    second = ssh.Cluster([], defaults={"ssh_config": ""})
    try:
        assert first.user_abort is not second.user_abort
        first.user_abort.set()
        assert not second.user_abort.is_set()
    finally:
        first.close_connections()
        second.close_connections()


def test_exec_command_honors_a_caller_supplied_abort_event():
    # The per-cluster event reaches the read loop: run_command submits it,
    # and a set event stops the command with the Ctrl-C completion marker
    ssh.user_abort.clear()
    abort = threading.Event()
    abort.set()
    channel = _FakeChannel(recv_script=[b"data\n"])

    result = ssh.exec_command(
        "node1", _FakeTransport(channel), "long-running", ssh.Quota(), None, abort_event=abort
    )

    assert result.status == "*** <Ctrl-C> Abort ***"


def test_exec_command_streams_output_and_reads_the_return_code():
    # exec_command is the core execution loop and was previously only ever
    # exercised through mocks: completion status, exit code, both streams,
    # and the console queue tagging all come from here
    import queue as queue_mod

    ssh.user_abort.clear()
    channel = _FakeChannel(recv_script=[b"hello\n"], stderr_script=[b"warn\n"], exit_code=42)
    out_q = queue_mod.Queue()

    result = ssh.exec_command("node1", _FakeTransport(channel), "uptime", ssh.Quota(), out_q)

    assert result.status == "*** Complete ***"
    assert result.return_code == 42
    # close() keeps the raw buffer byte-exact: *get/*tar write
    # result.stdout to disk, and a stripped trailing newline corrupts any
    # payload whose last byte is 0x0a. The console queue still receives
    # the line without its delimiter (see the drained assertion below).
    assert result.stdout == b"hello\n"
    assert result.stderr == b"warn\n"
    assert channel.executed == "uptime"
    assert channel.closed
    drained = []
    while not out_q.empty():
        drained.append(out_q.get())
    assert drained == [(("node1", False), "hello"), (("node1", True), "warn")]


def test_exec_command_reads_stderr_without_a_timeout_when_the_buffer_is_empty():
    # Pre-fix: settimeout(0.1) before every recv_stderr() slept 0.1s per
    # loop iteration whenever stderr had nothing — capping stdout at ~160
    # KB/s per host, so a 10 MB *get paid ~64s of pure sleep. EOF detection
    # must still work: paramiko returns b"" for a closed pipe even at 0.0
    ssh.user_abort.clear()
    channel = _FakeChannel(recv_script=[b"hello\n"])
    timeouts = []
    original_settimeout = channel.settimeout

    def spy(timeout):
        timeouts.append(timeout)
        original_settimeout(timeout)

    channel.settimeout = spy

    result = ssh.exec_command("node1", _FakeTransport(channel), "uptime", ssh.Quota(), None)

    assert result.status == "*** Complete ***"  # stderr EOF still observed
    assert 0.0 in timeouts  # the non-blocking stderr read
    assert 0.1 not in timeouts  # the per-iteration sleep tax


def test_exec_command_enforces_the_byte_quota():
    ssh.user_abort.clear()
    channel = _FakeChannel(recv_script=[b"x" * 100])
    quota = ssh.Quota({"quota.bytes": 10})

    result = ssh.exec_command("node1", _FakeTransport(channel), "yes", quota, None)

    assert result.status == "*** Byte Limit (10) Reached ***"
    assert result.return_code is None  # killed by quota, not by the command
    assert result.stdout == b"x" * 100
    assert channel.closed


def test_exec_command_skips_unauthenticated_connections():
    ssh.user_abort.clear()
    # Failed connections live in cluster.connections as plain objects
    for dead in (object(), _FakeTransport(authenticated=False)):
        result = ssh.exec_command("node1", dead, "uptime", ssh.Quota(), None)
        assert result.status == "*** Skipped ***"
        assert result.return_code is None
        assert result.stdout == b""


def test_exec_command_feeds_initial_input_on_a_fresh_session():
    ssh.user_abort.clear()
    channel = _FakeChannel(recv_script=[b"ok\n"])

    ssh.exec_command(
        "node1",
        _FakeTransport(channel),
        "sudo -S id",
        ssh.Quota(),
        None,
        initial_input="hunter2\n",
    )

    # Encoded bytes on the command's stdin, right after exec_command opens it
    assert channel.sent_all == [b"hunter2\n"]


def test_exec_command_drives_a_persistent_force_tty_session_to_its_prompt():
    ssh.user_abort.clear()
    channel = _FakeChannel(
        recv_script=[b"router1#", b"uptime output\r\nrouter1#"],
        name="SSH-2.0-OpenSSH_9.6",  # discovery key: name == transport.remote_version
    )
    transport = _FakeTransport(channels={0: channel})

    result = ssh.exec_command("node1", transport, "uptime", ssh.Quota(), None)

    # Prompt primed (newlines), command line sent, return when the prompt came back
    assert "\n\n\n\n\n" in channel.sent_all
    assert channel.sent == ["uptime\n"]
    assert result.status == "*** Returned To Prompt ***"
    assert result.return_code == 0  # persistent sessions have no real exit status
    # The session must survive for the next command
    assert not channel.closed
    assert b"Start of Exec" in result.stdout


def test_force_tty_pager_prompt_is_compared_as_bytes():
    # Pre-fix: endswith("--More--") on recv()'s bytes raised TypeError, the
    # dispatcher stored the exception as the job result, and every pager hit
    # reported a failed host — exactly the case the check exists to handle
    # (force_tty hosts whose pager survived signon=term length 0)
    ssh.user_abort.clear()
    channel = _FakeChannel(
        recv_script=[b"router1#", b"show ip route --More--", b"router1#"],
        name="SSH-2.0-OpenSSH_9.6",  # discovery key: name == transport.remote_version
    )
    transport = _FakeTransport(channels={0: channel})

    result = ssh.exec_command("node1", transport, "show ip route", ssh.Quota(), None)

    assert " " in channel.sent_all  # pager advanced with a space
    assert result.status == "*** Returned To Prompt ***"


def test_every_radssh_loglevel_value_applies_as_its_own_python_level():
    # A 1000-host fleet run logged "Unknown LogLevel (CRITICAL)" once per
    # connection: Cluster injects the cluster loglevel into ssh_config when
    # the file has no LogLevel. The native value must resolve to the Python
    # level of the same name - loglevel=INFO means logging.INFO on the
    # paramiko channel, not sshd's INFO (which maps to Python WARNING).
    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    try:
        for index, level in enumerate(("CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG")):
            cluster.defaults["loglevel"] = level
            sshconfig = cluster.get_ssh_config(f"h{index}", f"h{index}")
            assert ssh.resolve_loglevel(sshconfig["loglevel"]) == getattr(logging, level)
    finally:
        cluster.close_connections()


def test_resolve_loglevel_keeps_ssh_config_meaning_and_rejects_junk():
    # ssh_config-origin names keep their OpenSSH meaning: sshd's INFO is
    # chatty, so Python WARNING is the faithful translation. QUIET must
    # silence rather than inherit (NOTSET would inherit from the parent).
    assert ssh.resolve_loglevel("INFO") == logging.WARNING
    assert ssh.resolve_loglevel("VERBOSE") == logging.INFO
    assert ssh.resolve_loglevel("QUIET") > logging.CRITICAL
    assert ssh.resolve_loglevel(20) == logging.INFO  # pre-resolved digit level
    assert ssh.resolve_loglevel("BOGUS") is None


def test_non_numeric_settings_warn_and_fall_back_instead_of_crashing():
    # Config files hold strings: quota.time=soon raised ValueError inside
    # Quota.__init__ and killed Cluster construction before any connect
    with pytest.warns(RuntimeWarning) as record:
        cluster = ssh.Cluster(
            [],
            defaults={
                "max_threads": "many",
                "quota.time": "soon",
                "quota.bytes": "lots",
                "ssh_config": "",
            },
        )
    try:
        messages = [str(w.message) for w in record]
        assert any("max_threads" in m for m in messages)
        assert any("quota.time" in m for m in messages)
        assert any("quota.bytes" in m for m in messages)
        assert cluster.quota.time_limit == 0  # unlimited, not a crash
        assert cluster.dispatcher.threadpool_size >= 1
    finally:
        cluster.close_connections()


def test_quota_time_accepts_fractional_seconds():
    # Parity with *quota, which has always assigned floats
    assert ssh.Quota({"quota.time": "0.5"}).time_limit == 0.5


def test_enable_with_no_matching_pattern_warns_before_disabling_everything():
    # enable([]) / a typo'd pattern disables every host; without a warning
    # the fleet goes quiet with no clue why the next command hits nothing
    import queue as queue_mod

    cluster = ssh.Cluster.__new__(ssh.Cluster)
    cluster.connections = {"web1": object(), "web2": object()}
    cluster.console = SimpleNamespace(q=queue_mod.Queue())
    cluster.disabled = set()
    cluster.enable(["nonexist*"])
    assert cluster.disabled == {"web1", "web2"}  # behavior itself is unchanged
    drained = []
    while not cluster.console.q.empty():
        _tag, text = cluster.console.q.get_nowait()
        drained.append(text)
    assert any("No hosts matched" in m for m in drained)


def test_reauth_superseded_auth_managers_close_with_the_cluster(monkeypatch, capsys):
    # reauth() builds a replacement AuthManager per call but keeps the
    # cluster's own manager (later *retry rounds authenticate with its
    # credentials), so the replacement must be tracked and closed with the
    # cluster - or each reauth leaks an AuthManager and its agent socket
    created = []

    class StubAuth:
        def __init__(self, default_user="u", **kwargs):
            self.default_user = default_user
            self.closed = False
            created.append(self)

        def close(self):
            self.closed = True

    monkeypatch.setattr(ssh, "AuthManager", StubAuth)
    monkeypatch.setattr(ssh, "user_password", lambda prompt: "typed-pw")
    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    original = cluster.auth
    try:
        cluster.reauth("someone_new")
        assert cluster.auth is original, "later retry rounds use the cluster's manager"
        assert len(created) == 2 and created[1] in cluster._retired_auth
    finally:
        cluster.close_connections()
        capsys.readouterr()
    assert original.closed and created[1].closed


def test_cluster_as_a_context_manager_closes_on_exit():
    with ssh.Cluster([], defaults={"ssh_config": ""}) as cluster:
        pass
    assert cluster.dispatcher.terminated.is_set()


def test_paramiko_private_attributes_radssh_uses_still_exist():
    # radssh reads these internals directly (inventory: docs/TODO.md); an
    # upgrade that renames one must fail HERE as a clear test error, not as
    # an AttributeError mid-connection against a real fleet
    for name in (
        "_preferred_keys",
        "_preferred_ciphers",
        "_preferred_kex",
        "_preferred_macs",
        "_send_user_message",
    ):
        assert hasattr(paramiko.Transport, name), name
    transport = paramiko.Transport(socket.socket())
    try:
        assert hasattr(transport, "_channels"), "_channels"
        assert hasattr(transport, "completion_event"), "completion_event"
        assert hasattr(paramiko.Channel(0), "status_event"), "status_event"
    finally:
        transport.close()


# --- sftp results and the CommandResult contract ---


class _FakeSFTPClient:
    """Enough sftp client for sftp_thread: put, chmod, chown, close."""

    def put(self, srcfile, dstfile):
        pass

    def chmod(self, dstfile, mode):
        pass

    def chown(self, dstfile, uid, gid):
        pass

    def close(self):
        pass


class _FakeSFTPTransport:
    def open_sftp_client(self):
        return _FakeSFTPClient()


def _sftp_result():
    attrs = SimpleNamespace(st_size=4096, st_mode=0o644, st_uid=0, st_gid=0)
    return ssh.sftp_thread("alpha", _FakeSFTPTransport(), "/tmp/thing", attrs=attrs)


def test_sftp_thread_reports_bytes():
    # sftp_thread returns str in a bytes field: the str crashes
    # log_result (_tagged_lines splits on b"\n") and every output-scanning
    # *command after a routine *sftp.
    result = _sftp_result()
    assert isinstance(result.stdout, bytes)
    assert isinstance(result.stderr, bytes)
    assert result.stdout == b"Transferred 4096 bytes"


def test_command_result_rejects_str_output_fields():
    # F16: the type contract has an interpreter now - a producer that
    # formats a str fails at construction, naming the field, instead of
    # surfacing as a TypeError in a consumer.
    with pytest.raises(TypeError, match="CommandResult.stdout must be bytes"):
        ssh.CommandResult(command="x", return_code=0, status="s", stdout="text", stderr=b"")
    with pytest.raises(TypeError, match="CommandResult.stderr must be bytes"):
        ssh.CommandResult(command="x", return_code=0, status="s", stdout=b"", stderr="")
    ok = ssh.CommandResult(command="x", return_code=0, status="s", stdout=b"", stderr=b"")
    assert ok.stdout == b""


def test_sftp_shaped_last_result_survives_log_result(tmp_path):
    # The F1 failure mode end to end: transfer a file, then log - the API
    # path docs/how-to/script-with-the-api.md walks.
    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    cluster.last_result = {"alpha": SimpleNamespace(result=_sftp_result())}
    cluster.log_result(str(tmp_path))
    assert b"Transferred 4096 bytes" in (tmp_path / "out.log").read_bytes()


def test_star_grep_scans_an_sftp_shaped_result(capsys):
    # The other F1 consumer: *grep splits stdout on b"\n".
    class _Cluster:
        defaults = {"character_encoding": "utf-8"}
        last_result = {"alpha": SimpleNamespace(completed=True, result=_sftp_result())}

        def __iter__(self):
            return iter(self.last_result)

    star_grep(_Cluster(), None, "*grep Transferred")
    assert "Transferred 4096 bytes" in capsys.readouterr().out


# --- tunneled connections and the address consumers report ---


class _JumpChan:
    """Stub channel whose socket is the jump host: getpeername reports it."""

    def getpeername(self):
        return ("203.0.113.9", 2222)

    def settimeout(self, timeout):
        pass

    def send(self, data):
        return len(data)

    def recv(self, size):
        raise EOFError

    def close(self):
        pass

    def set_shutdown(self, how):
        pass


def test_tunneled_connection_stamps_the_configured_target(monkeypatch, tmp_path):
    # connection_worker stamps the configured target on a transport built
    # over a tunnel channel, whose socket address is the jump host's

    class _RecordingTransport:
        def __init__(self, sock):
            self.sock = sock
            self._log = "radssh"
            self.remote_version = None

        def set_log_channel(self, name):
            self._log = name

        def get_log_channel(self):
            return self._log

        def is_active(self):
            return True  # no handshake: skip start_client

        def close(self):
            pass

        def getpeername(self):
            return self.sock.getpeername()

    monkeypatch.setattr(ssh.paramiko, "Transport", _RecordingTransport)
    monkeypatch.setattr(ssh.known_hosts, "verify_transport_key", lambda *a, **k: None)
    global_kh = tmp_path / "ssh_known_hosts"
    global_kh.write_text("")
    user_kh = tmp_path / "known_hosts"
    user_kh.write_text("")
    sshconfig = {
        "hostname": "web1.example.org",
        "port": "2222",
        "globalknownhostsfile": str(global_kh),
        "userknownhostsfile": str(user_kh),
    }
    auth = SimpleNamespace(default_user="u", authenticate=lambda t, cfg: None)
    t = ssh.connection_worker("web1", _JumpChan(), auth, sshconfig=sshconfig)
    assert ssh.peer_address(t) == ("web1.example.org", 2222)
    # the jump socket is untouched underneath: getpeername still says jump
    assert t.getpeername() == ("203.0.113.9", 2222)


def test_percent_ip_and_enable_report_the_target_not_the_jump_host():
    # F3 consumers: %ip% substitution and *enable's IP globbing read the
    # stamped target through a real Transport over a stub jump channel
    import queue as queue_mod

    t = paramiko.Transport(_JumpChan())
    t.radssh_peer = ("198.51.100.4", 22)
    t.remote_version = None
    try:
        cluster = ssh.Cluster.__new__(ssh.Cluster)
        cluster.connections = {"web1": t}
        cluster.mux = None
        cluster.reverse_port = {}
        cluster.uuid = "test-uuid"
        cluster.user_vars = {}
        cluster.console = SimpleNamespace(q=queue_mod.Queue())
        cluster.disabled = set()
        assert cluster.prep_command("echo %ip%", "web1") == "echo 198.51.100.4"
        cluster.enable(["198.51.100.*"])
        assert "web1" not in cluster.disabled  # the jump host's IP wouldn't match
    finally:
        t.close()


# --- a dropped transport mid-command ---


def test_dropped_transport_mid_command_keeps_partial_output():
    # An exception escaping the read loop must still close the channel and
    # both streams and come back as a failed result: the captured output
    # has to reach *result and log_result
    ssh.user_abort.clear()
    channel = _FakeChannel(recv_script=[b"partial line\n", paramiko.SSHException("stream died")])
    result = ssh.exec_command("node1", _FakeTransport(channel), "long-cmd", ssh.Quota(), None)
    assert result.return_code is None
    assert result.status.startswith("*** Failed:") and "stream died" in result.status
    assert result.stdout == b"partial line\n"  # byte-exact capture before the drop survives
    assert channel.closed  # finally released the channel


def test_chunker_ctrl_c_reaches_the_caller(monkeypatch):
    # The chunk-delay handler must re-raise Ctrl-C: printing and keeping
    # on would print a line per remaining chunk, keep the batch running,
    # and the two-press abort would never see the interrupt
    def boom(seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(ssh.time, "sleep", boom)
    chunker = ssh.Chunker(grouping=1, delay=1)
    chunker.add("h1", "h2")
    it = iter(chunker)
    assert next(it) == ["h1"]
    with pytest.raises(KeyboardInterrupt):
        next(it)  # must propagate, not yield the next chunk


def test_exec_command_restores_the_keepalive_event_slot():
    # KeepAlive must restore transport.completion_event: the transport
    # cannot keep a foreign Event for its remaining life
    ssh.user_abort.clear()
    channel = _FakeChannel(recv_script=[b"hello\n"], exit_code=0)
    transport = _FakeTransport(channel)
    prior = threading.Event()
    transport.completion_event = prior
    result = ssh.exec_command("node1", transport, "uptime", ssh.Quota(), None)
    assert result.return_code == 0
    assert transport.completion_event is prior


def test_exec_command_leaves_no_event_when_there_was_none():
    # paramiko has no completion_event until someone sets one: the slot
    # must not be left behind at all
    ssh.user_abort.clear()
    channel = _FakeChannel(recv_script=[b"hello\n"], exit_code=0)
    transport = _FakeTransport(channel)
    assert "completion_event" not in transport.__dict__
    ssh.exec_command("node1", transport, "uptime", ssh.Quota(), None)
    assert "completion_event" not in transport.__dict__


def test_persistent_session_scan_survives_a_concurrent_channel_change():
    # The transport thread opens/closes channels while we scan the live
    # dict view: RuntimeError ("dictionary changed size during iteration")
    # escaped _uses_persistent_session, exec_command's own scan, and
    # close_connection's sign-off. The scan must snapshot first.
    transport = _FakeTransport()

    class _ChurningChannel:
        def __init__(self):
            self.churned = False

        def get_name(self):
            if not self.churned:
                self.churned = True
                transport._channels["late"] = object()  # resize mid-scan
            return "SSH-2.0-CHURN"

    channel = _ChurningChannel()
    transport._channels["session"] = channel
    assert ssh._uses_persistent_session(transport) is False
    assert channel.churned  # the mutation really happened during the scan


def test_exec_command_channel_setup_failure_returns_a_failed_result():
    # open_session/exec ran OUTSIDE the try: a transport that died between
    # is_authenticated() and now raised straight out of exec_command, and
    # the dispatcher stored the exception instead of a CommandResult.
    class _DeadTransport(_FakeTransport):
        def open_session(self):
            raise OSError("connection gone")

    result = ssh.exec_command("node1", _DeadTransport(), "uptime", ssh.Quota(), None)
    assert result.status == "*** Failed: OSError: connection gone ***"
    assert result.return_code is None
    assert result.stdout == b""


def test_exec_command_eof_before_exit_status_still_enforces_the_time_quota():
    # Both streams at EOF while exit_status_ready() stays False: recv()
    # returns b"" immediately and never times out, so only the pacing wait
    # advances the idle clock - otherwise the loop spins at 100Hz forever
    # and quota.time and keepalive never fire.
    ssh.user_abort.clear()
    abort = threading.Event()

    class _HungChannel(_FakeChannel):
        """Streams closed; exit status never arrives.

        status_event is pre-set so the EOF waits wake instantly and the
        quota - not wall time - ends the run. After 21 reads without a
        quota break the channel trips abort: a regressed loop that never
        advances quiet_time then FAILS the assertion quickly instead of
        spinning forever (the autouse _no_prompt_delay fixture patches
        time.sleep process-wide, so a time-based watchdog would fire on
        the first pass).
        """

        def __init__(self):
            super().__init__()
            self.status_event.set()
            self.reads = 0

        def recv(self, nbytes):
            self.reads += 1
            if self.reads > 21:
                abort.set()
            return b""

        def exit_status_ready(self):
            return False

    result = ssh.exec_command(
        "node1",
        _FakeTransport(session=_HungChannel()),
        "sleep 100",
        ssh.Quota({"quota.time": 1}),
        None,
        abort_event=abort,
    )
    assert result.status.startswith("*** Time Limit (1) Reached ***")


def test_persistent_abort_does_not_report_return_code_zero():
    # `if persistent_session: return_code = 0` ran unconditionally after
    # the loop: an aborted or quota-killed force_tty run reported rc 0 to
    # every consumer that trusts the code alone (*grep, *err). Only a
    # completion inside NORMAL_COMPLETIONS earns the 0.
    ssh.user_abort.clear()
    channel = _FakeChannel(
        recv_script=[b"router1#", b"uptime"],
        name="SSH-2.0-OpenSSH_9.6",  # discovery key: name == transport.remote_version
    )
    transport = _FakeTransport(channels={0: channel})
    abort = threading.Event()
    abort.set()

    result = ssh.exec_command("node1", transport, "uptime", ssh.Quota(), None, abort_event=abort)

    assert result.status == "*** <Ctrl-C> Abort ***"
    assert result.return_code is None
    # the session itself must survive the aborted command
    assert not channel.closed


def test_tunnel_connections_refuses_an_empty_cluster_and_a_failed_jumpbox():
    # list(...)[0] on an empty cluster raised IndexError, and a jumpbox
    # holding the Exception the failed-connect path stores (no
    # open_channel) raised AttributeError - both instead of "no tunnel"
    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    try:
        assert cluster.tunnel_connections(["a.example"]) is None
        cluster.connections["bad"] = OSError("failed connect")
        assert cluster.tunnel_connections(["a.example"], jumpbox="bad") is None
        assert cluster.tunnel_connections(["a.example"], jumpbox="missing") is None
    finally:
        cluster.close_connections()


def test_sftp_thread_closes_the_client_even_when_the_put_fails():
    # open_sftp_client() had no finally: a failed put/chmod leaked the
    # SFTP client for the life of the transport
    class _DyingSFTP:
        def __init__(self):
            self.closed = False

        def put(self, src, dst):
            raise OSError("disk full")

        def close(self):
            self.closed = True

    client = _DyingSFTP()
    transport = SimpleNamespace(open_sftp_client=lambda: client)
    attrs = SimpleNamespace(st_mode=0o755, st_uid=0, st_gid=0, st_size=4)
    with pytest.raises(OSError, match="disk full"):
        ssh.sftp_thread("h1", transport, "/tmp/src", "dst", attrs)
    assert client.closed


def test_tagged_lines_emits_nothing_for_empty_output():
    # b"".strip().split(b"\n") is [b""]: a host that produced no output
    # wrote a blank "[host]" line into out.log right after the header
    assert ssh.Cluster._tagged_lines("h1", b"", "UTF-8") == []
    assert ssh.Cluster._tagged_lines("h1", b"   \n", "UTF-8") == []
    assert ssh.Cluster._tagged_lines("h1", b"up\n", "UTF-8") == [b"[h1]up\n"]


def test_log_result_sanitizes_host_labels_in_filenames(tmp_path):
    # str(k) went straight into logdir/<label>.log: a refused-CIDR label
    # (shell fallback for "192.0.2.0/8") opened inside a nonexistent
    # subdirectory and killed the session; a traversal label wrote outside
    # logdir. The per-host files land as one component now.
    from radssh.dispatcher import JobSummary

    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    try:
        job = JobSummary(
            True,
            0,
            ssh.CommandResult(command="id", return_code=0, status="ok", stdout=b"x\n", stderr=b""),
            1.0,
        )
        cluster.last_result = {"../../escape": job, "192.0.2.0/8": job}
        cluster.log_result(str(tmp_path))
        assert (tmp_path / "escape.log").exists()  # dot/slash parts dropped
        assert (tmp_path / "192.0.2.0_8.log").exists()
        assert not (tmp_path.parent / "escape.log").exists()
        # and nothing above tmp_path got written
        assert not (tmp_path.parent / "192.0.2.0").exists()
    finally:
        cluster.close_connections()


def test_line_quota_fires_without_a_console_queue():
    # ordered/off modes submit exec_command with streamQ=None; line_count
    # must still advance there, or quota.lines is dead outside stream
    # mode.
    channel = _FakeChannel(recv_script=[b"l1\nl2\nl3\n"], exit_code=0)
    quota = ssh.Quota({"quota.lines": 2})
    result = ssh.exec_command("node1", _FakeTransport(channel), "seq 3", quota, None)
    assert result.status.startswith("*** Line Limit (2) Reached")


def test_chunked_run_stops_launching_chunks_after_the_two_press_abort():
    # Once the two-press Ctrl-C sets user_abort, the chunk loop must stop
    # before sleeping chunk_delay and SUBMITTING the next chunk's remote
    # commands - hosts would run a command the operator had aborted, only
    # to have its output discarded.
    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    try:
        cluster.user_abort.set()  # the second Ctrl-C already happened
        for h in ("h1", "h2", "h3"):
            cluster.connections[h] = _FakeTransport(
                _FakeChannel(recv_script=[b"ok\n"], exit_code=0)
            )
        cluster.chunk_size = 1
        cluster.chunk_delay = 0
        result = cluster.run_command("uptime")
        assert list(result) == ["h1"]  # chunks 2 and 3 never submitted
    finally:
        cluster.user_abort.clear()
        cluster.close_connections()


def test_time_quota_fires_while_only_stderr_is_silent():
    # stdout at EOF: recv() returns instantly forever, so the pacing wait
    # at the bottom of the loop must run and credit quiet_time - or
    # quota.time never fires and the loop lives on past the limit.
    class _OpenQuietStderr(_FakeChannel):
        def recv_stderr(self, nbytes):
            raise TimeoutError("pipe open, no data")  # never EOF

    ch = _OpenQuietStderr()  # recv_script empty -> stdout EOF immediately
    ch.status_event.set()  # waits wake instantly; quota must still fire
    quota = ssh.Quota({"quota.time": 1})
    result = ssh.exec_command("node1", _FakeTransport(ch), "slow", quota, None)
    assert result.status.startswith("*** Time Limit (1) Reached")


def test_active_stderr_stops_the_idle_clock_and_drains_full_speed():
    # stderr output is output: it must reset quiet_time (or quota.time
    # fires mid-transfer) and mark progress (or each pass pays a 0.4s
    # pacing wait - 4096B per wait, ~10KB/s).
    class _ChattyStderr(_FakeChannel):
        reads = 0

        def recv_stderr(self, nbytes):
            type(self).reads += 1
            return b"e" * 4096  # continuous stderr, never EOF

    ch = _ChattyStderr()
    ch.status_event.set()
    quota = ssh.Quota({"quota.time": 1})
    # stop after enough passes that a quiet_time leak would have fired:
    # each progress pass must leave quiet_time at 0
    original = ch.recv

    def recv_limited(nbytes):
        if _ChattyStderr.reads >= 6:
            raise paramiko.SSHException("script end")
        return original(nbytes)

    ch.recv = recv_limited  # type: ignore[method-assign]
    result = ssh.exec_command("node1", _FakeTransport(ch), "errout", quota, None)
    # six full-speed stderr passes happened before the scripted end
    assert _ChattyStderr.reads >= 6
    # and the run ended by the script, not by a spurious time limit
    assert "Time Limit" not in result.status


def test_reauth_blank_prompt_keeps_identity_files_but_password_clears(monkeypatch, capsys):
    # The blank-prompt branch reuses self.auth ("retry auth options with
    # the new user"), so its identityfile must stay: the configured keys
    # ARE the existing options for that retry. A typed password is the
    # password path: cleared.
    seen = []

    def worker(host, conn, auth, sshconfig=None):
        seen.append((host, dict(sshconfig or {})))
        raise OSError("dial not wanted in this test")

    monkeypatch.setattr(ssh, "connection_worker", worker)
    monkeypatch.setattr(ssh, "user_password", lambda prompt: "")  # blank: reuse options

    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    monkeypatch.setattr(
        cluster,
        "get_ssh_config",
        lambda k, spec: {"hostname": "real.example.com", "identityfile": ["/key"]},
    )
    try:
        cluster.connections["h1"] = OSError("failed connect")
        cluster.reauth("someone_new")
        assert seen and seen[0][0] == "h1"
        assert seen[0][1]["identityfile"] == ["/key"]  # keys kept on reuse

        seen.clear()
        cluster.connections["h1"] = OSError("failed connect")
        monkeypatch.setattr(ssh, "user_password", lambda prompt: "typed-pw")  # fresh password
        cluster.reauth("someone_new")
        assert seen[0][1]["identityfile"] == []  # password path drops keys
    finally:
        cluster.close_connections()
        capsys.readouterr()


def test_reauth_skips_tunneled_specs_instead_of_dialing_the_label(monkeypatch, capsys):
    # jump:/tunnel_connections store the Channel/socket in host_specs;
    # there is no address to redial, and the LABEL ("bastion--target")
    # is not a hostname - skip with a message instead of dialing it.
    seen = []

    def worker(host, conn, auth, sshconfig=None):
        seen.append(host)
        raise OSError("dial not wanted")

    monkeypatch.setattr(ssh, "connection_worker", worker)
    monkeypatch.setattr(ssh, "user_password", lambda prompt: "")

    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    noted = []
    # quiet mode suppresses console printing here; record the messages
    monkeypatch.setattr(cluster.console, "message", lambda m, label="CONSOLE": noted.append(str(m)))
    try:
        cluster.connections["bastion--target"] = OSError("failed connect")
        cluster.host_specs["bastion--target"] = object()  # Channel-shaped, not str
        cluster.connections["normal"] = OSError("failed connect")
        cluster.host_specs["normal"] = "normal.example.com"
        cluster.reauth("someone_new")
        assert seen == ["normal"]  # tunneled one skipped, plain one redialed
        assert any("tunneled connection" in m for m in noted)
    finally:
        cluster.close_connections()
        capsys.readouterr()


def test_close_connections_releases_the_auth_agent(monkeypatch):
    # The lazily-opened agent socket is released on cluster teardown; the
    # property reopens on demand, so sharing stays safe.
    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    closed = []
    monkeypatch.setattr(cluster.auth, "close", lambda: closed.append(True))
    cluster.close_connections()
    assert closed == [True]


def test_duplicate_host_labels_connect_once(monkeypatch):
    # Two jobs for one label overwrote connections[label] and leaked the
    # transport the first established; host_specs kept the LAST spec while
    # the FIRST transport stayed - now one job, first spec wins (P3)
    calls = []

    def worker(host, conn, auth, sshconfig=None):
        calls.append((host, conn))
        # duck-typed stand-in: close_connection skips non-paramiko values,
        # and update_connections gets the surface it pokes
        return SimpleNamespace(
            is_authenticated=lambda: True,
            is_active=lambda: True,
            set_keepalive=lambda i: None,
        )

    monkeypatch.setattr(ssh, "connection_worker", worker)
    cluster = ssh.Cluster(
        [("h1", "first.example"), ("h1", "second.example")],
        defaults={"ssh_config": ""},
    )
    try:
        assert calls == [("h1", "first.example")]
        assert cluster.host_specs == {"h1": "first.example"}
    finally:
        cluster.close_connections()


def test_rsa_known_hosts_entry_widens_to_sha2_hostkey_algorithms(tmp_path):
    # Contract: an ssh-rsa known_hosts line must not narrow the advertised
    # host-key algorithms to ["ssh-rsa"] alone - modern sshd no longer
    # offers SHA-1 host signatures (OpenSSH 8.8+) and paramiko's default
    # list omits it, so negotiation would die with an empty intersection
    # before verification ran.
    from radssh import known_hosts

    kh = tmp_path / "known_hosts"
    rsa = paramiko.RSAKey.generate(2048)
    kh.write_text(f"rsa-box.example.com {rsa.get_name()} {rsa.get_base64()}\n")
    entries = list(known_hosts.KnownHosts(str(kh)).matching_keys("rsa-box.example.com"))
    algos = ssh.hostkey_algorithms_from(entries)
    assert algos == ["rsa-sha2-512", "rsa-sha2-256", "ssh-rsa"]
    assert set(paramiko.Transport._preferred_keys) & set(algos)


def test_a_non_rsa_hostkey_entry_advertises_its_own_name(tmp_path):
    # The widening contract's other half: only ssh-rsa expands to
    # RSA_HOSTKEY_ALGORITHMS. An rsa-only test cannot see a condition
    # forced always-true - for rsa input both paths print the RSA list -
    # so a non-rsa entry is what pins the branch. (Caught by mutmut:
    # `if name == "ssh-rsa" or True` survived the whole suite.)
    from radssh import known_hosts

    kh = tmp_path / "known_hosts"
    ecdsa = paramiko.ECDSAKey.generate()
    kh.write_text(f"ec-box.example.com {ecdsa.get_name()} {ecdsa.get_base64()}\n")
    entries = list(known_hosts.KnownHosts(str(kh)).matching_keys("ec-box.example.com"))
    assert ssh.hostkey_algorithms_from(entries) == ["ecdsa-sha2-nistp256"]


def test_split_host_port_parses_tunnel_targets():
    # tunnel targets carry their port: host:2200 must not be dialed on
    # port 22
    assert ssh.split_host_port("web1") == ("web1", 22)
    assert ssh.split_host_port("web1:2200") == ("web1", 2200)
    assert ssh.split_host_port("2001:db8::1") == ("2001:db8::1", 22)  # bare IPv6
    assert ssh.split_host_port(":22") == (":22", 22)  # empty host: no split


def test_tunnel_connections_dials_the_target_port(monkeypatch):
    # the direct-tcpip destination tuple must carry the parsed port, not
    # (host, 22) twice. The jump is a real Transport with a recording
    # open_channel; the derived cluster's connection jobs fail fast on
    # the fake channel objects (verified: Transport+start_client raises
    # immediately), so nothing here can hang.
    import socket as socket_mod

    opened = []
    jump = paramiko.Transport(socket_mod.socket())
    monkeypatch.setattr(
        jump,
        "open_channel",
        lambda kind, dest, origin: opened.append((kind, dest, origin)) or object(),
    )
    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    cluster.connections["bast"] = jump
    derived = None
    try:
        derived = cluster.tunnel_connections(["web1:2200", "web2"], jumpbox="bast")
        assert derived is not None
        assert [dest for _kind, dest, _origin in opened] == [("web1", 2200), ("web2", 22)]
        # labels keep the original spec so both stay addressable
        assert set(derived.host_specs) == {"web1:2200", "web2"}
    finally:
        if derived is not None:
            derived.close_connections()
        cluster.close_connections()
        jump.close()


def test_filter_tty_attrs_strips_csi_and_osc_sequences():
    # not just SGR colors: cursor moves, erasure, and window-title
    # escapes must not survive into the tagged log lines
    raw = b"\x1b[2J\x1b[H\x1b]0;my title\x07plain\x1b[0;1;31mred\x1b[0m"
    assert ssh.filter_tty_attrs(raw) == b"plainred"
    # ST-terminated OSC form too
    assert ssh.filter_tty_attrs(b"\x1b]0;t\x1b\\x") == b"x"


def test_prep_command_substitutes_digit_bearing_user_vars():
    # prep_command scanned %[a-zA-Z_]+% - no digits - while *vars happily
    # accepted %host1%. The name never matched, so the literal %host1%
    # was sent to the remote host. The class is shared with *vars now.
    from radssh.console import RadSSHConsole, monochrome

    cluster = ssh.Cluster(
        [], console=RadSSHConsole(formatter=monochrome), defaults={"ssh_config": ""}
    )
    try:
        cluster.connections = {"node1": object()}
        cluster.user_vars["%host1%"] = "alpha"
        assert cluster.prep_command("echo %host1%", "node1") == "echo alpha"
    finally:
        cluster.close_connections()


# --- mutation-audit survivors: connection_worker --------------------------
# 184 survivors: 183 killed by the tests below, 1 equivalent -
# check_host_key = None for False, consumed by truthiness only (and one
# predicted equivalent, split(None) for split(","), turned out killable:
# the default constant has no whitespace, but the config-present claim
# still caught it).


class _WorkerTransport:
    """Plain recording transport for connection_worker's tunnel/direct paths."""

    def __init__(self, sock=None):
        self.sock = sock
        self.name = None
        self._log = "unset"
        self.closed = False
        self.started = False

    def set_log_channel(self, name):
        self._log = name

    def get_log_channel(self):
        return self._log

    def is_active(self):
        return True  # no handshake: start_client stays untested here

    def close(self):
        self.closed = True

    def getpeername(self):
        return ("203.0.113.9", 22)


class _KH:
    """known_hosts stand-in: records lookups, returns canned entries."""

    def __init__(self, entries=(), boom=None):
        self.entries = list(entries)
        self.boom = boom
        self.lookups = []

    def matching_keys(self, name, port):
        if self.boom is not None:
            raise self.boom
        self.lookups.append((name, port))
        return list(self.entries)


def _worker_env(monkeypatch, config=None, verify=None, kh=None):
    """Patch every boundary connection_worker touches; return its recorders.

    verify: list recording verify_transport_key args (None => succeed).
    kh: the object both known_hosts loads return (default: empty _KH).
    """
    records = {
        "transport": [],
        "verify": [],
        "authenticate": [],
        "loads": [],
        "create": [],
        "run_local": [],
        "limit": [],
    }
    kh = kh if kh is not None else _KH()

    class T(_WorkerTransport):
        def __init__(self, sock):
            super().__init__(sock)
            records["transport"].append(self)

    def fake_verify(*args):
        records["verify"].append(args)
        if verify:
            raise verify

    def fake_load(name):
        records["loads"].append(name)
        return kh

    def fake_create(addr, timeout=None):
        records["create"].append((addr, timeout))
        return object()

    monkeypatch.setattr(ssh.paramiko, "Transport", T)
    monkeypatch.setattr(ssh.known_hosts, "verify_transport_key", fake_verify)
    monkeypatch.setattr(ssh.known_hosts, "load", fake_load)
    monkeypatch.setattr(ssh.socket, "create_connection", fake_create)
    monkeypatch.setattr(ssh, "run_local_command", lambda *a: records["run_local"].append(a))
    monkeypatch.setattr(ssh, "limit_transport_algorithms", lambda *a: records["limit"].append(a))
    auth = SimpleNamespace(
        default_user="tester",
        authenticate=lambda t, cfg: records["authenticate"].append((t, cfg)),
    )
    return records, auth, kh


def test_connection_worker_tunnel_defaults_pin_peer_channel_and_wiring(monkeypatch):
    # Tunnel branch with nothing configured: the label IS the peer, the
    # default known_hosts files are the ones read, verification and
    # authenticate receive the exact tuple, and the empty known_hosts
    # falls back to the documented default host-key algorithms
    records, auth, kh = _worker_env(monkeypatch)
    config: dict = {}
    t = ssh.connection_worker("cw-tunnel", _JumpChan(), auth, sshconfig=config)
    assert t.name == "cw-tunnel"
    assert ssh.peer_address(t) == ("cw-tunnel", 22)
    assert t._log == "radssh.paramiko.transport.cw-tunnel"
    assert records["loads"] == ["/etc/ssh/ssh_known_hosts", "~/.ssh/known_hosts"]
    assert kh.lookups == [("cw-tunnel", 22), ("cw-tunnel", 22)]
    assert len(records["verify"]) == 1
    transport, verify_host, port, passed = records["verify"][0]
    assert transport is t and verify_host == "cw-tunnel" and port == 22
    assert passed is config
    assert t._preferred_keys == ssh.DEFAULT_HOSTKEY_ALGORITHMS.split(",")
    assert records["authenticate"] == [(t, config)]


def test_connection_worker_tunnel_configured_names_reach_verification(monkeypatch):
    # Every configured name flows through: hostname for the peer, the
    # known_hosts files as given, hostkeyalias as the verified name, and
    # the configured port on every lookup
    records, auth, kh = _worker_env(monkeypatch)
    config = {
        "hostname": "alias.example.org",
        "hostkeyalias": "pin.example.org",
        "port": "2222",
        "globalknownhostsfile": "/tmp/glob-kh",
        "userknownhostsfile": "/tmp/user-kh",
    }
    t = ssh.connection_worker("cw-tun2", _JumpChan(), auth, sshconfig=config)
    assert ssh.peer_address(t) == ("alias.example.org", 2222)
    assert records["loads"] == ["/tmp/glob-kh", "/tmp/user-kh"]
    assert kh.lookups == [("pin.example.org", 2222), ("pin.example.org", 2222)]
    assert records["verify"][0][1:3] == ("pin.example.org", 2222)
    assert records["authenticate"] == [(t, config)]


def test_connection_worker_transport_reuse_skips_host_key_verification(monkeypatch):
    # An established Transport is reused as-is: no verification pass may
    # run (a flip of check_host_key re-verifies an already-trusted session
    # against files this caller never configured)
    monkeypatch.setattr(
        ssh.known_hosts,
        "verify_transport_key",
        lambda *a: (_ for _ in ()).throw(AssertionError("reused transport re-verified")),
    )
    records = {"authenticate": []}
    auth = SimpleNamespace(
        default_user="tester",
        authenticate=lambda t, cfg: records["authenticate"].append((t, cfg)),
    )
    existing = _FakeTransport()
    # the fake never ran Transport.__init__: stub the log-channel surface
    existing.set_log_channel = lambda name: None
    existing.get_log_channel = lambda: "cw-reuse-chan"
    config: dict = {}
    t = ssh.connection_worker("cw-reuse", existing, auth, sshconfig=config)
    assert t is existing
    assert records["authenticate"] == [(existing, config)]


def test_connection_worker_hostkeyalgorithms_orders_the_empty_known_hosts_fallback(monkeypatch):
    # With no known_hosts entries the advertised order comes from
    # HostKeyAlgorithms, comma-split exactly as configured
    records, auth, _kh = _worker_env(monkeypatch)
    config = {"hostkeyalgorithms": "ssh-ed25519,ecdsa-sha2-nistp256,ssh-rsa"}
    t = ssh.connection_worker("cw-hka", _JumpChan(), auth, sshconfig=config)
    assert t._preferred_keys == ["ssh-ed25519", "ecdsa-sha2-nistp256", "ssh-rsa"]


def test_connection_worker_known_entries_drive_the_advertised_key_algorithms(monkeypatch):
    # When known_hosts HAS entries, their key types - not the config
    # fallback - decide what the transport advertises, fed through
    # hostkey_algorithms_from as the entries themselves
    records, auth, kh = _worker_env(monkeypatch)
    entry = SimpleNamespace(key=SimpleNamespace(get_name=lambda: "ssh-rsa"))
    kh.entries = [entry]
    pinned = ["rsa-sha2-512"]
    seen = []
    monkeypatch.setattr(ssh, "hostkey_algorithms_from", lambda keys: seen.append(keys) or pinned)
    t = ssh.connection_worker("cw-pinned", _JumpChan(), auth, sshconfig={})
    # both known_hosts files return the entry: sys and user contribute alike
    assert seen == [[entry, entry]]
    assert t._preferred_keys == pinned


def test_connection_worker_direct_dial_wires_timeout_localcommand_and_algorithms(
    monkeypatch, caplog
):
    # The str-host dial, phase one: hostname key drives the socket address,
    # ConnectTimeout "5" arrives as a float (and logs nothing), the local
    # command helper gets the full context, and all three algorithm families
    # are wired to their transport attributes with their exact literals
    records, auth, _kh = _worker_env(monkeypatch)
    config = {"hostname": "alias.example.org", "connecttimeout": "5"}
    t = ssh.connection_worker("cw-dial", "192.0.2.5", auth, sshconfig=config)
    assert records["create"] == [(("alias.example.org", 22), 5.0)]
    assert records["run_local"] == [("192.0.2.5", "alias.example.org", "22", "tester", config)]
    assert records["limit"] == [
        (config, t, "ciphers", "_preferred_ciphers", "Ciphers", "cipher"),
        (config, t, "kexalgorithms", "_preferred_kex", "KexAlgorithms", "KexAlgorithm"),
        (config, t, "macs", "_preferred_macs", "MACs", "MAC"),
    ]
    assert t.name == "cw-dial"
    assert not any("Invalid ConnectTimeout" in r.getMessage() for r in caplog.records)

    # phase two: garbage ConnectTimeout warns with the value and dials with no timeout
    caplog.clear()
    records2, auth2, _kh2 = _worker_env(monkeypatch)
    ssh.connection_worker("cw-dial2", "192.0.2.5", auth2, sshconfig={"connecttimeout": "bogus"})
    assert records2["create"] == [(("192.0.2.5", 22), None)]
    assert any(
        r.name == "radssh"
        and r.getMessage().startswith(
            'Invalid ConnectTimeout value "bogus" ignored: could not convert string to float'
        )
        for r in caplog.records
    )


def test_connection_worker_empty_conn_falls_back_to_the_stringified_label(monkeypatch):
    # An ipaddress-shaped label with no conn (the shape ip.lookup hands
    # over, upstream issue #53) must dial as its string form, not fall
    # into the sock-like branch
    records, auth, _kh = _worker_env(monkeypatch)
    import ipaddress

    label = ipaddress.ip_address("192.0.2.7")
    t = ssh.connection_worker(label, None, auth, sshconfig={})
    assert records["create"] == [(("192.0.2.7", 22), None)]
    assert t.name == "192.0.2.7"


def test_connection_worker_proxycommand_dials_the_proxy_not_the_host(monkeypatch, caplog):
    # ProxyCommand config: the proxy command is built from the value, the
    # direct dial never happens, and the info line names both halves on
    # the radssh logger
    records, auth, _kh = _worker_env(monkeypatch)
    caplog.set_level(logging.INFO, logger="radssh")  # the info line is below caplog's default
    proxies = []
    monkeypatch.setattr(ssh.paramiko, "ProxyCommand", lambda p: proxies.append(p) or "PROXY-SOCK")

    def boom(*a, **k):
        raise AssertionError("direct dial happened with ProxyCommand configured")

    monkeypatch.setattr(ssh.socket, "create_connection", boom)
    config = {"proxycommand": "ssh -W %h:%p jump.example.org"}
    ssh.connection_worker("cw-proxy", "192.0.2.5", auth, sshconfig=config)
    assert proxies == ["ssh -W %h:%p jump.example.org"]
    assert records["transport"][0].sock == "PROXY-SOCK"
    assert any(
        r.name == "radssh"
        and r.getMessage()
        == 'Connecting to 192.0.2.5 via ProxyCommand "ssh -W %h:%p jump.example.org"'
        for r in caplog.records
    )


def test_connection_worker_loglevel_defaults_warns_on_garbage_and_honors_digits(
    monkeypatch, caplog
):
    # Three phases on three fresh labels (the channel logger is process-global):
    # absent loglevel resolves the INFO default onto THE CHANNEL's logger
    # (asserted via the setLevel call target - result-state reads leak
    # across mutmut's baseline/mutant runs in one interpreter), garbage
    # warns by name with the value, and a digit string lands as that level
    caplog.set_level(logging.WARNING, logger="radssh")  # normalize earlier tests' levels
    set_levels = []
    real_set_level = logging.Logger.setLevel
    monkeypatch.setattr(
        logging.Logger,
        "setLevel",
        lambda self, level: set_levels.append((self.name, level)) or real_set_level(self, level),
    )
    _records, auth, _kh = _worker_env(monkeypatch)
    ssh.connection_worker("cw-log-a", _JumpChan(), auth, sshconfig={})
    assert not any("Unknown LogLevel" in r.getMessage() for r in caplog.records)
    assert (
        "radssh.paramiko.transport.cw-log-a",
        logging.INFO,
    ) in set_levels

    caplog.clear()
    _records2, auth2, _kh2 = _worker_env(monkeypatch)
    ssh.connection_worker("cw-log-b", _JumpChan(), auth2, sshconfig={"loglevel": "banana"})
    assert any(
        r.name == "radssh" and r.getMessage() == "Unknown LogLevel (banana) for cw-log-b"
        for r in caplog.records
    )

    caplog.clear()
    _records3, auth3, _kh3 = _worker_env(monkeypatch)
    ssh.connection_worker("cw-log-c", _JumpChan(), auth3, sshconfig={"loglevel": "10"})
    assert not any("Unknown LogLevel" in r.getMessage() for r in caplog.records)
    assert logging.getLogger("radssh.paramiko.transport.cw-log-c").level == 10


def test_connection_worker_failure_paths_close_log_and_reraise(monkeypatch, caplog):
    # Both arms of the handler: a host-key refusal logs on
    # radssh.connection naming host and reason, anything else logs as a
    # handshake failure with the repr - and both close the transport and
    # re-raise so the dispatcher records the cause
    from radssh.known_hosts import HostKeyError

    records, auth, _kh = _worker_env(monkeypatch, verify=HostKeyError("denied"))
    with pytest.raises(HostKeyError):
        ssh.connection_worker("cw-fail", _JumpChan(), auth, sshconfig={})
    assert records["transport"][0].closed
    assert any(
        r.name == "radssh.connection"
        and r.getMessage() == "Host key verification failed for cw-fail: denied"
        for r in caplog.records
    )

    caplog.clear()
    boom_kh = _KH(boom=RuntimeError("kaboom"))
    records2, auth2, _kh2 = _worker_env(monkeypatch, kh=boom_kh)
    with pytest.raises(RuntimeError):
        ssh.connection_worker("cw-boom", _JumpChan(), auth2, sshconfig={})
    assert records2["transport"][0].closed
    assert any(
        r.name == "radssh.connection"
        and r.getMessage().startswith("SSH handshake with cw-boom failed: RuntimeError")
        for r in caplog.records
    )
