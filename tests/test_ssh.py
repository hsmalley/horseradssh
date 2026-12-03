"""Regression tests for radssh.ssh: prompt read and Cluster construction.

The defects these cover only surfaced on a slow host (prompt-read timeout),
an interrupt during connection setup, or an API caller supplying partial or
no settings — paths the interactive shell never takes.
"""

import threading
from types import SimpleNamespace

import paramiko
import pytest

import radssh.ssh as ssh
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
    # recv() returning only blank lines used to raise TypeError here too
    # (str delimiter on bytes), which nothing caught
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
    # output_mode, although api.md documents `defaults` as optional/merged
    settings = {"output_mode": "off", "ssh_config": ""}
    cluster = ssh.Cluster([], defaults=settings)
    try:
        assert cluster.defaults is settings
        assert cluster.defaults["output_mode"] == "off"
        assert cluster.defaults["max_threads"]
        assert "character_encoding" in cluster.defaults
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
    # run_command must give up loudly instead of spinning forever. The old
    # catch-all logged and looped, which turned any persistent bug in the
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
            return ("10.0.0.9", 22)

    cluster = ssh.Cluster(
        [], console=RadSSHConsole(formatter=monochrome), defaults={"ssh_config": ""}
    )
    try:
        cluster.connections = {"node1": _SilentTransport()}
        # Pre-fix: remote_version None went straight into replace() and raised
        assert cluster.prep_command("echo %ssh_version%", "node1") == "echo No Connection"
    finally:
        cluster.close_connections()
