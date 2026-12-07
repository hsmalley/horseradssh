"""The transport back end seam.

Cluster connects, executes, and closes through an injected TransportBackend
(docs/TODO.md's optional back end plugs in at this interface). These tests
drive a real Cluster against a recording back end; the paramiko functions
themselves keep their own tests in test_ssh.py.
"""

import sys

import pytest

import radssh.config as config
import radssh.mitogen_backend as mb
import radssh.shell as shell_mod
import radssh.ssh as ssh
from radssh.console import RadSSHConsole, monochrome
from radssh.plugins.add_drop import star_drop

HOSTS = [("huey.test", "192.0.2.10"), ("dewey.test", "192.0.2.11")]


class _FakeSession:
    """A back end's session object, as update_connections() reads it.

    Duck-typed: paramiko.Transport's introspection surface, none of its
    class - which is what is_session() has to work with for any back end
    that is not paramiko.
    """

    def __init__(self, host, conn=None):
        self.host = host
        self.remote_version = "TestSSH-1.0"
        self.keepalives = []
        # peer_address() reads radssh_peer before it falls back to
        # getpeername(), which a non-paramiko session does not have
        self.radssh_peer = (str(conn if conn else host), 22)
        self.authenticated = True
        self.active = True
        self.closed = False

    def is_authenticated(self):
        return self.authenticated

    def is_active(self):
        return self.active

    def set_keepalive(self, interval):
        self.keepalives.append(interval)

    def get_username(self):
        return "tester"

    def close(self):
        self.closed = True


class _FakeBackend:
    """Records the dispatch-job calls and serves canned results."""

    def __init__(self, results=None, persistent=False):
        self.connects = []
        self.execs = []
        self.closes = []
        self.forced = []
        self.shutdowns = 0
        self.sessions = []
        self.results = results or {}
        self.persistent = persistent

    def connect(self, host, conn, auth, sshconfig=None):
        if ssh.is_session(conn):
            # A session lent in from another cluster is adopted, not
            # re-dialled: the paramiko path reuses an established Transport
            # the same way
            self.connects.append((host, conn))
            return conn
        session = _FakeSession(host, conn)
        self.sessions.append(session)
        self.connects.append((host, conn))
        return session

    def exec_command(
        self,
        host,
        session,
        cmd,
        quota,
        streamQ,
        encoding="UTF-8",
        initial_input=None,
        abort_event=None,
    ):
        self.execs.append((host, cmd, initial_input))
        return ssh.CommandResult(
            command=cmd,
            return_code=0,
            status="*** Complete ***",
            stdout=self.results.get(host, b""),
            stderr=b"",
        )

    def uses_persistent_session(self, session):
        return self.persistent

    def close(self, session, signoff=""):
        self.closes.append((session, signoff))

    def apply_force_tty(self, host, session, defaults, console):
        self.forced.append((host, session, defaults, console))

    def shutdown(self):
        # The seam's back end wide release, called after every session close
        self.shutdowns += 1


def _cluster(backend, hosts=HOSTS, **extra_defaults):
    defaults = {"ssh_config": ""}
    defaults.update(extra_defaults)
    return ssh.Cluster(
        hosts,
        console=RadSSHConsole(formatter=monochrome),
        defaults=defaults,
        backend=backend,
    )


def test_cluster_connects_and_adopts_sessions_through_the_backend():
    # Purpose: the back end is the cluster's single connection point.
    # History: update_connections() adopts whatever connect() returns.
    backend = _FakeBackend()
    cluster = _cluster(backend)
    assert dict(backend.connects) == {"huey.test": "192.0.2.10", "dewey.test": "192.0.2.11"}
    assert {id(s) for s in cluster.connections.values()} == {id(s) for s in backend.sessions}
    cluster.close_connections()


def test_update_connections_dispatches_force_tty_to_the_backend():
    # Purpose: the sixth seam operation in place - the only paramiko-shaped
    # introspection step leaves Cluster. History: the force_tty arm ran
    # open_session/get_pty/invoke_shell inline against every authenticated
    # session; a session without channels raised AttributeError and the
    # host was filed as a failed connect while it was in fact connected.
    backend = _FakeBackend()
    cluster = _cluster(backend)
    try:
        assert [(host, session) for host, session, _, _ in backend.forced] == [
            ("huey.test", cluster.connections["huey.test"]),
            ("dewey.test", cluster.connections["dewey.test"]),
        ]
        # The call site passes what the arm reads: the cluster's own
        # defaults and console, not copies
        assert all(
            defaults is cluster.defaults and console is cluster.console
            for _, _, defaults, console in backend.forced
        )
    finally:
        cluster.close_connections()


def test_run_command_executes_through_the_backend_and_collects_results():
    # History: run_command() dispatches the prepared command per enabled
    # host and keys each host's summary by host in the return value.
    backend = _FakeBackend(results={"huey.test": b"huey output", "dewey.test": b"dewey output"})
    cluster = _cluster(backend)
    result = cluster.run_command("uname -a")
    assert sorted((host, cmd) for host, cmd, _ in backend.execs) == [
        ("dewey.test", "uname -a"),
        ("huey.test", "uname -a"),
    ]
    assert result["huey.test"].result.stdout == b"huey output"
    assert result["dewey.test"].result.stdout == b"dewey output"
    cluster.close_connections()


def test_initial_input_is_withheld_from_a_persistent_session():
    # History: run_command() never sends initial_input to a force_tty
    # persistent session - its line discipline would echo the password
    # back into the captured output.
    backend = _FakeBackend(persistent=True)
    cluster = _cluster(backend, hosts=[("switch.test", "192.0.2.20")])
    cluster.run_command("show version", initial_input="hunter2\n")
    assert backend.execs == [("switch.test", "show version", None)]
    cluster.close_connections()


def test_close_connections_closes_sessions_with_the_configured_signoff():
    # History: close_connections() signs off with force_tty.signoff and
    # closes every session the cluster owns.
    backend = _FakeBackend()
    cluster = _cluster(backend, **{"force_tty.signoff": "exit"})
    cluster.close_connections()
    assert sorted(signoff for _, signoff in backend.closes) == ["exit", "exit"]
    assert {id(s) for s, _ in backend.closes} == {id(s) for s in backend.sessions}


def test_paramiko_backend_delegates_to_the_module_functions(monkeypatch):
    # Purpose: ParamikoBackend is the recorded paramiko path - each
    # operation routes to its module function unchanged.
    calls = []
    sentinel = object()

    def record(name, result):
        def fn(*args):
            calls.append((name, args))
            return result

        return fn

    monkeypatch.setattr(ssh, "connection_worker", record("connect", sentinel))
    monkeypatch.setattr(ssh, "exec_command", record("exec", sentinel))
    monkeypatch.setattr(ssh, "_uses_persistent_session", record("persistent", sentinel))
    monkeypatch.setattr(ssh, "close_connection", record("close", sentinel))
    monkeypatch.setattr(ssh, "apply_force_tty", record("force_tty", sentinel))

    backend = ssh.ParamikoBackend()
    assert backend.connect("huey.test", "192.0.2.10", "auth") is sentinel
    assert backend.exec_command("huey.test", "sess", "uname", "quota", None) is sentinel
    assert backend.uses_persistent_session("sess") is sentinel
    backend.close("sess", "exit")
    assert [name for name, _ in calls] == ["connect", "exec", "persistent", "close"]
    assert calls[-1][1] == ("sess", "exit")
    # apply_force_tty routes to its module function like the rest
    assert backend.apply_force_tty("huey", "sess", {}, "console") is sentinel
    assert calls[-1] == ("force_tty", ("huey", "sess", {}, "console"))
    # shutdown() never touches the module functions: Paramiko has nothing
    # back end wide to release
    assert backend.shutdown() is None


def test_shell_loop_command_line_reaches_the_transport_seam(monkeypatch):
    # History: a recorded command line runs through the cluster onto the
    # back end. The playback path ends without closing (the nested
    # *playback contract pinned in test_shell_loop), so this asserts only
    # the dispatch effect.
    backend = _FakeBackend()
    cluster = _cluster(backend, hosts=[("huey.test", "192.0.2.10")])
    monkeypatch.setattr(shell_mod, "command_listeners", [])
    shell_mod.shell(
        cluster,
        logdir=None,
        playbackfile=iter(["uname -n\n"]),
        defaults=config.load_default_settings(),
    )
    assert backend.execs == [("huey.test", "uname -n", None)]


def test_close_connections_shuts_the_backend_down_after_its_sessions():
    # History: close_connections() releases back end wide resources (the
    # Mitogen broker) once every session is closed, through shutdown().
    backend = _FakeBackend()
    cluster = _cluster(backend)
    cluster.close_connections()
    assert backend.shutdowns == 1


def test_transport_backend_setting_selects_the_sessions_back_end():
    # Purpose: the opt-in is a setting, paramiko stays the default, and the
    # session's keepalive reaches the back end that must apply it.
    assert isinstance(ssh.backend_from_defaults({}), ssh.ParamikoBackend)
    assert isinstance(
        ssh.backend_from_defaults({"transport_backend": "paramiko"}), ssh.ParamikoBackend
    )
    backend = ssh.backend_from_defaults(
        {"transport_backend": "mitogen", "keepalive": "180", "ssh_config": "/tmp/ssh_config"}
    )
    assert isinstance(backend, mb.MitogenBackend)
    assert backend.keepalive == 180
    # The file RadSSH resolved is the file the spawned ssh reads (-F), so a
    # blank setting means no config file rather than ssh's own default
    assert backend.ssh_config == "/tmp/ssh_config"
    assert ssh.backend_from_defaults({"transport_backend": "mitogen"}).ssh_config == ""


def test_transport_backend_rejects_an_unknown_back_end():
    with pytest.raises(ValueError, match="paramiko or mitogen"):
        ssh.backend_from_defaults({"transport_backend": "telnet"})


def test_a_missing_optional_back_end_names_the_install_command(monkeypatch):
    # Purpose: opting in without the extra says what to install instead of
    # a bare ModuleNotFoundError from inside the import.
    monkeypatch.setitem(sys.modules, "mitogen", None)
    monkeypatch.delitem(sys.modules, "radssh.mitogen_backend", raising=False)
    with pytest.raises(ValueError, match=r"horseradssh\[mitogen\]"):
        ssh.backend_from_defaults({"transport_backend": "mitogen"})


def test_an_injected_backend_beats_the_setting():
    # History: an API caller's backend= wins over transport_backend in the
    # defaults it also supplied.
    backend = _FakeBackend()
    cluster = _cluster(backend, **{"transport_backend": "mitogen"})
    try:
        assert cluster.backend is backend
    finally:
        cluster.close_connections()


def test_is_session_tells_a_session_from_a_parked_failure():
    # Purpose: the introspection seam's only discriminator.
    # History: connections[] holds an established session, an Exception
    # (failed or Ctrl-C-aborted connect), or a raw socket
    # (tunnel_connections).
    backend = _FakeBackend()
    cluster = _cluster(backend, hosts=[("huey.test", "192.0.2.10")])
    try:
        assert ssh.is_session(cluster.connections["huey.test"])
        assert not ssh.is_session(Exception("Failed to connect/Ctrl-C"))
        assert not ssh.is_session("192.0.2.10")
    finally:
        cluster.close_connections()


def test_a_healthy_session_reports_ready_in_every_introspection_readout():
    # History: status/summary/retry each keyed on isinstance(paramiko),
    # which filed any other back end's healthy session as a failed connect.
    backend = _FakeBackend()
    cluster = _cluster(backend)
    try:
        assert cluster.connection_summary() == (2, 0, 0, 0, 0)
        assert cluster.unhealthy_connections() == []
        assert cluster.unhealthy_connections(transient_only=True) == []
        assert cluster.failure_reasons() == {}
        rows = dict(cluster.status())
        assert "Authenticated as tester to 192.0.2.10" in rows["huey.test"]
        assert "Authenticated as tester to 192.0.2.11" in rows["dewey.test"]
    finally:
        cluster.close_connections()


def test_a_dead_session_counts_as_dropped_and_stays_retryable():
    backend = _FakeBackend()
    cluster = _cluster(backend)
    try:
        cluster.connections["huey.test"].active = False
        assert cluster.connection_summary() == (1, 0, 0, 0, 1)
        assert cluster.failure_reasons() == {"ConnectionClosed": 1}
        # A dead session lost the transport, which is worth another attempt
        assert cluster.unhealthy_connections(transient_only=True) == ["huey.test"]
        assert "Not connected" in dict(cluster.status())["huey.test"]
    finally:
        cluster.close_connections()


def test_a_live_unauthenticated_session_is_not_a_retry_candidate():
    # History: transient retries skip a live session - retrying a credential
    # rejection hammers the server without ever fixing it.
    backend = _FakeBackend()
    cluster = _cluster(backend)
    try:
        cluster.connections["huey.test"].authenticated = False
        assert cluster.connection_summary() == (1, 0, 1, 0, 0)
        assert cluster.failure_reasons() == {"NotAuthenticated": 1}
        assert cluster.unhealthy_connections() == ["huey.test"]
        assert cluster.unhealthy_connections(transient_only=True) == []
        assert "not authenticated" in dict(cluster.status())["huey.test"]
    finally:
        cluster.close_connections()


def test_reauth_redials_only_the_sessions_that_need_it(monkeypatch):
    # Purpose: *auth must not disturb a session that is already up.
    # History: reauth() skips authenticated sessions and closes the rest
    # before redialing through the backend.
    backend = _FakeBackend()
    cluster = _cluster(backend)
    monkeypatch.setattr(cluster, "_resolve_hostname", lambda hostname: hostname)
    try:
        stale = cluster.connections["dewey.test"]
        stale.authenticated = False
        cluster.reauth(None)
        # huey stayed authenticated: never reconnected, never closed
        assert [host for host, _ in backend.connects] == [
            "huey.test",
            "dewey.test",
            "dewey.test",
        ]
        assert stale.closed
        healthy = cluster.connections["huey.test"]
        assert not healthy.closed
    finally:
        cluster.close_connections()


def test_replacing_a_stale_session_closes_it_first():
    # History: _submit_connects() closes what it is about to replace, or
    # the old session's resources outlive the reconnect.
    backend = _FakeBackend()
    cluster = _cluster(backend)
    try:
        stale = cluster.connections["huey.test"]
        cluster._submit_connects(["huey.test"], cluster.auth)
        assert stale.closed
        cluster.update_connections()
        assert cluster.connections["huey.test"] is not stale
    finally:
        cluster.close_connections()


def test_a_lent_session_is_not_closed_by_the_borrowing_cluster():
    # History: _borrowed records the sessions a hostlist lent in, and
    # close_connections() leaves those to their owner.
    lender_backend = _FakeBackend()
    lender = _cluster(lender_backend, hosts=[("huey.test", "192.0.2.10")])
    session = lender.connections["huey.test"]
    borrower_backend = _FakeBackend()
    borrower = ssh.Cluster(
        [("huey.test", session)],
        console=RadSSHConsole(formatter=monochrome),
        defaults={"ssh_config": ""},
        backend=borrower_backend,
    )
    try:
        assert borrower.connections["huey.test"] is session
        borrower.close_connections()
        assert borrower_backend.closes == []
    finally:
        lender.close_connections()
    assert len(lender_backend.closes) == 1


def test_prep_command_reads_the_sessions_own_far_end_and_version():
    # History: %ip%/%ssh_version% were guarded by isinstance(paramiko),
    # which answered 0.0.0.0 / No Connection for every other back end.
    backend = _FakeBackend()
    cluster = _cluster(backend, hosts=[("huey.test", "192.0.2.10")])
    try:
        assert cluster.prep_command("echo %ip%", "huey.test") == "echo 192.0.2.10"
        assert cluster.prep_command("echo %ssh_version%", "huey.test") == "echo TestSSH-1.0"
    finally:
        cluster.close_connections()


def test_drop_without_args_keeps_an_authenticated_session(capsys):
    # History: *drop with no arguments drops disabled and unauthenticated
    # connections - a healthy session of any back end is neither.
    backend = _FakeBackend()
    cluster = _cluster(backend)
    cluster.connections["dewey.test"].authenticated = False
    try:
        star_drop(cluster, None, "*drop")
        assert "huey.test" in cluster.connections
        assert "dewey.test" not in cluster.connections
        assert "Dropping 1 disabled/unauthenticated connections" in capsys.readouterr().out
    finally:
        cluster.close_connections()
