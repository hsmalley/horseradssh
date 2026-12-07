"""Regression tests for radssh.ssh: prompt read and Cluster construction.

The defects these cover only surfaced on a slow host (prompt-read timeout),
an interrupt during connection setup, or an API caller supplying partial or
no settings — paths the interactive shell never takes.
"""

import hashlib
import logging
import os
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


def test_limit_transport_algorithms_keeps_supported_entries(caplog):
    # The preference tuple starts OUTSIDE the config's answer: the original
    # oracle initialized it to the tuple it then asserted, so "limited to
    # config" and "left untouched" were the same passing test.
    transport = SimpleNamespace(_preferred_ciphers=("aes256-ctr", "unpreferred-cipher"))
    arguments = (transport, "ciphers", "_preferred_ciphers", "Ciphers", "cipher")
    # an absent setting must not touch the transport's preferences
    ssh.limit_transport_algorithms({}, *arguments)
    assert transport._preferred_ciphers == ("aes256-ctr", "unpreferred-cipher")
    # ...and the config's answer replaces them: only entries Paramiko
    # supports (the transport's own tuple) that the config names survive,
    # in config order — a result no "left untouched" can produce
    caplog.set_level(logging.DEBUG, logger="radssh")
    ssh.limit_transport_algorithms(
        {"ciphers": "unpreferred-cipher,unsupported-cipher,aes256-ctr"}, *arguments
    )
    assert transport._preferred_ciphers == ("unpreferred-cipher", "aes256-ctr")
    messages = [r.getMessage() for r in caplog.records]
    assert "Limit Ciphers to unpreferred-cipher,unsupported-cipher,aes256-ctr" in messages
    assert "Ignoring cipher unsupported-cipher (not supported by Paramiko)" in messages
    assert "Setting Paramiko _preferred_ciphers to ('unpreferred-cipher', 'aes256-ctr')" in messages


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


class _LiveSession:
    """A live non-paramiko session: the mitogen back end's shape."""

    def is_active(self):
        return True

    def is_authenticated(self):
        return True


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


def test_exec_command_byte_quota_counts_stderr_too():
    # Pre-fix: only len(stdout) counted while docs/reference/config-settings.md
    # promises the cap bounds stdout AND stderr - a stderr-only flood grew the
    # buffer past quota.bytes with no marker (the exact runaway the cap exists
    # to prevent)
    ssh.user_abort.clear()
    channel = _FakeChannel(stderr_script=[b"e" * 100])
    quota = ssh.Quota({"quota.bytes": 10})

    result = ssh.exec_command("node1", _FakeTransport(channel), "yes", quota, None)

    assert result.status == "*** Byte Limit (10) Reached ***"
    assert result.return_code is None  # killed by quota, not by the command


def test_exec_command_line_quota_counts_stderr_lines_too():
    # Same documented contract for quota.lines ("Abort after this many lines
    # of output"): an stderr-only line flood must trip the cap
    ssh.user_abort.clear()
    channel = _FakeChannel(stderr_script=[b"a\nb\nc\n"])
    quota = ssh.Quota({"quota.lines": 2})

    result = ssh.exec_command("node1", _FakeTransport(channel), "yes", quota, None)

    assert result.status == "*** Line Limit (2) Reached ***"
    assert result.return_code is None  # killed by quota, not by the command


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
        # A bad byte cap falls back to the shipped default, not to 0:
        # a typo must not silently disable the memory bound
        assert cluster.quota.byte_limit == 4194304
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


def test_enable_skips_a_host_whose_peer_address_cannot_be_read():
    # History: one unreadable peer address must not abort *enable or take
    # its neighbors down - the host simply never matches the network
    # pattern (the except-pass in enable's IP branch)
    import queue as queue_mod

    cluster = ssh.Cluster.__new__(ssh.Cluster)
    cluster.connections = {
        "good.test": SimpleNamespace(radssh_peer=("203.0.113.5", 22)),
        "bad.test": SimpleNamespace(),
    }
    cluster.console = SimpleNamespace(q=queue_mod.Queue())
    cluster.disabled = set()
    cluster.enable("203.0.113.0/24")
    assert cluster.disabled == {"bad.test"}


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


def test_cluster_sftp_routes_each_session_type_to_its_transfer_path(monkeypatch):
    # Purpose: file transfer crosses back ends. A live paramiko transport
    # transfers in place; a live session without SFTP (the mitogen back
    # end) dials paramiko per host - paramiko stays the transfer floor
    # regardless of transport_backend - and a parked failure stays
    # silently skipped. History: the isinstance check skipped every
    # non-paramiko session with no message, so *sftp/*push on a mitogen
    # cluster moved zero files and said nothing.
    live = _FakeTransport()
    dials = []
    session = _LiveSession()
    transfers = []
    closes = []

    def dial(host, conn, auth, sshconfig):
        dials.append((host, conn))
        return session

    monkeypatch.setattr(ssh, "connection_worker", dial)

    def transfer(host, t, src, dst, attrs):
        transfers.append((host, t))
        return ssh.CommandResult(
            command=src, return_code=0, status="*** Complete ***", stdout=b"", stderr=b""
        )

    monkeypatch.setattr(ssh, "sftp_thread", transfer)
    monkeypatch.setattr(ssh, "close_connection", closes.append)

    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    cluster.connections = {
        "alpha.test": live,
        "beta.test": _LiveSession(),
        "gamma.test": Exception("Failed to connect/Ctrl-C"),
    }
    cluster.host_specs = {
        "alpha.test": "192.0.2.10",
        "beta.test": "192.0.2.11",
        "gamma.test": "192.0.2.12",
    }

    result = cluster.sftp("/tmp/src", "/tmp/dst")

    # Only the non-paramiko session dialed, with its original spec
    assert dials == [("beta.test", "192.0.2.11")]
    by_host = dict(transfers)
    assert set(by_host) == {"alpha.test", "beta.test"}  # gamma skipped, not attempted
    assert by_host["alpha.test"] is live  # the live transport transferred in place
    assert by_host["beta.test"] is session
    assert closes == [session]  # the one-shot dial closed after the put
    assert sorted(result) == ["alpha.test", "beta.test"]


def test_a_failed_transfer_dial_reports_instead_of_silencing_the_host(monkeypatch):
    # Purpose: the dial is a full connect, and its failure becomes this
    # host's job failure - shown by sftp's existing EXCEPTION path - not a
    # silent skip. With nothing dialed, there is nothing to close.
    def boom(host, conn, auth, sshconfig):
        raise OSError("connection refused")

    closes = []
    monkeypatch.setattr(ssh, "connection_worker", boom)
    monkeypatch.setattr(ssh, "close_connection", closes.append)

    with pytest.raises(OSError, match="connection refused"):
        ssh.sftp_dial_thread("huey.test", "192.0.2.10", None, {}, "/tmp/src")
    assert closes == []


def test_sftp_thread_reports_bytes():
    # sftp_thread returns str in a bytes field: the str crashes
    # log_result (_tagged_lines splits on b"\n") and every output-scanning
    # *command after a routine *sftp.
    result = _sftp_result()
    assert isinstance(result.stdout, bytes)
    assert isinstance(result.stderr, bytes)
    assert result.stdout == b"Transferred 4096 bytes"


def test_command_result_rejects_str_output_fields():
    # The type contract has an interpreter now - a producer that
    # formats a str fails at construction, naming the field, instead of
    # surfacing as a TypeError in a consumer.
    with pytest.raises(TypeError, match="CommandResult.stdout must be bytes"):
        ssh.CommandResult(command="x", return_code=0, status="s", stdout="text", stderr=b"")
    with pytest.raises(TypeError, match="CommandResult.stderr must be bytes"):
        ssh.CommandResult(command="x", return_code=0, status="s", stdout=b"", stderr="")
    ok = ssh.CommandResult(command="x", return_code=0, status="s", stdout=b"", stderr=b"")
    assert ok.stdout == b""


def test_sftp_shaped_last_result_survives_log_result(tmp_path):
    # The sftp-shaped result end to end: transfer a file, then log - the API
    # path docs/how-to/script-with-the-api.md walks.
    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    cluster.last_result = {"alpha": SimpleNamespace(result=_sftp_result())}
    cluster.log_result(str(tmp_path))
    assert b"Transferred 4096 bytes" in (tmp_path / "out.log").read_bytes()


def test_star_grep_scans_an_sftp_shaped_result(capsys):
    # The other consumer of an sftp-shaped result: *grep splits stdout on b"\n".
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
    # Consumers: %ip% substitution and *enable's IP globbing read the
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
    # the FIRST transport stayed - now one job, first spec wins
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


def test_prep_command_prompts_for_a_missing_user_var(monkeypatch):
    # The %var% prompt goes through console.user_input (holding the console
    # mutex), so it cannot interleave with console output
    from radssh.console import RadSSHConsole, monochrome

    monkeypatch.setattr("builtins.input", lambda _prompt: "typed")
    cluster = ssh.Cluster(
        [], console=RadSSHConsole(formatter=monochrome), defaults={"ssh_config": ""}
    )
    try:
        cluster.connections = {"node1": object()}
        assert cluster.prep_command("echo %host1%", "node1") == "echo typed"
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


def test_connection_worker_closes_the_transport_when_authentication_raises(monkeypatch):
    # Pre-fix: only the handshake/host-key phase was guarded, so anything
    # auth raised (socket reset mid-auth, TimeoutError, Ctrl-C) propagated
    # with t still open - a leaked socket + transport thread per host,
    # unreachable from cluster.connections for close_connections() to reap
    records, auth, _ = _worker_env(monkeypatch)

    def boom(t, cfg):
        raise RuntimeError("auth exploded")

    auth.authenticate = boom
    with pytest.raises(RuntimeError):
        ssh.connection_worker("cw-auth", "192.0.2.7", auth, sshconfig={})
    (t,) = records["transport"]
    assert t.closed


@pytest.mark.parametrize(
    "configured, expected_timeout",
    [("0", None), ("0.0", None), ("5", 5.0), ("garbage", None), (None, None)],
)
def test_connection_worker_resolves_connecttimeout(monkeypatch, configured, expected_timeout):
    # Pre-fix: "0" reached create_connection(timeout=0.0) - a NON-blocking
    # connect that fails every non-loopback dial, while OpenSSH reads
    # ConnectTimeout 0 as "no timeout". Garbage keeps the warn-and-None
    # fallback
    records, auth, _ = _worker_env(monkeypatch)
    config = {"connecttimeout": configured} if configured is not None else {}
    ssh.connection_worker("cw-to", "192.0.2.8", auth, sshconfig=config)
    assert records["create"] == [(("192.0.2.8", 22), expected_timeout)]


def test_tagged_lines_keep_leading_indentation():
    # Pre-fix: data.strip() ate the first line's leading indentation in the
    # merged out.log/err.log while the per-host logs kept raw bytes
    out = ssh.Cluster._tagged_lines("h1", b"  indented\nnext\n", "utf-8")
    assert out == [b"[h1]  indented\n", b"[h1]next\n"]


def test_close_connections_leaves_borrowed_transports_open(monkeypatch):
    # multiplex() hands the parent's live Transports to a derived Cluster.
    # Pre-fix: closing the derived cluster closed the parent's sessions
    # with it. A Transport passed IN is borrowed; the giver closes
    class _Owned(paramiko.Transport):
        active = True  # paramiko's repr reads it

        def __init__(self):
            threading.Thread.__init__(self)
            self.closed = False
            self._channels = {}
            self.remote_version = "SSH-2.0-OpenSSH"

        def is_authenticated(self):
            return True

        def is_active(self):
            return True

        def getpeername(self):
            return ("192.0.2.9", 22)

        def set_keepalive(self, interval, callback=None):
            pass

        def close(self):
            self.closed = True

    t = _Owned()
    monkeypatch.setattr(ssh, "connection_worker", lambda host, conn, auth, sshconfig: conn)
    derived = ssh.Cluster([("h1", t)])
    derived.close_connections()
    assert not t.closed  # the giver's session survives the borrower
    ssh.close_connection(t)  # the owner's close still works
    assert t.closed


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


# --- mutation-audit survivors: Cluster.__init__/update_connections/run_command ---
# 331 survivors triaged here. Equivalents (key always present or guarded
# falsy, so the mutation is never observable): the log_out/log_err/max_threads/
# keepalive/force_tty get-DEFAULTS (load_default_settings always supplies the
# key), defaults/mux = None into their own is-None guards, chunk_delay = None
# (Chunker sleeps only on truthy delay), the config-file encoding spellings
# ("utf-8"/"UTF-8"/absent all decode the same content), parse_int's dropped
# default (only shows up on garbage where the warning text carries it - and
# that path IS asserted), interrupt window boundaries at exactly 2.0/2-3s,
# and poll_failures' progress-reset (identical sequence under always-failing
# polls; the mixed-progress phase kills it).


class _WorkerRecorder:
    """Stands in for connection_worker: instant, threaded, recorded."""

    def __init__(self):
        self.calls = []
        self.sentinel = object()

    def __call__(self, label, conn, auth, config):
        self.calls.append((label, conn, auth, config))
        return self.sentinel


class _RecConsole:
    """Console double: records everything, real queue for stream identity."""

    def __init__(self):
        from queue import Queue

        self.q = Queue()
        self.progresses = []
        self.statuses = []
        self.messages = []
        self.joins = []
        self.replays = []
        self.quietmode = False

    def progress(self, s):
        self.progresses.append(s)

    def status(self, message):
        self.statuses.append(message)

    def message(self, message, label="CONSOLE"):
        self.messages.append((label, str(message)))
        self.q.put(((label, True), str(message)))

    def join(self, clear_history=False):
        self.joins.append(clear_history)

    def replay_recent(self, host):
        self.replays.append(host)


class _FakeClusterDispatcher:
    """Scripted dispatcher: submit records without running; async_results
    replays a script of yields and raises, one entry per call."""

    def __init__(self, events, threadpool_size=1):
        from queue import Queue

        self.events = list(events)
        self.threadpool_size = threadpool_size
        self.outQ = Queue()
        self.submits = []
        self.polls = []
        self._pid = 0

    def submit(self, fn, *args):
        self.submits.append((fn, args))
        self._pid += 1
        return self._pid

    def async_results(self, *args):
        self.polls.append(args)
        if not self.events:
            raise AssertionError("async_results called with an empty script")
        event = self.events.pop(0)
        if isinstance(event, BaseException):
            raise event
        yield from event

    def terminate(self):
        pass


def _summary(result, start=1.0, end=1.5):
    from types import SimpleNamespace as NS

    return NS(result=result, start_time=start, end_time=end, completed=True)


def _auth_transport(**over):
    state = {"keepalive": None, "authenticated": True, "active": True, "boom": False}
    state.update(over)

    def is_authenticated():
        if state["boom"]:
            raise RuntimeError("probe exploded")
        return state["authenticated"]

    return SimpleNamespace(
        is_authenticated=is_authenticated,
        is_active=lambda: state["active"],
        set_keepalive=lambda n: state.__setitem__("keepalive", n),
        remote_version=state.get("remote_version", "SSH-2.0-OpenSSH_9.9"),
        _keepalive_state=state,
    )


def test_cluster_init_fills_defaults_uuid_threads_and_console(monkeypatch, tmp_path, caplog):
    # One pass over the quiet-fill claims: log names stripped, the fresh
    # console starts quiet, the thread floor is 1 (and the Dispatcher gets
    # the computed size, not its own default), %uuid% substitutes the real
    # uuid, and log_result on a cluster with no results no-ops instead of
    # walking the "" the mutation leaves behind
    worker = _WorkerRecorder()
    monkeypatch.setattr(ssh, "connection_worker", worker)
    caplog.set_level(logging.INFO, logger="radssh")
    cluster = ssh.Cluster(
        [],
        defaults={
            "ssh_config": "",
            "log_out": "  logs/session.out  ",
            "log_err": "\terr.err\t",
        },
    )
    assert cluster.log_out == "logs/session.out"
    assert cluster.log_err == "err.err"
    assert cluster.console.quietmode is True
    assert cluster.dispatcher.threadpool_size == 1
    assert cluster.last_result is None
    cluster.log_result(str(tmp_path / "lg"))  # must not raise on the fresh None
    assert not list((tmp_path / "lg").glob("*")) if (tmp_path / "lg").exists() else True
    cluster.connections["h1"] = object()
    assert cluster.uuid is not None
    assert str(cluster.uuid) in cluster.prep_command("echo %uuid%", "h1")


def test_cluster_init_max_threads_wires_the_threadpool(monkeypatch):
    # max_threads=4 over six hosts must size the pool to 4: a renamed key
    # or a lost default falls back to 120 and min() picks the host count
    worker = _WorkerRecorder()
    monkeypatch.setattr(ssh, "connection_worker", worker)
    hosts = [(f"h{i}", f"192.0.2.{i + 1}") for i in range(6)]
    cluster = ssh.Cluster(hosts, defaults={"ssh_config": "", "max_threads": "4"})
    assert cluster.dispatcher.threadpool_size == 4
    assert len(worker.calls) == 6


def test_cluster_init_garbage_max_threads_warns_and_falls_back(monkeypatch):
    # A non-numeric max_threads warns through warnings.warn with the key,
    # the value, and THE DEFAULT it fell back to - all three carried in one
    # message
    monkeypatch.setattr(ssh, "connection_worker", _WorkerRecorder())
    hosts = [(f"h{i}", f"192.0.2.{i + 1}") for i in range(3)]
    with pytest.warns(RuntimeWarning) as records:
        ssh.Cluster(hosts, defaults={"ssh_config": "", "max_threads": "many"})
    assert any(
        'Invalid numeric setting "max_threads"' in str(w.message)
        and "'many'" in str(w.message)
        and "using 120" in str(w.message)
        for w in records
    )


def test_cluster_init_queue_is_sized_per_host(monkeypatch):
    # new_console_queue floors at 300 and adds 4 slots per host: past the
    # floor the constructor's host count is observable in the queue capacity
    monkeypatch.setattr(ssh, "connection_worker", _WorkerRecorder())
    hosts = [(f"h{i}", f"192.0.2.{i % 250}.{i % 250 + 1}") for i in range(76)]
    cluster = ssh.Cluster(hosts, defaults={"ssh_config": ""})
    assert cluster.console.q.maxsize == 304
    assert cluster.dispatcher.threadpool_size == 76


def test_cluster_init_ssh_config_loading_and_failure_warnings(tmp_path, caplog):
    # The load line names the configured path; an unopenable file (a
    # directory) degrades to a warning naming path and reason instead of
    # raising out of the constructor
    caplog.set_level(logging.INFO, logger="radssh")
    good = tmp_path / "ssh_config"
    good.write_text("Host *\n    ServerAliveInterval 30\n")
    ssh.Cluster([], defaults={"ssh_config": str(good)})
    assert any(
        r.name == "radssh" and r.getMessage() == f"Loading SSH Config file: {good}"
        for r in caplog.records
    )

    caplog.clear()
    ssh.Cluster([], defaults={"ssh_config": str(tmp_path)})  # a directory: IsADirectoryError
    assert any(
        r.name == "radssh"
        and r.getMessage().startswith(f"Unable to process user ssh_config file ({tmp_path}): ")
        and not r.getMessage().endswith(": None")
        for r in caplog.records
    )


def test_cluster_init_system_ssh_config_path_follows_the_platform(monkeypatch, tmp_path, caplog):
    # isdir("/etc/ssh") picks the platform path that gets opened - and an
    # unopenable system config warns instead of raising (open(None) from a
    # lost path string is an uncaught TypeError: the constructor must not
    # blow up either way)
    opened = []
    real_open = open

    def spy_open(name, *args, **kwargs):
        opened.append(name)
        return real_open(name, *args, **kwargs)

    monkeypatch.setattr("builtins.open", spy_open)
    caplog.set_level(logging.WARNING, logger="radssh")  # normalize earlier tests' levels
    cfg = tmp_path / "ssh_config"
    cfg.write_text("Host *\n")
    base = {"ssh_config": str(cfg)}  # truthy: the block that reads system config runs
    monkeypatch.setattr(ssh.os.path, "isdir", lambda p: p == "/etc/ssh")
    ssh.Cluster([], defaults=dict(base))
    assert "/etc/ssh/ssh_config" in opened
    assert "/etc/ssh_config" not in opened

    opened.clear()
    caplog.clear()
    monkeypatch.setattr(ssh.os.path, "isdir", lambda p: False)
    ssh.Cluster([], defaults=dict(base))  # must not raise
    assert "/etc/ssh_config" in opened
    assert any(
        r.name == "radssh"
        and r.getMessage().startswith(
            "Unable to process system ssh_config file (/etc/ssh_config): "
        )
        and not r.getMessage().endswith(": None")
        for r in caplog.records
    )


def test_cluster_init_duplicate_labels_submit_once_and_keep_walking(monkeypatch, caplog):
    # First-wins on duplicate labels with the warning on radssh.connection;
    # continue (not break) so a LATER host still submits, and the worker
    # receives get_ssh_config's dict for its own label/conn
    worker = _WorkerRecorder()
    monkeypatch.setattr(ssh, "connection_worker", worker)
    seen = []

    def fake_get(self, label, connection_spec=None):
        seen.append((label, connection_spec))
        return {"cfg": label}

    monkeypatch.setattr(ssh.Cluster, "get_ssh_config", fake_get)
    caplog.set_level(logging.WARNING, logger="radssh.connection")  # normalize levels
    hosts = [("dup", "192.0.2.1"), ("dup", "192.0.2.2"), ("after", "192.0.2.3")]
    cluster = ssh.Cluster(hosts, defaults={"ssh_config": ""})
    assert seen == [("dup", "192.0.2.1"), ("after", "192.0.2.3")]
    assert [(c[0], c[1], c[3]) for c in worker.calls] == [
        ("dup", "192.0.2.1", {"cfg": "dup"}),
        ("after", "192.0.2.3", {"cfg": "after"}),
    ]
    assert all(c[2] is cluster.auth for c in worker.calls)
    assert any(
        r.name == "radssh.connection"
        and r.getMessage() == "Duplicate host label dup - later entry ignored"
        for r in caplog.records
    )


def test_cluster_init_mux_submits_one_worker_per_variable(monkeypatch):
    # A mux entry fans the label out to label:idx sessions - each with the
    # label's connection, the cluster auth, and its config - while an
    # unlisted host submits normally (a lost mux default iterates None)
    worker = _WorkerRecorder()
    monkeypatch.setattr(ssh, "connection_worker", worker)
    hosts = [("h1", "192.0.2.1"), ("h2", "192.0.2.2")]
    cluster = ssh.Cluster(hosts, defaults={"ssh_config": ""}, mux={"h1": ["v0", "v1"]})
    labels = [c[0] for c in worker.calls]
    # mux mode submits ONLY the mux fan-out: an unlisted label connects
    # nowhere (and must not crash while discovering that)
    assert labels == ["h1:0", "h1:1"]
    # every arg of the mux submit, not just its label: connection and
    # config are dropped by two of the survivors
    assert [(c[1], c[3] is not None) for c in worker.calls] == [
        ("192.0.2.1", True),
        ("192.0.2.1", True),
    ]
    assert cluster.mux == {"h1:0": "v0", "h1:1": "v1"}
    assert set(cluster.host_specs) == {"h1", "h1:0", "h1:1", "h2"}
    assert all(c[2] is cluster.auth for c in worker.calls)


def test_update_connections_happy_path_timings_keepalive_and_status(monkeypatch, caplog):
    # The authenticated arm end to end: per-host timing arithmetic, the
    # keepalive value parsed from settings, the progress dot, the INFO line
    # on radssh.connection, async_results polled with its batch hint, and
    # the closing progress/status - plus garbage keepalive warning through
    # warnings.warn with its key

    cluster = ssh.Cluster([], defaults={"ssh_config": "", "keepalive": "30"})
    console = _RecConsole()
    cluster.console = console
    transport = _auth_transport()
    cluster.pending = {"p1": "h1"}
    disp = _FakeClusterDispatcher([[(("p1"), _summary(transport))]])
    cluster.dispatcher = disp
    caplog.set_level(logging.INFO, logger="radssh")
    cluster.update_connections()
    assert disp.polls == [(5,)]
    assert transport._keepalive_state["keepalive"] == 30
    assert cluster.connect_timings["h1"] == pytest.approx(0.5)
    assert cluster.connections["h1"] is transport
    assert "." in console.progresses
    assert console.progresses[0] == "."
    assert console.progresses[-1] == "\n"
    assert console.statuses[-1] == "Ready"
    assert any(
        r.name == "radssh.connection" and r.getMessage() == "Authenticated to h1"
        for r in caplog.records
    )

    # garbage keepalive: warns with the key and falls back to the default 0
    cluster2 = ssh.Cluster([], defaults={"ssh_config": "", "keepalive": "never"})
    cluster2.console = _RecConsole()
    transport2 = _auth_transport()
    cluster2.pending = {"p1": "h1"}
    cluster2.dispatcher = _FakeClusterDispatcher([[(("p1"), _summary(transport2))]])
    with pytest.warns(RuntimeWarning) as records:
        cluster2.update_connections()
    assert any('Invalid numeric setting "keepalive"' in str(w.message) for w in records)
    assert transport2._keepalive_state["keepalive"] == 0


def test_update_connections_stalled_poll_reports_and_retries(caplog):
    # One UnfinishedJobs round: the STALLED message carries the dispatcher's
    # text under its own label, and the loop retries to completion
    from radssh.dispatcher import UnfinishedJobs

    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    console = _RecConsole()
    cluster.console = console
    transport = _auth_transport()
    cluster.pending = {"p1": "h1"}
    cluster.dispatcher = _FakeClusterDispatcher(
        [UnfinishedJobs(2, 3), [(("p1"), _summary(transport))]]
    )
    cluster.update_connections()
    assert console.messages == [("STALLED", "Waiting on 2 of 3 results")]
    assert cluster.connections["h1"] is transport
    assert console.statuses[-1] == "Ready"


def test_update_connections_failure_arms_report_handshake_auth_and_connect(monkeypatch, caplog):
    # Three arms, three exact operator messages on radssh.connection and
    # three distinct progress marks: dead transport = handshake X,
    # live-but-unauthenticated = auth O, raising probe = connect X
    def run_arm(state_kwargs, expected_progress, expected_prefix):
        cluster = ssh.Cluster([], defaults={"ssh_config": ""})
        console = _RecConsole()
        cluster.console = console
        transport = _auth_transport(**state_kwargs)
        cluster.pending = {"p1": "h1"}
        cluster.dispatcher = _FakeClusterDispatcher([[(("p1"), _summary(transport))]])
        caplog.set_level(logging.WARNING, logger="radssh.connection")
        caplog.clear()
        cluster.update_connections()
        assert expected_progress in console.progresses
        assert any(
            r.name == "radssh.connection" and r.getMessage().startswith(expected_prefix)
            for r in caplog.records
        ), [r.getMessage() for r in caplog.records]
        # the message names the TRANSPORT, never a substituted None
        assert not any(r.getMessage().endswith(": None") for r in caplog.records)

    run_arm(
        {"authenticated": False, "active": False},
        "X",
        "Connection to h1 closed during SSH handshake",
    )
    run_arm(
        {"authenticated": False, "active": True},
        "O",
        "Failed to authenticate to h1:",
    )
    run_arm({"boom": True}, "X", "Failed to connect to h1:")


def test_update_connections_ctrl_c_abort_replaces_the_dispatcher(monkeypatch, caplog):
    # Ctrl-C mid-connect: every pending label becomes a failed connection,
    # the warning names the label, the blocked dispatcher is abandoned for a
    # fresh one with a real queue and the SAME pool size, and the closing
    # status still runs (a return-inside skips it)
    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    console = _RecConsole()
    cluster.console = console
    cluster.pending = {"p1": "h1", "p2": "h2"}
    old_disp = cluster.dispatcher
    built = []

    class _NewDisp:
        def __init__(self, outQ=None, threadpool_size=100):
            from queue import Queue

            self.outQ = outQ if isinstance(outQ, Queue) else outQ
            self.threadpool_size = threadpool_size
            built.append(self)

    monkeypatch.setattr(ssh, "Dispatcher", _NewDisp)
    from queue import (
        Queue as _Queue,
    )  # direct: isinstance against the fake's own queue is a tautology

    cluster.dispatcher = _FakeClusterDispatcher([KeyboardInterrupt()], threadpool_size=7)
    cluster.dispatcher.threadpool_size = 7
    caplog.set_level(logging.WARNING, logger="radssh.connection")
    cluster.update_connections()
    assert cluster.pending == {}
    assert isinstance(cluster.connections["h1"], Exception)
    assert isinstance(cluster.connections["h2"], Exception)
    assert len(built) == 1
    assert isinstance(built[0].outQ, _Queue)
    assert built[0].threadpool_size == 7
    assert cluster.dispatcher is not old_disp
    assert console.statuses[-1] == "Ready"
    assert any(
        r.name == "radssh.connection" and r.getMessage() == "Aborted connect to h1: Ctrl-C"
        for r in caplog.records
    )


def test_update_connections_force_tty_signon_flow(monkeypatch, tmp_path):
    # The force_tty arm: comma ids matched against remote_version, FORCE TTY
    # announced with host and version, pty geometry, semicolon signon sent
    # as newlines plus a trailing one, the 0.5s settle, the banner drained
    # to SIGNON, and the final newline prompt
    sleeps = []
    monkeypatch.setattr(ssh.time, "sleep", lambda s: sleeps.append(s))

    class _Tty:
        def __init__(self):
            self.names = []
            self.ptys = []
            self.invoked = 0
            self.sent = []
            self.readys = [True, False]
            self.recvs = []

        def set_name(self, name):
            self.names.append(name)

        def get_pty(self, width=None, height=None):
            self.ptys.append((width, height))

        def invoke_shell(self):
            self.invoked += 1

        def send(self, data):
            self.sent.append(data)

        def recv_ready(self):
            return self.readys.pop(0) if self.readys else False

        def recv(self, n):
            self.recvs.append(n)
            return b"BANNER-OK"

    tty = _Tty()
    transport = _auth_transport(remote_version="ios-xe-17.9")  # matches id "ios" only
    transport.open_session = lambda: tty
    cluster = ssh.Cluster(
        [],
        defaults={
            "ssh_config": "",
            "force_tty": "ios,cisco",
            "force_tty.signon": "root;enable 15",
        },
    )
    console = _RecConsole()
    cluster.console = console
    cluster.pending = {"p1": "h1"}
    cluster.dispatcher = _FakeClusterDispatcher([[(("p1"), _summary(transport))]])
    cluster.update_connections()
    q_items = list(console.q.queue)
    assert (("FORCE TTY", True), "h1 (ios-xe-17.9)") in q_items
    assert tty.names == ["ios-xe-17.9"]
    assert tty.ptys == [(132, 43)]
    assert tty.invoked == 1
    assert tty.sent == ["root\nenable 15\n", "\n"]
    assert tty.recvs == [2048]
    assert sleeps == [0.5]
    assert (("SIGNON", True), "b'BANNER-OK'") in q_items


def test_run_command_submits_wires_and_collects(monkeypatch):
    # The submit tuple is the whole contract to the back end's exec_command:
    # transport, command, quota, stream queue identity, encoding, initial
    # input, and the cluster's own abort event - across stream and buffer
    # modes, with disabled hosts skipped and the returned dict kept as
    # last_result

    def build(mode, hosts=("h1", "h2")):
        cluster = ssh.Cluster([], defaults={"ssh_config": "", "output_mode": mode})
        console = _RecConsole()
        cluster.console = console
        for k in hosts:
            cluster.connections[k] = SimpleNamespace(tag=k)
        disp = _FakeClusterDispatcher([])
        cluster.dispatcher = disp
        return cluster, console, disp

    # stream mode: the console queue rides along (submit returns int pids)
    cluster, console, disp = build("stream")
    disp.events = [[(1, _summary("r1")), (2, _summary("r2"))]]
    cluster.pending = {}
    result = cluster.run_command("hostname")
    assert set(result) == {"h1", "h2"}
    assert cluster.last_result is result
    fn, args = disp.submits[0]
    assert fn == cluster.backend.exec_command
    # the whole tuple, position by position
    assert args == (
        "h1",
        cluster.connections["h1"],
        "hostname",
        cluster.quota,
        console.q,
        "utf-8",
        None,
        cluster.user_abort,
    )
    assert all(len(sub[1]) == 8 for sub in disp.submits)
    assert "Completed on 0/2 hosts" in console.statuses  # the poll-top line
    # both post-drain lines fire: the count distinguishes them from one
    assert console.statuses.count("Completed on 2/2 hosts") == 2
    assert console.statuses[-1] == "Ready"
    assert console.joins == [False, True]  # mid-batch join, then the clearing one

    # buffer mode: no stream queue
    cluster2, console2, disp2 = build("buffer")
    disp2.events = [[(1, _summary("r1")), (2, _summary("r2"))]]
    cluster2.pending = {}
    cluster2.run_command("hostname")
    assert disp2.submits[0][1][4] is None

    # disabled hosts never submit
    cluster3, _c3, disp3 = build("stream", hosts=("h1", "h2"))
    cluster3.disabled.add("h1")
    disp3.events = [[(1, _summary("r2"))]]  # only h2 submits: first pid is 1
    cluster3.pending = {}
    result3 = cluster3.run_command("hostname")
    assert [sub[1][0] for sub in disp3.submits] == ["h2"]
    assert set(result3) == {"h2"}


def test_run_command_persistent_tty_input_is_withheld(monkeypatch):
    # initial_input must not reach a persistent force_tty session (its line
    # discipline would echo it back): the transport shape decides, and the
    # console says why
    persistent = _FakeTransport(
        channels={"c": SimpleNamespace(get_name=lambda: "SSH-2.0-OpenSSH_9.6")}
    )
    cluster = ssh.Cluster([], defaults={"ssh_config": "", "output_mode": "buffer"})
    console = _RecConsole()
    cluster.console = console
    cluster.connections["h1"] = persistent
    disp = _FakeClusterDispatcher([[(1, _summary("r1"))]])
    cluster.dispatcher = disp
    cluster.pending = {}
    cluster.run_command("hostname", initial_input="data")
    fn, args = disp.submits[0]
    assert args[6] is None  # input withheld
    assert any("input not sent" in m[1] for m in console.messages)


def test_run_command_ordered_mode_emits_tagged_output():
    # Ordered mode replays results in submit order: stdout on tag False,
    # stderr on True, empty stdout becomes the placeholder when configured,
    # decode uses the settings encoding with replacement (bad bytes survive),
    # and every emission is an exact console tuple
    def job(stdout=b"", stderr=b""):
        return SimpleNamespace(completed=True, result=SimpleNamespace(stdout=stdout, stderr=stderr))

    def failed_job():
        return SimpleNamespace(completed=False, result=RuntimeError("boom"))

    cluster = ssh.Cluster(
        [],
        defaults={"ssh_config": "", "output_mode": "ordered", "ordered_placeholder": "on"},
    )
    console = _RecConsole()
    cluster.console = console
    for k in ("h1", "h2", "h3", "h4"):
        cluster.connections[k] = SimpleNamespace(tag=k)
    disp = _FakeClusterDispatcher(
        [
            [
                (1, job(stdout=b"out")),
                (2, job(stdout=b"", stderr=b"err\xff")),
                (3, job(stdout=b"bad\xff")),
                (4, failed_job()),
            ]
        ]
    )
    cluster.dispatcher = disp
    cluster.pending = {}
    result = cluster.run_command("hostname")
    assert set(result) == {"h1", "h2", "h3", "h4"}
    items = list(console.q.queue)
    # exact set: a stray placeholder, tag flip, XXXX body, or an entry for
    # the FAILED job's stderr is a diff
    assert set(items) == {
        (("h1", False), "out"),
        (("h2", False), "[No Output]"),
        (("h2", True), "err\ufffd"),
        (("h3", False), "bad\ufffd"),
        (("h4", False), "[No Output]"),
    }
    assert not any(t == "EXCEPTION" for t, _ in items if isinstance(t, str))


def test_run_command_poll_failures_abandon_after_the_sixth(monkeypatch):
    # A poll that fails without draining counts consecutive failures: six
    # exact EXCEPTION tuples, then the abandonment message naming the count,
    # pending cleared, and a fresh Dispatcher with a real queue at the same
    # pool size. A progress-drain between failures resets the count (one
    # earlier under the reset mutation)
    from queue import Queue

    cluster = ssh.Cluster([], defaults={"ssh_config": "", "output_mode": "buffer"})
    console = _RecConsole()
    cluster.console = console
    cluster.connections["h1"] = SimpleNamespace(tag="h1")
    cluster.connections["h2"] = SimpleNamespace(tag="h2")

    built = []

    class _NewDisp:
        def __init__(self, outQ=None, threadpool_size=100):
            self.outQ = outQ
            self.threadpool_size = threadpool_size
            built.append(self)

    monkeypatch.setattr(ssh, "Dispatcher", _NewDisp)

    always_fail = _FakeClusterDispatcher([])
    always_fail.async_results = lambda *a: (_ for _ in ()).throw(RuntimeError("poll broken"))
    always_fail.polls = []
    cluster.dispatcher = always_fail
    cluster.dispatcher.threadpool_size = 3  # the replacement must preserve THIS
    cluster.run_command("hostname")
    all_ex = [m for m in console.q.queue if m[0] == ("EXCEPTION", True)]
    errors = [m for m in all_ex if not m[1].startswith("Abandoned")]
    abandoned = [m for m in all_ex if m[1].startswith("Abandoned")]
    # six failed polls reported, then exactly one abandonment entry (which
    # shares the tag): the count is what the reset/step mutants break
    assert len(errors) == 6
    assert len(abandoned) == 1
    assert all(e[1] == "poll broken" for e in errors)
    assert abandoned[0][1].startswith("Abandoned 2 outstanding jobs")
    assert cluster.pending == {}
    assert len(built) == 1
    assert isinstance(built[0].outQ, Queue)
    assert built[0].threadpool_size == 3


def test_run_command_interrupt_single_and_double_press():
    # One press reports in-flight state without aborting; two presses
    # within the window set user_abort, name each in-flight host, replay
    # its recent output, and carry the exact console tuples - then the
    # batch still drains (the fake resumes yielding)
    def build(events):
        cluster = ssh.Cluster([], defaults={"ssh_config": "", "output_mode": "buffer"})
        console = _RecConsole()
        cluster.console = console
        for k in ("h1", "h2"):
            cluster.connections[k] = SimpleNamespace(tag=k)
        disp = _FakeClusterDispatcher(events)
        cluster.dispatcher = disp
        cluster.pending = {}
        return cluster, console, disp

    # single press: last_interrupt starts at 0 - None here would be a
    # TypeError on time.time() - and no abort fires
    cluster, console, disp = build(
        [KeyboardInterrupt(), [(1, _summary("r1")), (2, _summary("r2"))]]
    )
    result = cluster.run_command("hostname")
    assert set(result) == {"h1", "h2"}
    assert "<Ctrl-C>" in console.statuses
    assert not cluster.user_abort.is_set()
    # two poll-tops plus the else-branch line: a status->None mutation
    # removes the else line and drops this count to 2
    assert console.statuses.count("Completed on 0/2 hosts") == 3

    # double press: abort set, exact console tuples, in-flight named and replayed
    cluster2, console2, disp2 = build(
        [
            KeyboardInterrupt(),
            KeyboardInterrupt(),
            [(1, _summary("r1")), (2, _summary("r2"))],
        ]
    )
    result2 = cluster2.run_command("hostname")
    assert set(result2) == {"h1", "h2"}
    # the flag clears at exit - the observable is press #2 taking the IF
    # branch: no SECOND In-Flight message set (a flipped comparison sends
    # press #2 through the else branch and duplicates every message)
    inflight_msgs = [
        m for m in console2.q.queue if m[0] == ("CONSOLE", True) and "In-Flight" in m[1]
    ]
    assert len(inflight_msgs) == 1
    assert "['h1', 'h2']" in inflight_msgs[0][1]
    q_items = set(console2.q.queue)
    assert (("CONSOLE", True), "*** <Ctrl-C> ***") in q_items
    kill_hint = [m for m in q_items if m[0] == ("CONSOLE", True) and "To kill" in m[1]]
    # exact line: an XX-wrapped variant still contains "To kill" as a substring
    assert [m[1] for m in kill_hint] == ["To kill: Press <Ctrl-C> again within 2 seconds"]
    assert console2.replays == ["h1", "h2"]


def test_run_command_chunking_sleeps_only_for_a_configured_delay(monkeypatch):
    # chunk_size splits the batch and a non-zero chunk_delay sleeps between
    # chunks; the default delay of 0 must never sleep (a floor of 1 or a
    # lost constructor argument both turn that into a real sleep)
    class _Rec:
        def __init__(self):
            self.calls = []

        def __call__(self, s):
            self.calls.append(s)

    rec = _Rec()
    monkeypatch.setattr(ssh.time, "sleep", rec)
    cluster = ssh.Cluster([], defaults={"ssh_config": "", "output_mode": "buffer"})
    console = _RecConsole()
    cluster.console = console
    cluster.connections["h1"] = SimpleNamespace(tag="h1")
    cluster.connections["h2"] = SimpleNamespace(tag="h2")
    cluster.chunk_size = 1  # two chunks of one host each
    disp = _FakeClusterDispatcher([[(1, _summary("r1"))], [(2, _summary("r2"))]])
    cluster.dispatcher = disp
    cluster.pending = {}
    result = cluster.run_command("hostname")
    assert set(result) == {"h1", "h2"}
    assert rec.calls == []  # chunk_delay 0: no inter-chunk sleep at all


def test_run_command_poll_progress_resets_the_failure_counter(monkeypatch):
    # A failed poll with no progress counts up; progress between failures
    # RESETS the counter - so the abandon threshold needs six
    # consecutive no-progress failures after the drain, not six total
    from queue import Queue as _Queue

    cluster = ssh.Cluster([], defaults={"ssh_config": "", "output_mode": "buffer"})
    console = _RecConsole()
    cluster.console = console
    cluster.connections["h1"] = SimpleNamespace(tag="h1")
    cluster.connections["h2"] = SimpleNamespace(tag="h2")

    built = []

    class _NewDisp:
        def __init__(self, outQ=None, threadpool_size=100):
            self.outQ = outQ
            self.threadpool_size = threadpool_size
            built.append(self)

    monkeypatch.setattr(ssh, "Dispatcher", _NewDisp)

    # script: fail, drain ONE host (progress!), then keep failing
    class _Mixed:
        threadpool_size = 3
        outQ = _Queue()

        def __init__(self):
            self._pid = 0
            self.state = [
                "fail",
                "yield1",
                "fail",
                "fail",
                "fail",
                "fail",
                "fail",
                "fail",
                "fail",
            ]

        def submit(self, fn, *args):
            self._pid += 1
            return self._pid

        def async_results(self, *args):
            if not self.state:
                raise AssertionError("script exhausted")
            step = self.state.pop(0)
            if step == "fail":
                raise RuntimeError("poll broken")
            yield (1, SimpleNamespace(result="r1", completed=True))

        def terminate(self):
            pass

    cluster.dispatcher = _Mixed()
    cluster.run_command("hostname")
    errors = [
        m
        for m in console.q.queue
        if m[0] == ("EXCEPTION", True) and not m[1].startswith("Abandoned")
    ]
    abandoned = [
        m for m in console.q.queue if m[0] == ("EXCEPTION", True) and m[1].startswith("Abandoned")
    ]
    # fail(f1=1), progress resets to 1, then 2,3,4,5,6 -> abandon: six
    # errors after the reset, one abandonment
    assert len(errors) == 7  # 1 before the drain + 6 after the reset
    assert len(abandoned) == 1
    assert cluster.pending == {}


# --- run_local_command: the PermitLocalCommand body ------------------------
# connection_worker calls this with the socket up but before auth. Every
# other test stubs it, which left the whole substitution body — the part
# that builds and launches the operator's own command — untraversed.


def _fake_popen(monkeypatch, returncode=0):
    """Record every subprocess.Popen call instead of spawning a process.

    Returns the list of fake processes; each carries the argv it was built
    with, and wait() reports the scripted return code the log line must show.
    """
    calls = []

    class _Proc:
        def __init__(self, argv):
            self.argv = argv

        def wait(self):
            return returncode

    def factory(argv, *args, **kwargs):
        calls.append(_Proc(argv))
        return calls[-1]

    monkeypatch.setattr(ssh.subprocess, "Popen", factory)
    return calls


def test_run_local_command_needs_permit_and_a_command(monkeypatch):
    calls = _fake_popen(monkeypatch)
    target = ("alias.test", "198.51.100.7", "22", "alice")
    ssh.run_local_command(*target, {"localcommand": "true"})  # no permit
    ssh.run_local_command(*target, {"permitlocalcommand": "no", "localcommand": "true"})
    ssh.run_local_command(*target, {"permitlocalcommand": "yes"})  # no command
    ssh.run_local_command(*target, {"permitlocalcommand": "yes", "localcommand": ""})
    assert calls == [], "nothing may run without both permit and a command"


def test_run_local_command_splits_runs_and_reports_the_command(monkeypatch, caplog):
    calls = _fake_popen(monkeypatch, returncode=7)
    caplog.set_level(logging.DEBUG, logger="radssh")
    ssh.run_local_command(
        "alias.test",
        "198.51.100.7",
        "2222",
        "alice",
        {"permitlocalcommand": "yes", "localcommand": "echo done"},
    )
    assert [c.argv for c in calls] == [["echo", "done"]], "command must be split, not shelled"
    # Exact messages, not substrings: a mutated format string still contains
    # the old text inside its markers unless the whole message is compared
    messages = [r.getMessage() for r in caplog.records]
    assert 'Executing LocalCommand "echo done" for connection to alias.test' in messages
    # the return code is p.wait()'s own argument: seeing it proves the child
    # was reaped before run_local_command returned
    assert 'LocalCommand "echo done" completed with return code 7' in messages


def test_run_local_command_substitutes_every_token(monkeypatch):
    calls = _fake_popen(monkeypatch)
    monkeypatch.setattr(ssh.socket, "gethostname", lambda: "bastion.test")
    monkeypatch.setattr(ssh.getpass, "getuser", lambda: "alice")
    ssh.run_local_command(
        "alias.test",
        "198.51.100.7",
        2200,
        "bob",
        {
            "permitlocalcommand": "yes",
            "localcommand": "%d %h %l %n %p %r %u %C",
            "user": "svc",
        },
    )
    # %C hashes hostname+target+port+user: the digest is pinned here so a
    # change to any input is a test failure, not a new accepted baseline
    digest = hashlib.sha1(
        b"bastion.test" + b"198.51.100.7" + b"2200" + b"svc", usedforsecurity=False
    ).hexdigest()
    assert [c.argv for c in calls] == [
        [
            os.path.expanduser("~"),  # %d
            "198.51.100.7",  # %h
            "bastion.test",  # %l
            "alias.test",  # %n
            "2200",  # %p
            "svc",  # %r: the ssh_config user wins
            "alice",  # %u
            digest,  # %C
        ]
    ]


def test_run_local_command_falls_back_to_the_remote_user(monkeypatch):
    # No "user" in ssh_config: %r and the %C hash input must both fall back
    # to the connection's username argument
    calls = _fake_popen(monkeypatch)
    ssh.run_local_command(
        "alias.test",
        "host.test",
        "22",
        "bob",
        {"permitlocalcommand": "yes", "localcommand": "%r %C"},
    )
    digest = hashlib.sha1(
        (socket.gethostname() + "host.test" + "22" + "bob").encode("UTF8"),
        usedforsecurity=False,
    ).hexdigest()
    assert [c.argv for c in calls] == [["bob", digest]]


# --- _resolve_hostname: the domain-search fallback -------------------------


def _resolve(monkeypatch, hostname, domains="", resolving=()):
    """Resolve one name against scripted DNS: returns (answer, messages, queries).

    The method reads only self.defaults and self.console, so a two-attribute
    stub stands in for the Cluster — constructing one would start up to 120
    dispatcher threads to read those same two attributes. Every getaddrinfo
    call is recorded, so a test sees WHICH names were tried, not just the
    answer. An empty `domains` omits the key entirely: that is the shape a
    config without a search list has.
    """
    messages, queries = [], []

    def fake_getaddrinfo(host, port):
        queries.append(host)
        if host in resolving:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.51.100.7", 22))]
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(ssh.socket, "getaddrinfo", fake_getaddrinfo)
    stub = SimpleNamespace(
        defaults={"domains": domains} if domains else {},
        console=SimpleNamespace(message=lambda text, label="": messages.append((text, label))),
    )
    answer = ssh.Cluster._resolve_hostname(stub, hostname)
    return answer, messages, queries


def test_resolve_hostname_returns_the_name_when_dns_answers(monkeypatch):
    answer, messages, queries = _resolve(monkeypatch, "alpha.test", resolving=("alpha.test",))
    assert (answer, messages, queries) == ("alpha.test", [], ["alpha.test"])


def test_resolve_hostname_leaves_a_dotted_name_alone(monkeypatch):
    # A name with a dot is already an FQDN: one DNS question, no suffix
    # attempts, no announcement
    answer, messages, queries = _resolve(monkeypatch, "alpha.test", domains="missing.example")
    assert (answer, messages, queries) == ("alpha.test", [], ["alpha.test"])


def test_resolve_hostname_appends_the_first_search_domain_that_resolves(monkeypatch):
    answer, messages, queries = _resolve(
        monkeypatch,
        "alpha",
        domains="missing.example found.example",
        resolving=("alpha.found.example",),
    )
    assert answer == "alpha.found.example"
    assert messages == [("alpha -> alpha.found.example", "FQDN")]
    assert queries == ["alpha", "alpha.missing.example", "alpha.found.example"]


def test_resolve_hostname_gives_up_on_the_original_name(monkeypatch):
    answer, messages, queries = _resolve(
        monkeypatch, "alpha", domains="missing.example other.example"
    )
    assert (answer, messages) == ("alpha", [])
    assert queries == ["alpha", "alpha.missing.example", "alpha.other.example"]


def test_resolve_hostname_without_search_domains_returns_the_bare_name(monkeypatch):
    # defaults carries no "domains" key at all: the empty search list is the
    # method's own default to supply, and one DNS question is still asked
    answer, messages, queries = _resolve(monkeypatch, "alpha")
    assert (answer, messages, queries) == ("alpha", [], ["alpha"])


# --- Cluster.status: one row per connection state --------------------------


class _StatusTransport(_FakeTransport):
    """isinstance-compatible Transport (status() type-checks) with scripted state."""

    def __init__(self, active=True, authenticated=True, username="alice", peer="198.51.100.7"):
        super().__init__(authenticated=authenticated)
        self._active = active
        self._username = username
        self._peer = peer

    def is_active(self):
        return self._active

    def get_username(self):
        return self._username

    def getpeername(self):
        return (self._peer, 22)


def test_connection_summary_counts_every_connection_state():
    # Counts, not rows: the summary drives the post-connect report and the
    # auto_tty decision, so ready and disabled must land in their own buckets
    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    try:
        cluster.connections = {
            "auth": _StatusTransport(),
            "off": _StatusTransport(),
            "down": _StatusTransport(active=False),
            "noauth": _StatusTransport(authenticated=False),
            "failed": OSError("connect refused"),
        }
        cluster.disabled = {"off"}
        assert cluster.connection_summary() == (1, 1, 1, 1, 1)
    finally:
        cluster.close_connections()


def test_status_rows_cover_every_connection_state():
    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    try:
        cluster.connections = {
            "auth": _StatusTransport(),
            "down": _StatusTransport(active=False),
            "failed": OSError("connect refused"),
            "noauth": _StatusTransport(authenticated=False),
            "off": _StatusTransport(),
        }
        # "failed" carries no timing: the -1 default is the row it must print
        cluster.connect_timings = {k: 0.5 for k in cluster.connections if k != "failed"}
        cluster.disabled = {"off"}
        assert cluster.status() == [
            ("auth", "(  0.500s) Authenticated as alice to 198.51.100.7"),
            ("off", "(  0.500s) Authenticated as alice to 198.51.100.7 (Disabled)"),
            ("down", "(  0.500s) Not connected"),
            ("failed", "( -1.000s) connect refused"),
            ("noauth", "(  0.500s) Connected to 198.51.100.7 / not authenticated"),
        ]
    finally:
        cluster.close_connections()
