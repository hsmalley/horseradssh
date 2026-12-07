"""Connect retry, its boundaries, and the error reporting behind it.

Two failures that look identical on a summary line are not the same problem.
A fleet still booting drops the handshake mid-kex (EOF/reset) and deserves
another attempt; a conflicting host key or a rejected credential is a decision
that a retry would only hide while hammering the server. These tests pin the
classification, the bounded retry loop, the *retry command, and the reporting
change that lets a caller tell the two apart in the first place.

Evidence: a cold 1000-host fleet failed 915-952 connects inside one second
with EOFError, and *auth could not reconnect them because it dialled str(k):22.
"""

import queue
import socket
import threading
from types import SimpleNamespace

import paramiko
import pytest

import radssh.ssh as ssh
from radssh.known_hosts import HostKeyError
from radssh.star_commands import star_retry
from tests.test_ssh import _FakeChannel, _FakeTransport, _RecConsole


def _defaults(extra=None):
    """Cluster defaults for tests: no ssh_config file, no retry sleeps."""
    base = {"ssh_config": ""}
    base.update({"connect.retries": 0, "connect.retry_delay": 0})
    base.update(extra or {})
    return base


class _LiveTransport(_FakeTransport):
    """Authenticated transport that survives Cluster bookkeeping.

    paramiko's close()/set_keepalive()/is_active() reach for socket state the
    socketless fake never had, and Cluster calls all three.
    """

    def __init__(self):
        super().__init__()
        self.active = True

    def is_active(self):
        return True

    def set_keepalive(self, interval):
        self.keepalive = interval

    def close(self):
        self.active = False


class _SaturatedQueue:
    """Console queue that is always full; records the blocking puts.

    Models StreamBuffer's view of a console that cannot keep up: put_nowait()
    is what drops output, put() is what must still land.
    """

    def __init__(self):
        self.blocking = []

    def put_nowait(self, item):
        raise queue.Full

    def put(self, item):
        self.blocking.append(item)


@pytest.mark.parametrize(
    ("exc", "retryable"),
    [
        (ConnectionResetError(104, "Connection reset by peer"), True),
        (ConnectionRefusedError(111, "Connection refused"), True),
        (TimeoutError(), True),
        (EOFError(), True),
        (paramiko.ssh_exception.SSHException("Error reading SSH protocol banner"), True),
        # Decisions, not hiccups: never retried
        (paramiko.AuthenticationException("denied"), False),
        (HostKeyError("conflicting entry"), False),
        (socket.gaierror(-2, "Name or service not known"), False),
        (RuntimeError("Failed to connect/Ctrl-C"), False),
    ],
)
def test_is_retryable_draws_the_line(exc, retryable):
    # AuthenticationException subclasses SSHException, so the exclusions have
    # to be checked before the banner-level catch-all
    assert ssh.is_retryable(exc) is retryable


def test_transient_failures_are_retried_until_they_succeed(monkeypatch):
    attempts = {}
    to_fail = {"alpha": 2, "beta": 1}

    def worker(host, conn, auth, sshconfig=None):
        attempts[host] = attempts.get(host, 0) + 1
        if to_fail.get(host, 0):
            to_fail[host] -= 1
            raise ConnectionResetError(104, "Connection reset by peer")
        return _LiveTransport()

    monkeypatch.setattr(ssh, "connection_worker", worker)
    cluster = ssh.Cluster(
        [("alpha", "alpha.example"), ("beta", "beta.example")],
        defaults=_defaults({"connect.retries": 3, "connect.retry_delay": 0}),
    )
    try:
        # Two failures and one failure respectively, then success: 3 and 2 calls
        assert attempts == {"alpha": 3, "beta": 2}
        assert cluster.unhealthy_connections() == []
        assert isinstance(cluster.connections["alpha"], paramiko.Transport)
    finally:
        cluster.close_connections()


def test_non_transient_failures_get_exactly_one_attempt(monkeypatch):
    def worker(host, conn, auth, sshconfig=None):
        if host == "hostkey":
            raise HostKeyError("conflicting entry")
        raise paramiko.AuthenticationException("denied")

    monkeypatch.setattr(ssh, "connection_worker", worker)
    cluster = ssh.Cluster(
        [("hostkey", "h1.example"), ("badauth", "h2.example")],
        defaults=_defaults({"connect.retries": 3, "connect.retry_delay": 0}),
    )
    try:
        # Retrying credentials or a conflicting key would hide the real problem
        reasons = cluster.failure_reasons()
        assert reasons == {"HostKeyError": 1, "AuthenticationException": 1}
        # ...and neither is a retry candidate
        assert cluster.unhealthy_connections(transient_only=True) == []
    finally:
        cluster.close_connections()


def test_retry_recovers_down_hosts_and_reports_the_blocked_ones(monkeypatch, capsys):
    def down(host, conn, auth, sshconfig=None):
        if host == "locked":
            raise HostKeyError("conflicting entry")
        raise ConnectionResetError(104, "Connection reset by peer")

    monkeypatch.setattr(ssh, "connection_worker", down)
    cluster = ssh.Cluster(
        [("alpha", "a.example"), ("beta", "b.example"), ("locked", "l.example")],
        defaults=_defaults(),
    )
    try:
        assert sorted(cluster.unhealthy_connections()) == ["alpha", "beta", "locked"]
        # Transient-only view: the host key problem is not a retry candidate
        assert sorted(cluster.unhealthy_connections(transient_only=True)) == ["alpha", "beta"]

        def up(host, conn, auth, sshconfig=None):
            if host == "locked":
                raise HostKeyError("conflicting entry")
            return _LiveTransport()

        monkeypatch.setattr(ssh, "connection_worker", up)
        star_retry(cluster, None, "*retry")
        out = capsys.readouterr().out
        assert "Retried 2 host(s): 2 recovered, 0 still down" in out
        assert "1 host(s) not retried (credentials or host key)" in out
        assert cluster.unhealthy_connections(transient_only=True) == []
        assert cluster.failure_reasons() == {"HostKeyError": 1}
    finally:
        cluster.close_connections()


def test_retry_star_command_is_registered():
    from radssh import star_commands

    assert "*retry" in star_commands.commands
    assert star_commands.commands["*retry"].max_args == 0


def test_reauth_dials_the_original_address_not_the_label_on_port_22(monkeypatch):
    # *auth used socket.create_connection((str(k), 22)), so a label like
    # root@192.0.2.7:2200 was dialled as a hostname on port 22 - it could never
    # reconnect anything but a bare hostname on the default port.
    seen = []

    def worker(host, conn, auth, sshconfig=None):
        seen.append((conn, dict(sshconfig or {})))
        raise ConnectionResetError(104, "Connection reset by peer")

    monkeypatch.setattr(ssh, "connection_worker", worker)
    label = "root@192.0.2.7:2200"
    cluster = ssh.Cluster([(label, None)], defaults=_defaults())
    try:
        cluster.reauth(None)
        # Two calls: the original connect (conn=None) and the reconnect
        assert len(seen) == 2
        conn, sshconfig = seen[1]
        assert conn == "192.0.2.7", "reconnect must dial the real host, not the label"
        assert sshconfig["port"] == "2200"
        assert sshconfig["user"] == "root"
        # *auth keeps its password-path intent: no identity files offered again
        assert sshconfig["identityfile"] == []
    finally:
        cluster.close_connections()


def test_connection_worker_raises_when_the_peer_dies_mid_handshake():
    # The handshake failure must surface as the job's exception, naming
    # the reason - not a closed transport the summary calls "dropped" with
    # no cause (never a host-key label for a banner EOF).
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def accept_then_close():
        try:
            conn, _ = server.accept()
            conn.close()
        finally:
            server.close()

    threading.Thread(target=accept_then_close, daemon=True).start()

    sshconfig = {
        "hostname": "127.0.0.1",
        "port": str(port),
        "loglevel": "CRITICAL",
        "stricthostkeychecking": "no",
        "userknownhostsfile": "/dev/null",
    }
    old_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(10)
    try:
        with pytest.raises(Exception) as excinfo:
            ssh.connection_worker(
                "h1", "127.0.0.1", SimpleNamespace(default_user="root"), sshconfig
            )
    finally:
        socket.setdefaulttimeout(old_timeout)

    # Raised (so the dispatcher records the reason) and classified transient,
    # so the connect-time retry loop is allowed a second attempt
    assert ssh.is_retryable(excinfo.value), repr(excinfo.value)


def test_dropped_output_is_reported_on_the_console_queue():
    # A saturated console queue silently discarded whole blocks of output; the
    # user now gets an inline notice, delivered by the blocking put that the
    # discarded lines could not use.
    ssh.user_abort.clear()
    payload = b"".join(b"payload-line-%d\n" % i for i in range(400))  # > 2048 byte flush
    channel = _FakeChannel(recv_script=[payload])
    saturated = _SaturatedQueue()

    result = ssh.exec_command("node1", _FakeTransport(channel), "seq", ssh.Quota(), saturated)

    assert "discards" in result.status, result.status
    notices = [text for _tag, text in saturated.blocking if "console queue full" in text]
    assert notices, saturated.blocking
    assert "lines of output dropped" in notices[0]


def test_fast_results_do_not_trigger_a_phantom_stall(monkeypatch):
    # update_connections polls async_results(5). A result read in the window
    # before inQ.task_done() used to raise UnfinishedJobs - the console
    # reported a STALLED job that was done (update_connections posts the
    # message under the STALLED label when UnfinishedJobs escapes; that
    # path is pinned in tests/test_ssh.py) and the poll waited out its
    # timeout for work that had already finished. Every retry round calls
    # this path, so the stall compounds. The oracle is the spurious STALLED
    # message, not the clock: AGENTS.md puts wall-clock claims in
    # benchmarks/scale_baseline.py
    monkeypatch.setattr(ssh, "connection_worker", lambda *args, **kwargs: _LiveTransport())
    hosts = [(f"h{i}", f"h{i}.example") for i in range(3)]

    console = _RecConsole()
    cluster = ssh.Cluster(hosts, console=console, defaults=_defaults())
    try:
        assert cluster.unhealthy_connections() == []
        assert [msg for msg in console.messages if msg[0] == "STALLED"] == []
    finally:
        cluster.close_connections()


def test_proxyjump_is_refused_with_the_translation():
    # ProxyJump must be refused with the fix named: silently ignoring it
    # made a direct connection that never touched the jump host, failing
    # as "host unreachable" with no hint.
    with pytest.raises(ValueError, match="ProxyJump is not supported") as exc:
        ssh.connection_worker(
            "web1",
            "web1.example.org",
            SimpleNamespace(default_user="u"),
            sshconfig={"proxyjump": "bastion"},
        )
    assert "ProxyCommand ssh -W %h:%p bastion" in str(exc.value)


def test_mux_sessions_own_their_connections_and_mux_data(monkeypatch):
    # __init__ stored pending[job] = label while the worker ran under
    # mux_label: update_connections keyed connections by the bare label, so
    # each mux transport overwrote the last (leaking both Transports) and
    # prep_command's self.mux.get(target) never found the mux data.
    def worker(host, conn, auth, sshconfig=None):
        return _LiveTransport()

    monkeypatch.setattr(ssh, "connection_worker", worker)
    # prep_command builds the whole auto_vars table (%ip% runs peer_address)
    # whenever the command carries any %var%: the socketless paramiko fake
    # has no sock for getpeername, so stamp the target like connection_worker
    # does for tunneled transports
    monkeypatch.setattr(_FakeTransport, "radssh_peer", ("203.0.113.5", 22), raising=False)
    cluster = ssh.Cluster(
        [("h1", "h1.example")],
        mux={"h1": [b"brick1", b"brick2"]},
        defaults=_defaults(),
    )
    try:
        assert sorted(cluster.connections) == ["h1:0", "h1:1"]
        # distinct transports - the old keying kept only the last one
        assert cluster.connections["h1:0"] is not cluster.connections["h1:1"]
        assert sorted(cluster.mux) == ["h1:0", "h1:1"]
        # %mux% resolves for the same target prep_command looks up
        assert cluster.prep_command("%mux%", "h1:0") == "brick1"
        # retries and *auth address the muxed session through host_specs
        assert cluster.host_specs["h1:0"] == "h1.example"
        assert cluster.unhealthy_connections() == []
    finally:
        cluster.close_connections()


def test_ctrl_c_during_connect_fails_pending_hosts_and_swaps_the_dispatcher(monkeypatch):
    # Ctrl-C mid-connect must leave a usable session, not a half-open one:
    # every host still pending is recorded as a failed connection (so
    # *status and *retry see it instead of waiting forever), and the
    # Dispatcher is discarded — a worker that unblocks later and posts to
    # the old outQ would corrupt the recordkeeping of the new one.
    messages = []
    monkeypatch.setattr(ssh, "connection_worker", lambda *args, **kwargs: _LiveTransport())
    cluster = ssh.Cluster([("h1", "h1.example")], defaults=_defaults())
    abandoned = cluster.dispatcher
    monkeypatch.setattr(
        cluster.console, "message", lambda text, label="CONSOLE": messages.append((label, text))
    )
    try:
        # Two connects still in flight when the interrupt lands
        cluster.pending = {"pid-a": "alpha", "pid-b": "beta"}

        def interrupted(timeout=0):
            raise KeyboardInterrupt

        monkeypatch.setattr(cluster.dispatcher, "async_results", interrupted)
        cluster.update_connections()

        # Nothing stays pending: a leftover pid would stall the next poll
        assert cluster.pending == {}
        # Each abandoned host is a recorded failure carrying the Ctrl-C
        # reason; the already-connected h1 is untouched by the abort
        assert sorted(cluster.connections) == ["alpha", "beta", "h1"]
        assert isinstance(cluster.connections["h1"], paramiko.Transport)
        assert all(
            isinstance(cluster.connections[name], Exception)
            and str(cluster.connections[name]) == "Failed to connect/Ctrl-C"
            for name in ("alpha", "beta")
        )
        # The console named the abort and every host it dropped
        assert ("Ctrl-C", "Aborting 2 pending connections") in messages
        assert [(label, text) for label, text in messages if label == "FAILED CONNECTION"] == [
            ("FAILED CONNECTION", "alpha"),
            ("FAILED CONNECTION", "beta"),
        ]
        # The blocked pool was abandoned, replaced by one that accepts work
        assert abandoned.terminated.is_set()
        assert cluster.dispatcher is not abandoned
        assert not cluster.dispatcher.terminated.is_set()
        assert cluster.dispatcher.submit(lambda: 42) >= 0
    finally:
        cluster.close_connections()


def test_connection_worker_stringifies_an_api_supplied_label(monkeypatch):
    # connection_worker(host=ipaddress object, conn=None) left conn as the
    # object: the sock-like branch handed it to paramiko.Transport, which
    # died with "AttributeError: ... no attribute 'settimeout'" - upstream
    # radssh issue #53 / PR #54's one-line fix.
    import ipaddress

    from radssh.authmgr import AuthManager

    seen = {}

    def refuse(address, timeout=None):
        seen["addr"] = address
        raise OSError("stop before the handshake")

    monkeypatch.setattr(ssh.socket, "create_connection", refuse)
    with pytest.raises(OSError, match="stop before the handshake"):
        ssh.connection_worker(
            ipaddress.ip_address("192.0.2.1"),
            None,
            AuthManager(auth_file=None, try_auth_none=False),
        )
    # the str branch ran: a plain (host, port) tuple, both members str/int
    assert seen["addr"] == ("192.0.2.1", 22)


def test_non_numeric_keepalive_value_warns_but_the_connection_stays_up(monkeypatch):
    # keepalive=soon reached set_keepalive as int("soon"): a ValueError
    # inside update_connections, AFTER a successful connect - the warning
    # is the intended fallback, the exception was the defect
    monkeypatch.setattr(ssh, "connection_worker", lambda *args, **kwargs: _LiveTransport())
    with pytest.warns(RuntimeWarning, match="keepalive"):
        cluster = ssh.Cluster([("h1", None)], defaults=_defaults({"keepalive": "soon"}))
    try:
        assert cluster.connections["h1"].is_authenticated()
    finally:
        cluster.close_connections()


def test_non_numeric_retry_settings_warn_and_disable_retries():
    # connect.retries / connect.retry_delay are parsed lazily inside
    # _retry_failed_connects (which construction already reaches): garbage
    # must warn and fall back (retries=0, no sleep), never raise in the
    # middle of connect failure recovery
    with pytest.warns(RuntimeWarning) as record:
        cluster = ssh.Cluster(
            [],
            defaults=_defaults({"connect.retries": "often", "connect.retry_delay": "soon"}),
        )
        try:
            cluster._retry_failed_connects()
        finally:
            cluster.close_connections()
    messages = [str(w.message) for w in record]
    assert any("connect.retries" in m for m in messages)
    assert any("connect.retry_delay" in m for m in messages)
