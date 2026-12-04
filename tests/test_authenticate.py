"""authenticate() must stop trying methods once one has succeeded.

The password branch breaks on its first attempt's success, but not after
the default-password attempt or the interactive prompt loop succeeds — so
with a preferredauthentications list that names another method after
password, the loop re-ran auth against an already-authenticated transport.
Paramiko has no guard there, and a raised SSHException would surface as a
failed connection for a host that actually authenticated.
"""

import paramiko

from radssh.authmgr import AuthManager, PlainText


class _StubTransport:
    """Just enough transport surface for AuthManager.authenticate/try_auth."""

    def __init__(self):
        self.auth_password_calls = 0
        self.name = "stubhost"

    def is_active(self):
        return True

    def is_authenticated(self):
        return self.auth_password_calls > 0

    def auth_password(self, username, password):
        self.auth_password_calls += 1
        # Paramiko returns the list of methods permitted for the next step;
        # an empty list is the normal case and ends try_auth's retry loop.
        return []

    def getpeername(self):
        return ("198.51.100.5", 22)


class _RejectingTransport(_StubTransport):
    """Accepts nothing: every password attempt fails."""

    def is_authenticated(self):
        return False

    def auth_password(self, username, password):
        self.auth_password_calls += 1
        raise paramiko.AuthenticationException("no")


def _manager():
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    # No filtered passwords: self.passwords stays empty, so the first
    # try_auth call fails and the default-password attempt is what succeeds
    auth.add_password(PlainText("default-secret"))
    return auth


_SSH_CONFIG = {
    # password first, keyboard-interactive after it: both map to the same
    # password branch, which is exactly where the missing break lived
    "preferredauthentications": ["password", "keyboard-interactive"],
    "batchmode": "no",
}


def test_authenticate_stops_after_the_default_password_succeeds():
    transport = _StubTransport()
    result = _manager().authenticate(transport, dict(_SSH_CONFIG))
    assert result == "default-secret"  # the credential that worked, not just truthy:
    # authenticate() returns None on failure, the successful secret on success
    # Exactly one exchange: no re-auth attempt on a live session
    assert transport.auth_password_calls == 1


def test_authenticate_walks_every_method_while_auth_is_failing(monkeypatch):
    # The retry loop prompts interactively once the default password fails;
    # answer it instead of blocking on a real prompt
    monkeypatch.setattr("radssh.authmgr.user_password", lambda prompt: "guess")
    transport = _RejectingTransport()
    result = _manager().authenticate(transport, dict(_SSH_CONFIG))
    assert not result
    # Both configured methods were tried (the point of ordering them)
    assert transport.auth_password_calls >= 2


def test_auth_none_uses_the_ssh_config_user():
    # auth_none must use the ssh_config user ("User bob"): passing the
    # shell's default user on a server that accepts the none method logs
    # in as the wrong identity and reports success for it.
    class _NoneAcceptingTransport(_StubTransport):
        def __init__(self):
            super().__init__()
            self.auth_none_calls = []

        def auth_none(self, username):
            self.auth_none_calls.append(username)
            return []  # no raise: the server accepted "none"

    auth = AuthManager("tester", auth_file=None, try_auth_none=True)
    transport = _NoneAcceptingTransport()
    sshconfig = dict(_SSH_CONFIG, user="bob")
    assert auth.authenticate(transport, sshconfig)
    assert transport.auth_none_calls == ["bob"]


def test_try_auth_filters_match_the_tunneled_target_not_the_jump_host():
    # An authfile filter scopes a password to the TARGET's network:
    # getpeername() on a tunneled Transport reports the jump host's
    # socket, which would match the wrong side - a target-scoped password
    # skipped, a network-scoped one offered elsewhere.
    class _TunneledTransport(_StubTransport):
        def __init__(self):
            super().__init__()
            self.passwords = []
            self.radssh_peer = ("192.0.2.7", 22)  # stamped configured target

        def getpeername(self):
            return ("203.0.113.9", 22)  # the jump host's socket

        def auth_password(self, username, password):
            self.passwords.append((username, password))
            return []  # no further password stage

    transport = _TunneledTransport()
    auth = AuthManager("tester", auth_file=None)
    candidates = [("192.0.2.*", "target-secret"), ("203.0.113.*", "jump-secret")]
    auth.try_auth(transport, candidates, as_password=True, auth_user="bob")
    # The target's filter matched; the jump-scoped password never went out
    assert transport.passwords == [("bob", "target-secret")]


def test_try_auth_hostname_peer_falls_through_to_name_matching():
    # parse_address ran OUTSIDE the ValueError handler: a hostname peer
    # (tunneled radssh_peer, or a ProxyCommand socket reporting "unknown")
    # raised straight out of try_auth and aborted authentication whenever
    # any authfile entry had a host filter.
    class _HostnamePeerTransport(_StubTransport):
        def __init__(self):
            super().__init__()
            self.passwords = []
            self.radssh_peer = ("bastion.example.org", 22)

        def auth_password(self, username, password):
            self.passwords.append((username, password))
            return []

    transport = _HostnamePeerTransport()
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    # Network filter first: it cannot match a peer that never parsed as an
    # IP, so it must skip (fail closed) rather than crash or offer.
    candidates = [("198.51.100.*", "net-only"), ("stub*", "name-match")]
    auth.try_auth(transport, candidates, as_password=True, auth_user="bob")
    assert transport.passwords == [("bob", "name-match")]


_AGENT_SSH_CONFIG = {
    # publickey only: no password branch, no IdentityFile loop (the list is
    # explicitly empty so a real ~/.ssh/id_rsa on the test machine never
    # enters the picture), and agent keys are the last candidate tried
    "preferredauthentications": ["publickey"],
    "identityfile": [],
    "identitiesonly": "no",
    "pubkeyauthentication": "yes",
    "batchmode": "yes",
}


def test_agent_path_uses_one_shared_connection(monkeypatch):
    # The old code tested the agent connection for truthiness - always
    # true, bool(paramiko.Agent()) ignores SSH_AUTH_SOCK - then opened it
    # through the property AND constructed a second Agent per host to use
    # and close: two sockets per host at max_threads, on a machine that
    # might have no agent at all.
    opened = []

    class _FakeAgent:
        def __init__(self):
            opened.append(self)
            self.get_keys_calls = 0

        def __bool__(self):
            return True

        def get_keys(self):
            self.get_keys_calls += 1
            return [object()]  # not a PKey: try_auth logs and skips it

    monkeypatch.setattr(paramiko, "Agent", _FakeAgent)
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/fake-agent.sock")
    auth = _manager()
    auth.authenticate(_StubTransport(), dict(_AGENT_SSH_CONFIG))
    assert len(opened) == 1  # one shared connection, not one per host
    assert opened[0].get_keys_calls == 1


def test_agent_path_builds_nothing_when_ssh_auth_sock_is_unset(monkeypatch):
    # agent_available short-circuits on the environment: with no
    # SSH_AUTH_SOCK the property must never be consulted (it would open
    # an Agent just to be asked whether an agent exists).
    opened = []

    class _BombAgent:
        def __init__(self):
            opened.append(self)
            raise AssertionError("Agent constructed with SSH_AUTH_SOCK unset")

    monkeypatch.setattr(paramiko, "Agent", _BombAgent)
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    auth = _manager()
    auth.authenticate(_StubTransport(), dict(_AGENT_SSH_CONFIG))
    assert opened == []
