"""The transport back end seam.

Cluster connects, executes, and closes through an injected TransportBackend
(docs/TODO.md's optional back end plugs in at this interface). These tests
drive a real Cluster against a recording back end; the paramiko functions
themselves keep their own tests in test_ssh.py.
"""

import radssh.config as config
import radssh.shell as shell_mod
import radssh.ssh as ssh
from radssh.console import RadSSHConsole, monochrome

HOSTS = [("huey.test", "192.0.2.10"), ("dewey.test", "192.0.2.11")]


class _FakeSession:
    """A back end's session object, as update_connections() reads it."""

    def __init__(self, host):
        self.host = host
        self.remote_version = "TestSSH-1.0"
        self.keepalives = []

    def is_authenticated(self):
        return True

    def is_active(self):
        return True

    def set_keepalive(self, interval):
        self.keepalives.append(interval)


class _FakeBackend:
    """Records the four dispatch-job calls and serves canned results."""

    def __init__(self, results=None, persistent=False):
        self.connects = []
        self.execs = []
        self.closes = []
        self.sessions = []
        self.results = results or {}
        self.persistent = persistent

    def connect(self, host, conn, auth, sshconfig=None):
        session = _FakeSession(host)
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

    backend = ssh.ParamikoBackend()
    assert backend.connect("huey.test", "192.0.2.10", "auth") is sentinel
    assert backend.exec_command("huey.test", "sess", "uname", "quota", None) is sentinel
    assert backend.uses_persistent_session("sess") is sentinel
    backend.close("sess", "exit")
    assert [name for name, _ in calls] == ["connect", "exec", "persistent", "close"]
    assert calls[-1][1] == ("sess", "exit")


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
