"""Regression tests for radssh.ssh: prompt read and Cluster construction.

The defects these cover only surfaced on a slow host (prompt-read timeout),
an interrupt during connection setup, or an API caller supplying partial or
no settings — paths the interactive shell never takes.
"""

import threading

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
