"""GSSAPI (Kerberos) authentication: opt-in wiring and clean degradation.

End-to-end GSSAPI needs a KDC, which the test suite does not have; these
tests cover what can be verified without one: feature detection against the
installed Paramiko, the opt-in gate, the attempt itself against a fake
transport, and the fall-through when it is unavailable.
"""

import logging

import paramiko
import pytest

from radssh.authmgr import AuthManager, gssapi_unavailable
from radssh.config import load_default_settings
from radssh.console import RadSSHConsole, monochrome
from radssh.ssh import Cluster

BATCH = {"identityfile": [], "identitiesonly": "yes", "batchmode": "yes"}


class FakeTransport:
    """Just enough Transport for AuthManager.authenticate"""

    def __init__(self, allowed):
        self.name = "host.example.org"
        self.auth_handler = None
        self.allowed = allowed
        self.gss_calls = []

    def is_authenticated(self):
        return False

    def is_active(self):
        return True

    def auth_none(self, user):
        raise paramiko.BadAuthenticationType("nope", self.allowed)

    def set_gss_host(self, gss_host, trust_dns=True, gssapi_requested=True):
        self.gss_calls.append(("host", gss_host))

    def auth_gssapi_with_mic(self, username, gss_host, gss_deleg_creds):
        self.gss_calls.append(("auth", username, gss_host, gss_deleg_creds))
        return []


def make_manager(**kwargs):
    return AuthManager(default_user="u", auth_file=None, try_auth_none=True, **kwargs)


def test_unavailable_reason_reflects_installed_paramiko():
    reason = gssapi_unavailable()
    if int(paramiko.__version__.split(".")[0]) >= 5:
        # Paramiko 5.0.0 removed GSSAPI outright: the provider cannot matter
        assert reason is not None
        assert "5.0.0" in reason
    elif reason is None:
        pytest.skip("GSSAPI provider present; skip path not reachable here")
    else:
        assert "gssapi" in reason


def test_gssapi_disabled_never_attempts_even_when_listed(monkeypatch):
    # Availability is irrelevant when the setting is off
    monkeypatch.setattr("radssh.authmgr.gssapi_unavailable", lambda: None)
    manager = make_manager(gssapi=False)
    t = FakeTransport(["gssapi-with-mic", "publickey", "password"])
    sshconfig = dict(BATCH, preferredauthentications=["gssapi-with-mic", "password"])
    assert not manager.authenticate(t, sshconfig)
    assert t.gss_calls == []


def test_gssapi_unavailable_warns_and_continues(monkeypatch, caplog):
    monkeypatch.setattr("radssh.authmgr.gssapi_unavailable", lambda: "no GSSAPI here")
    manager = make_manager(gssapi=True)
    t = FakeTransport(["gssapi-with-mic", "publickey", "password"])
    with caplog.at_level(logging.WARNING, logger="radssh.auth"):
        assert not manager.authenticate(t, dict(BATCH))
    assert t.gss_calls == []
    assert "no GSSAPI here" in caplog.text


def test_gssapi_attempt_runs_and_reports_success(monkeypatch):
    monkeypatch.setattr("radssh.authmgr.gssapi_unavailable", lambda: None)
    manager = make_manager(gssapi=True)
    t = FakeTransport(["gssapi-with-mic", "publickey", "password"])
    sshconfig = dict(BATCH, hostname="kerberos.example.org")
    assert manager.authenticate(t, sshconfig)
    # Host name comes from ssh_config's HostName; delegation off (OpenSSH default)
    assert t.gss_calls == [
        ("host", "kerberos.example.org"),
        ("auth", "u", "kerberos.example.org", False),
    ]


def test_gssapi_failure_falls_through_to_other_methods(monkeypatch):
    monkeypatch.setattr("radssh.authmgr.gssapi_unavailable", lambda: None)
    manager = make_manager(gssapi=True)

    def reject(username, gss_host, gss_deleg_creds):
        raise paramiko.AuthenticationException("no kerberos ticket")

    t = FakeTransport(["gssapi-with-mic", "password"])
    t.auth_gssapi_with_mic = reject
    # batchmode keeps the password path silent; the point is that the
    # rejection did not escape authenticate() and the host-name step ran
    assert not manager.authenticate(t, dict(BATCH))
    assert t.gss_calls == [("host", t.name)]


def test_gss_host_falls_back_to_connection_label(monkeypatch):
    monkeypatch.setattr("radssh.authmgr.gssapi_unavailable", lambda: None)
    manager = make_manager(gssapi=True)
    t = FakeTransport(["gssapi-with-mic"])
    assert manager.authenticate(t, dict(BATCH))
    assert t.gss_calls[0] == ("host", t.name)


def test_default_settings_disable_gssapi():
    assert load_default_settings()["gssapi"] == "off"


def test_cluster_defaults_turn_gssapi_on_for_auth_manager():
    console = RadSSHConsole(formatter=monochrome)
    cluster = Cluster([], console=console, defaults={"ssh_config": "", "gssapi": "on"})
    assert cluster.auth.gssapi is True


def test_cluster_defaults_do_not_force_gssapi_off():
    console = RadSSHConsole(formatter=monochrome)
    auth = make_manager(gssapi=True)
    cluster = Cluster([], auth=auth, console=console, defaults={"ssh_config": "", "gssapi": "off"})
    assert cluster.auth.gssapi is True
