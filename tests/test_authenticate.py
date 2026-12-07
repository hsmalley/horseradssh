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


# --- mutation-audit survivors: AuthManager.authenticate -------------------
# 124 survivors: 109 killed by the tests below, 15 equivalents named so
# nobody re-chases them - False->None on key-flow as_password (both
# falsy), allow_prompt at sites that never import a key (loaded keys are
# PKey objects; passwords never import; the loaded-keys call's argument
# is dead), setdefault's omitted default (setdefault(k) IS
# setdefault(k, None)), password_prompted's falsy init, save_banner's
# initial value (overwritten before read), the batchmode=="yes" gate
# defaults (any non-yes compares alike), and password = "" for None in
# the retry wipe.

from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402


class _RecordingRejector(_RejectingTransport):
    """Rejects like _RejectingTransport but records who was asked."""

    def __init__(self):
        super().__init__()
        self.attempts = []

    def auth_password(self, username, password):
        self.attempts.append((username, password))
        super().auth_password(username, password)  # raises


class _KeyTransport(_StubTransport):
    """Records publickey attempts; authenticates once one is accepted."""

    def __init__(self, accept_pubkey=False):
        super().__init__()
        self.pubkey_calls = []
        self.accept_pubkey = accept_pubkey
        self._done = False  # authenticated BY an attempt, never up front

    def auth_publickey(self, username, key):
        self.pubkey_calls.append((username, key))
        if self.accept_pubkey:
            self._done = True
        return []

    def is_authenticated(self):
        return self._done or super().is_authenticated()


def _no_prompt(prompt):
    raise AssertionError(f"unexpected prompt: {prompt}")


@pytest.mark.parametrize(
    "sshconfig, expected_user",
    [(None, "tester"), ({"user": "bob"}, "bob")],
)
def test_authenticate_password_prompt_names_the_configured_user(
    sshconfig, expected_user, monkeypatch, tmp_path, capsys, caplog
):
    # The interactive round with every optional key at its default: no
    # sshconfig at all must behave like {}, the default preferred list must
    # still reach the password branch, the prompt names the user actually
    # authenticating, a failed guess is reported, and an absent
    # NumberOfPasswordPrompts never logs the invalid-value warning
    prompts = []
    monkeypatch.setattr("radssh.authmgr.user_password", lambda p: prompts.append(p) or "guess")
    monkeypatch.setenv("HOME", str(tmp_path))  # default identity scan sees nothing
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    transport = _RecordingRejector()
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    if sshconfig is None:
        auth.authenticate(transport)
    else:
        auth.authenticate(transport, dict(sshconfig))
    expected = f"Please enter a password for ({expected_user}@stubhost) :"
    # three prompts: the default NumberOfPasswordPrompts is 3
    assert prompts == [expected] * 3
    assert (expected_user, "guess") in transport.attempts
    out = capsys.readouterr().out
    # the message the operator sees, line-exact: an XX-wrapped variant
    # still contains it as a substring but is not the line
    assert any(line == "Password incorrect" for line in out.splitlines())
    assert not any("Invalid NumberOfPasswordPrompts" in r.getMessage() for r in caplog.records)


def test_authenticate_saves_and_restores_the_banner_across_auth_attempts(monkeypatch):
    # The paramiko #432 workaround: auth_none captures the server banner,
    # the next auth attempt clears auth_handler.banner, and the tail of
    # authenticate restores it - including on the already-prompted exit
    # that a return-inside-the-loop skips along with the restore
    class _BannerTransport(_StubTransport):
        def __init__(self):
            super().__init__()
            self.auth_handler = SimpleNamespace(banner="SSH-2.0-OpenSSH_9.9")

        def auth_none(self, username):
            # both mechanisms advertised: the kbd round must RUN after the
            # password round has prompted (supported comes from
            # allowed_types - listing only password skips kbd as unsupported)
            raise paramiko.BadAuthenticationType("no", ["password", "keyboard-interactive"])

        def auth_password(self, username, password):
            self.auth_handler.banner = None  # what a later attempt does
            raise paramiko.AuthenticationException("no")

    monkeypatch.setattr("radssh.authmgr.user_password", lambda p: "guess")
    transport = _BannerTransport()
    auth = AuthManager("tester", auth_file=None, try_auth_none=True)
    auth.add_password("filtered", filter="*")
    result = auth.authenticate(
        transport,
        {"preferredauthentications": ["password", "keyboard-interactive"]},
    )
    assert not result
    assert transport.auth_handler.banner == "SSH-2.0-OpenSSH_9.9"


def test_authenticate_skips_unsupported_methods_and_returns_the_secret_that_worked(monkeypatch):
    # The server allows only password: publickey must be SKIPPED (a break
    # there stops before any attempt), the filtered secret must go out as
    # a password for the configured user - not the default_user fallback -
    # and the working credential is what authenticate returns
    monkeypatch.setattr("radssh.authmgr.user_password", _no_prompt)

    class _OnlyPassword(_StubTransport):
        def __init__(self):
            super().__init__()
            self.attempts = []
            self.auth_handler = SimpleNamespace(banner=None)

        def auth_none(self, username):
            raise paramiko.BadAuthenticationType("no", ["password"])

        def auth_password(self, username, password):
            self.attempts.append((username, password))
            self.auth_password_calls += 1
            return []

    transport = _OnlyPassword()
    auth = AuthManager("tester", auth_file=None, try_auth_none=True)
    auth.add_password("filtered-secret", filter="*")
    result = auth.authenticate(
        transport,
        {"user": "bob", "preferredauthentications": ["publickey", "password"]},
    )
    assert transport.attempts == [("bob", "filtered-secret")]
    assert result == "filtered-secret"


def test_authenticate_scans_the_default_identity_files_into_deferred_keys(monkeypatch, tmp_path):
    # identityfile unset: the four documented default paths are probed and
    # registered for deferred import - one mutated path string means one
    # file silently never scanned
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir()
    for name in ("id_rsa", "id_ed25519", "id_dsa", "id_ecdsa"):
        (ssh_dir / name).write_text("")
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    auth.authenticate(_StubTransport(), {"preferredauthentications": ["publickey"]})
    assert set(auth.deferred_keys) == {
        str(ssh_dir / name)
        for name in (
            "id_rsa",
            "id_ed25519",
            "id_dsa",
            "id_ecdsa",
        )
    }


def test_authenticate_identity_file_success_names_the_user_and_returns_the_key(tmp_path):
    # A working IdentityFile authenticates as the CONFIGURED user (not the
    # default_user a dropped argument falls back to), and its key is what
    # authenticate returns out of the loop
    key = paramiko.RSAKey.generate(2048)
    identity = tmp_path / "identity"
    key.write_private_key_file(str(identity))
    transport = _KeyTransport(accept_pubkey=True)
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    result = auth.authenticate(
        transport,
        {
            "user": "bob",
            "preferredauthentications": ["publickey"],
            "identityfile": [str(identity)],
        },
    )
    assert [user for user, _ in transport.pubkey_calls] == ["bob"]
    assert isinstance(result, paramiko.PKey)


def test_authenticate_loaded_keys_run_unless_identities_only_says_no(monkeypatch):
    # Loaded authfile keys are offered when identitiesonly is off (the
    # default) and never offered when it is on - the gate's default, key
    # name, and the success break are all pinned by these two rounds
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    key = paramiko.RSAKey.generate(2048)

    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    auth.add_key(key)
    transport = _KeyTransport(accept_pubkey=True)
    result = auth.authenticate(
        transport,
        {"user": "bob", "preferredauthentications": ["publickey"], "identityfile": []},
    )
    assert [user for user, _ in transport.pubkey_calls] == ["bob"]
    assert isinstance(result, paramiko.PKey)

    auth2 = AuthManager("tester", auth_file=None, try_auth_none=False)
    auth2.add_key(key)
    transport2 = _KeyTransport(accept_pubkey=True)
    result2 = auth2.authenticate(
        transport2,
        {
            "user": "bob",
            "preferredauthentications": ["publickey"],
            "identityfile": [],
            "identitiesonly": "yes",
        },
    )
    assert transport2.pubkey_calls == []
    assert result2 is None


@pytest.mark.parametrize(
    "overrides, preferred, secret_leaves",
    [
        ({}, ["keyboard-interactive"], True),
        ({"kbdinteractiveauthentication": "no"}, ["keyboard-interactive"], False),
        ({}, ["password"], True),
        ({"passwordauthentication": "no"}, ["password"], False),
    ],
)
def test_authenticate_auth_method_gates_default_on_and_skip_when_off(
    overrides, preferred, secret_leaves, monkeypatch
):
    # Gate absent -> the branch runs and the universal secret goes out for
    # the configured user; gate = no -> the branch is skipped entirely:
    # no attempt and no prompt (a flipped and/or or renamed gate key lets
    # the secret through anyway)
    prompts = []
    monkeypatch.setattr(
        "radssh.authmgr.user_password",
        lambda p: prompts.append(p) or (_ for _ in ()).throw(AssertionError(f"prompted: {p}")),
    )
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)

    class _AcceptingRecorder(_StubTransport):
        def __init__(self):
            super().__init__()
            self.attempts = []

        def auth_password(self, username, password):
            self.attempts.append((username, password))
            self.auth_password_calls += 1
            return []

    transport = _AcceptingRecorder()
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    auth.add_password("universal-secret")
    config = {"user": "bob", "preferredauthentications": preferred, **overrides}
    auth.authenticate(transport, config)
    if secret_leaves:
        # exact user too: a dropped auth_user lands on the default_user
        # fallback inside try_auth
        assert transport.attempts == [("bob", "universal-secret")]
        assert prompts == []
    else:
        assert transport.attempts == []
        assert prompts == []


def test_authenticate_pubkeyauthentication_no_offers_no_keys(monkeypatch, tmp_path):
    # pubkeyauthentication=no must offer nothing in the publickey round;
    # a renamed gate key re-enables the identity scan and the key offer
    monkeypatch.setattr("radssh.authmgr.user_password", _no_prompt)
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    key = paramiko.RSAKey.generate(2048)
    identity = tmp_path / "identity"
    key.write_private_key_file(str(identity))
    transport = _KeyTransport(accept_pubkey=True)
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    result = auth.authenticate(
        transport,
        {
            "user": "bob",
            "preferredauthentications": ["publickey"],
            "identityfile": [str(identity)],
            "pubkeyauthentication": "no",
        },
    )
    assert transport.pubkey_calls == []
    assert not result  # no branch ran: auth_success keeps its initializer


def test_authenticate_returns_false_when_the_server_allows_nothing():
    # auth_none reports an empty mechanism list: no branch ever assigns
    # auth_success, so the initializer itself is the return value
    class _Nothing(_StubTransport):
        auth_handler = None

        def auth_none(self, username):
            raise paramiko.BadAuthenticationType("no", [])

    auth = AuthManager("tester", auth_file=None, try_auth_none=True)
    result = auth.authenticate(_Nothing(), {"preferredauthentications": ["publickey", "password"]})
    assert result is False


def test_authenticate_bad_numberofpasswordprompts_logs_the_offending_value(monkeypatch, caplog):
    # A garbage NumberOfPasswordPrompts falls back to 3 and says so with
    # the VALUE it could not parse - the log call's message and argument
    # are both pinned
    prompts = []
    monkeypatch.setattr("radssh.authmgr.user_password", lambda p: prompts.append(p) or "guess")
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    transport = _RecordingRejector()
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    auth.authenticate(
        transport,
        {
            "user": "bob",
            "preferredauthentications": ["password"],
            "numberofpasswordprompts": "many",
        },
    )
    assert any(
        r.getMessage() == 'Invalid NumberOfPasswordPrompts "many"; using 3' for r in caplog.records
    )
    assert prompts  # the fallback still ran the prompt round


def test_authenticate_agent_key_authenticates_as_the_configured_user(monkeypatch):
    # The agent round runs its key through auth_publickey for the
    # configured user and returns it on success - an argument that drops
    # or shifts auth_user lands on the default_user fallback instead
    key = paramiko.RSAKey.generate(2048)

    class _FakeAgent:
        def __bool__(self):
            return True

        def get_keys(self):
            return [key]

    monkeypatch.setattr(paramiko, "Agent", _FakeAgent)
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/fake-agent.sock")
    transport = _KeyTransport(accept_pubkey=True)
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    result = auth.authenticate(
        transport,
        {"user": "bob", "preferredauthentications": ["publickey"], "identityfile": []},
    )
    assert [user for user, _ in transport.pubkey_calls] == ["bob"]
    assert isinstance(result, paramiko.PKey)


def test_authenticate_a_preset_user_password_skips_the_prompt(monkeypatch):
    # default_passwords[auth_user] is a known secret: the retry loop must
    # use it without prompting (a None from the wrong table key asks the
    # operator instead)
    monkeypatch.setattr("radssh.authmgr.user_password", _no_prompt)
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    transport = _StubTransport()
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    auth.default_passwords["bob"] = PlainText("usersecret")
    result = auth.authenticate(transport, {"user": "bob", "preferredauthentications": ["password"]})
    assert result == "usersecret"


def test_authenticate_allow_prompt_gates_the_passphrase_prompt(monkeypatch, tmp_path):
    # allow_prompt is consumed at the identity-import site: absent
    # batchmode the passphrase is asked for and the key loads; batchmode=yes
    # never asks and offers no key. The kwarg's value, its presence, and
    # the batchmode gate's key names all decide whether the prompt happens.
    key = paramiko.RSAKey.generate(2048)
    identity = tmp_path / "identity"
    key.write_private_key_file(str(identity), password="realpass")
    prompts = []
    monkeypatch.setattr("radssh.authmgr.user_password", lambda p: prompts.append(p) or "realpass")
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    base = {
        "user": "bob",
        "preferredauthentications": ["publickey"],
        "identityfile": [str(identity)],
    }

    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    transport = _KeyTransport(accept_pubkey=True)
    auth.authenticate(transport, dict(base))
    assert len(prompts) == 1
    assert prompts[0].startswith("Enter passphrase for private key")
    assert [user for user, _ in transport.pubkey_calls] == ["bob"]

    prompts.clear()
    auth2 = AuthManager("tester", auth_file=None, try_auth_none=False)
    transport2 = _KeyTransport(accept_pubkey=True)
    auth2.authenticate(transport2, dict(base, batchmode="yes"))
    assert prompts == []
    assert transport2.pubkey_calls == []


# --- mutation-audit survivors: AuthManager.try_auth -----------------------
# 70 survivors: 6 were already dead from the authenticate-round tests
# above; the tests below kill the rest. Equivalents, named so nobody
# re-chases them: as_password's signature default (every caller passes it
# positionally), allow_prompt's signature default (the three calls that omit
# it take password paths that never import a key - the default is dead), the
# "*" filter mutation (a star passes every filter tier anyway: the glob
# parser raises into network parse raises into fnmatch(name, "*") -> True),
# and _importKey's logger argument (every logger call in _importKey is
# `if logger:`-guarded by design, so logger=None only skips diagnostics).


def test_try_auth_defaults_to_the_managers_user():
    # No auth_user argument: the candidate goes out as default_user, never
    # as the None the fallback mutation leaves behind
    calls = []

    class T:
        def is_active(self):
            return True

        def getpeername(self):
            return ("198.51.100.5", 22)

        def is_authenticated(self):
            return bool(calls)

        def auth_password(self, username, password):
            calls.append((username, password))
            return []

    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    result = auth.try_auth(T(), [("*", "secret")], as_password=True)
    assert calls == [("tester", "secret")]
    assert result == "secret"


def test_try_auth_reports_a_dropped_remote(caplog):
    # A dead transport stops the walk with its own logged reason and None
    import logging

    class T:
        def is_active(self):
            return False

    caplog.set_level(logging.ERROR, logger="radssh.auth")
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    result = auth.try_auth(T(), [("*", "x")], as_password=True, auth_user="bob")
    assert result is None
    assert any(
        r.name == "radssh.auth" and r.getMessage() == "Remote dropped connection"
        for r in caplog.records
    )


@pytest.mark.parametrize(
    "peer, first_filter",
    [
        # three tiers of filter miss, one per continue site
        (("198.51.100.5", 22), "192.0.2.*"),  # network glob miss
        (("bastion.example.org", 22), "nowhere*"),  # unparseable peer: name AND peer miss
        (("198.51.100.5", 22), "web1*"),  # glob and network miss, name miss
        (("198.51.100.5", 22), "192.0.2.0/24"),  # network-form miss: ip not in net
    ],
)
def test_try_auth_filter_misses_skip_to_the_next_candidate(peer, first_filter):
    # a non-matching filter SKIPS to the next candidate - a break here
    # stops the walk before the candidate that would have matched
    class T:
        name = "otherhost"

        def __init__(self):
            self.calls = []

        def is_active(self):
            return True

        def getpeername(self):
            return peer

        def is_authenticated(self):
            return bool(self.calls)

        def auth_password(self, username, password):
            self.calls.append((username, password))
            return []

    t = T()
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    auth.try_auth(
        t, [(first_filter, "skipme"), ("*", "take-me")], as_password=True, auth_user="bob"
    )
    assert t.calls == [("bob", "take-me")]


def test_try_auth_unusable_password_value_is_logged_and_skipped(caplog):
    # A value whose str() raises is logged with the failure and the value's
    # repr, and the walk continues to the next candidate
    import logging

    class BadStr:
        def __str__(self):
            raise RuntimeError("boom")

    class T:
        def __init__(self):
            self.calls = []

        def is_active(self):
            return True

        def getpeername(self):
            return ("198.51.100.5", 22)

        def is_authenticated(self):
            return bool(self.calls)

        def auth_password(self, username, password):
            self.calls.append((username, password))
            return []

    t = T()
    caplog.set_level(logging.DEBUG, logger="radssh.auth")
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    auth.try_auth(t, [("*", BadStr()), ("*", "good")], as_password=True, auth_user="bob")
    assert t.calls == [("bob", "good")]
    bad = [
        r.getMessage()
        for r in caplog.records
        if r.name == "radssh.auth"
        and r.getMessage().startswith("Unusable password value (boom): [")
    ]
    assert len(bad) == 1
    assert "BadStr object" in bad[0]


def test_try_auth_password_attempt_logs_mask_and_peer(caplog):
    # The debug line masks the secret per character and names the peer's
    # address - not its port, not None, not an unmasked byte
    import logging

    secret = "hunter2xyz"

    class T:
        name = "stubhost"

        def is_active(self):
            return True

        def getpeername(self):
            return ("198.51.100.5", 22)

        def is_authenticated(self):
            return True

        def auth_password(self, username, password):
            return []

    caplog.set_level(logging.DEBUG, logger="radssh.auth")
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    auth.try_auth(T(), [("*", secret)], as_password=True, auth_user="bob")
    # Pre-fix: the mask length WAS the password's length - a (weak) oracle
    # on the secret in the logs; the log shows a constant now (F-012)
    expected = "Trying password (<hidden>) for 198.51.100.5"
    assert any(r.name == "radssh.auth" and r.getMessage() == expected for r in caplog.records)


def test_try_auth_bounds_a_server_that_keeps_offering_password(caplog):
    # The Force10 quirk: retry while the server keeps saying "password" -
    # but bounded to four rounds, then a warning naming the user, then None
    import logging

    class T:
        def __init__(self):
            self.calls = []

        def is_active(self):
            return True

        def getpeername(self):
            return ("198.51.100.5", 22)

        def is_authenticated(self):
            return False  # never accepts: the bound is what is under test

        def auth_password(self, username, password):
            self.calls.append((username, password))
            return ["password"]  # perpetual second stage

    t = T()
    caplog.set_level(logging.WARNING, logger="radssh.auth")
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    result = auth.try_auth(t, [("*", "pw")], as_password=True, auth_user="bob")
    assert len(t.calls) == 4
    assert result is None
    assert any(
        r.name == "radssh.auth"
        and r.getMessage()
        == "Server still offered a password stage after 4 rounds for bob; "
        "giving up on this password"
        for r in caplog.records
    )


def test_try_auth_key_attempt_logs_key_and_offers_the_real_key(caplog):
    # The key path in one pass: the debug line names the key repr and the
    # peer address, the REAL key object reaches auth_publickey for the
    # requesting user, and the key is what a success returns
    import logging

    key = paramiko.RSAKey.generate(2048)

    class T:
        def __init__(self):
            self.pubkey_calls = []

        def is_active(self):
            return True

        def is_authenticated(self):
            return bool(self.pubkey_calls)

        def auth_publickey(self, username, k):
            self.pubkey_calls.append((username, k))

        def getpeername(self):
            return ("198.51.100.5", 22)

    t = T()
    caplog.set_level(logging.DEBUG, logger="radssh.auth")
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    result = auth.try_auth(t, [(None, key)])
    assert t.pubkey_calls == [("tester", key)]  # identity: real key, default user
    assert result is key
    assert any(
        r.name == "radssh.auth"
        and r.getMessage().startswith("Trying private key (")
        and "RSA" in r.getMessage()  # stable across paramiko 4/5 repr styles
        and r.getMessage().endswith(") for 198.51.100.5")
        for r in caplog.records
    )


def test_try_auth_logs_and_skips_a_key_that_never_loaded(tmp_path, caplog):
    # A deferred path whose import fails is logged WITH the path and the
    # import's reason - never (None) - and the walk returns None instead
    # of offering it
    import logging

    broken = tmp_path / "id_broken"
    broken.write_text("not a key at all\n")

    class T:
        def __init__(self):
            self.pubkey_calls = []

        def is_active(self):
            return True

        def is_authenticated(self):
            return bool(self.pubkey_calls)

        def auth_publickey(self, username, k):
            self.pubkey_calls.append((username, k))

        def getpeername(self):
            return ("198.51.100.5", 22)

    t = T()
    caplog.set_level(logging.ERROR, logger="radssh.auth")
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    auth.deferred_keys[str(broken)] = None  # the identity-scan shape
    result = auth.try_auth(t, [(None, str(broken))])
    assert result is None
    assert t.pubkey_calls == []
    skips = [
        r.getMessage()
        for r in caplog.records
        if r.name == "radssh.auth" and r.getMessage().startswith(f"Skipping SSH key {broken} (")
    ]
    assert len(skips) == 1
    assert not skips[0].endswith("(None)")

    # already-loaded branch: a deferred path whose key IS loaded gets
    # offered (a lost load reads None and skips instead)
    key = paramiko.RSAKey.generate(2048)
    auth2 = AuthManager("tester", auth_file=None, try_auth_none=False)
    auth2.deferred_keys[str(broken)] = key
    t2 = T()
    result2 = auth2.try_auth(t2, [(None, str(broken))])
    assert t2.pubkey_calls == [("tester", key)]
    assert result2 is key


def test_try_auth_a_filter_may_match_the_peer_string():
    # Hostname peer that never parses as an IP (tunnel label / proxy
    # socket): the filter falls through to name matching against BOTH the
    # target name and the peer string - a peer-only match still offers
    class T:
        name = "somehost"

        def __init__(self):
            self.calls = []

        def is_active(self):
            return True

        def getpeername(self):
            return ("bastion.example.org", 22)

        def is_authenticated(self):
            return bool(self.calls)

        def auth_password(self, username, password):
            self.calls.append((username, password))
            return []

    t = T()
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    auth.try_auth(t, [("bastion*", "peer-hit")], as_password=True, auth_user="bob")
    assert t.calls == [("bob", "peer-hit")]
