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
        return ("10.0.0.5", 22)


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
    # — the path that used to fall through to the next auth method.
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
    assert result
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
