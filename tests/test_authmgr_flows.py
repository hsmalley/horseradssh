"""AuthManager flows the suite did not reach: key identity files, the agent
fall-through, the interactive password loop, authfile filter matching, the
error branches of read_auth_file, and the dump CLI."""

import warnings
from types import SimpleNamespace

import paramiko
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

import radssh.authmgr as authmgr_mod
from radssh.authmgr import AuthManager, PlainText, dump_auth, main


def _write_ed25519(path):
    key = ed25519.Ed25519PrivateKey.generate()
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.OpenSSH,
            serialization.NoEncryption(),
        )
    )
    return path


class _AuthTransport:
    """Transport surface for authenticate()/try_auth(): the auth_none probe,
    the key and password methods, and the banner slot."""

    def __init__(self, allowed=("password",), name="box", active=True, accept=()):
        self.name = name
        self._active = active
        self._allowed = list(allowed)
        self._accept = set(accept)
        self.authenticated = False
        self.publickey_calls = []
        self.password_calls = []
        self.connect_calls = 0
        self.auth_handler = SimpleNamespace(banner="Welcome aboard")
        self.save_banner = None

    def is_active(self):
        return self._active

    def is_authenticated(self):
        return self.authenticated

    def connect(self):
        self.connect_calls += 1
        self._active = True

    def auth_none(self, user):
        # paramiko 5: BadAuthenticationType(explanation, types)
        raise paramiko.BadAuthenticationType("none rejected", self._allowed)

    def auth_publickey(self, user, key):
        self.publickey_calls.append(key)
        if "publickey" in self._accept:
            self.authenticated = True

    def auth_password(self, user, password):
        self.password_calls.append(password)
        if password in self._accept:
            self.authenticated = True
        # methods permitted for the next step; empty ends try_auth's loop
        return []

    def getpeername(self):
        return ("198.51.100.5", 22)


def test_authenticate_uses_an_identityfile_key(tmp_path):
    keyfile = _write_ed25519(tmp_path / "id_ed25519")
    auth = AuthManager("tester", auth_file=None)
    transport = _AuthTransport(allowed=("publickey",), accept={"publickey"})
    auth.authenticate(transport, {"identityfile": [str(keyfile)], "user": "tester"})
    assert transport.authenticated
    assert len(transport.publickey_calls) == 1
    # the deferred table took the file, and the banner slot was handed back
    assert str(keyfile) in auth.deferred_keys
    assert transport.auth_handler.banner == "Welcome aboard"


def test_authenticate_falls_through_to_the_agent(tmp_path, monkeypatch):
    # No key authenticates, so identitiesonly=no walks the loaded keys
    # (empty here) and then the agent - which, with SSH_AUTH_SOCK unset,
    # offers nothing and must not raise
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    keyfile = _write_ed25519(tmp_path / "id_ed25519")
    auth = AuthManager("tester", auth_file=None)
    transport = _AuthTransport(allowed=("publickey",))  # accept=set(): no key works
    result = auth.authenticate(transport, {"identityfile": [str(keyfile)], "user": "tester"})
    assert not result
    assert transport.publickey_calls  # the key was tried before the agent


def test_authenticate_wakes_an_inactive_transport(monkeypatch):
    monkeypatch.setattr(authmgr_mod, "user_password", lambda _p: "right")
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    transport = _AuthTransport(allowed=("password",), active=False, accept={"right"})
    auth.authenticate(transport, {"preferredauthentications": ["password"], "user": "tester"})
    assert transport.connect_calls == 1
    assert transport.authenticated


def test_password_prompt_loop_retries_until_one_works(monkeypatch, capsys):
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    prompts = []

    def scripted(_prompt):
        prompts.append(_prompt)
        return "wrong" if len(prompts) == 1 else "right"

    monkeypatch.setattr(authmgr_mod, "user_password", scripted)
    transport = _AuthTransport(allowed=("password",), accept={"right"})
    result = auth.authenticate(
        transport,
        {"preferredauthentications": ["password"], "user": "tester"},
    )
    assert result == "right"  # returns the credential that authenticated, not a bool
    assert len(prompts) == 2
    assert transport.password_calls == ["wrong", "right"]
    # a password that worked is remembered for the session
    assert str(auth.default_passwords["tester"]) == "right"
    assert "Password incorrect" in capsys.readouterr().out


def test_batchmode_never_prompts(monkeypatch):
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)

    def boom(_prompt):
        raise AssertionError("batchmode must not prompt")

    monkeypatch.setattr(authmgr_mod, "user_password", boom)
    transport = _AuthTransport(allowed=("password",))
    result = auth.authenticate(
        transport,
        {
            "preferredauthentications": ["password"],
            "batchmode": "yes",
            "user": "tester",
        },
    )
    assert not result
    assert transport.password_calls == []


def test_try_auth_matches_a_glob_filter():
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    transport = _AuthTransport(accept={"pw"})
    got = auth.try_auth(
        transport, [("198.51.100.*", PlainText("pw"))], as_password=True, auth_user="tester"
    )
    assert got is not None
    assert transport.password_calls == ["pw"]


def test_try_auth_matches_a_network_filter():
    # peer is 198.51.100.5 (getpeername); a CIDR filter must reach it through
    # parse_network after the glob form declines it
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    transport = _AuthTransport(accept={"pw"})
    got = auth.try_auth(
        transport, [("198.51.100.0/24", PlainText("pw"))], as_password=True, auth_user="tester"
    )
    assert got is not None
    assert transport.password_calls == ["pw"]


def test_try_auth_matches_the_hostname_filter():
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    transport = _AuthTransport(name="web1", accept={"pw"})
    got = auth.try_auth(
        transport, [("web*", PlainText("pw"))], as_password=True, auth_user="tester"
    )
    assert got is not None
    assert transport.password_calls == ["pw"]


def test_try_auth_skips_a_filter_that_matches_nothing():
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    transport = _AuthTransport(accept={"pw"})
    got = auth.try_auth(
        transport, [("nope-*", PlainText("pw"))], as_password=True, auth_user="tester"
    )
    assert got is None
    assert transport.password_calls == []


def test_try_auth_reports_a_transport_that_dropped():
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    transport = _AuthTransport(active=False)
    got = auth.try_auth(transport, [(None, PlainText("pw"))], as_password=True, auth_user="tester")
    assert got is None
    assert transport.password_calls == []


def _authfile(path, text):
    # the loader refuses group/world-readable authfiles (mode 0644 here)
    path.write_text(text)
    path.chmod(0o600)
    return path


def test_read_auth_file_reports_every_bad_line(tmp_path):
    keyfile = _write_ed25519(tmp_path / "id_ed25519")
    authfile = _authfile(
        tmp_path / "authfile",
        "# a comment\n"
        "\n"
        "password|plain-secret\n"
        "password|198.51.100.*|filtered-secret\n"
        "PKCSOAEP256|!!not-base64!!\n"
        f"keyfile|{keyfile}\n"
        "keyfile|/no/such/key\n"
        "bogustype|value\n",
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        auth = AuthManager("tester", auth_file=str(authfile), try_auth_none=False)
    messages = [str(w.message) for w in caught]
    assert sum("Failed to load base64 PKCS" in m for m in messages) == 1
    assert sum("Unsupported auth type" in m for m in messages) == 1
    # no filter puts the password in the default slot; the filtered one
    # keeps its pair, and only the existing keyfile is deferred
    assert str(auth.default_passwords[None]) == "plain-secret"
    assert [str(p) for _, p in auth.passwords] == ["filtered-secret"]
    assert str(keyfile) in auth.deferred_keys
    assert "/no/such/key" not in auth.deferred_keys
    assert [k for _, k in auth.keys] == [str(keyfile)]


def test_read_auth_file_swallows_an_oserror(tmp_path):
    # passing a directory (mode clean, so the permission gate passes) makes
    # open() raise IsADirectoryError - an OSError the loader takes as
    # "no readable authfile" rather than crashing startup
    directory = tmp_path / "as-directory"
    directory.mkdir()
    directory.chmod(0o600)
    auth = AuthManager("tester", auth_file=str(directory), try_auth_none=False)
    assert not auth.passwords
    assert not auth.default_passwords


def test_dump_usage_without_arguments(capsys):
    main([])
    assert "Usage: python -m radssh.authmgr" in capsys.readouterr().out


def test_dump_shows_secrets_when_asked(tmp_path, capsys, monkeypatch):
    # the developer's own ssh-agent must not show up in the assertion output
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    keyfile = _write_ed25519(tmp_path / "id_ed25519")
    vanishing = _write_ed25519(tmp_path / "id_vanishing")
    authfile = _authfile(
        tmp_path / "authfile",
        f"password|hunter2\nkeyfile|{keyfile}\nkeyfile|{vanishing}\n",
    )
    # load while both keys exist (main() does load+dump in one call, so the
    # ordering here is manual): the second key is deferred, then gone - the
    # window where _importKey's OSError branch reports it
    sample = AuthManager("authfile", auth_file=str(authfile), default_password="")
    vanishing.unlink()
    dump_auth(sample, show_secrets=True)
    out = capsys.readouterr().out
    assert "hunter2" in out  # --show-secrets reveals the default-password slot
    assert "Explicit keys (2)" in out
    assert "(missing or unreadable)" in out
    assert "No SSH Agent connection" in out
    assert "Authfile includes a default password" in out


def test_dump_main_reports_a_filtered_authfile(tmp_path, capsys):
    # main() loads and dumps in one call; this pins what an authfile with
    # only filter-matched entries contributes to the dump. The mask/reveal
    # contract itself is owned by test_authmgr_keys.py, at dump_auth level.
    authfile = _authfile(tmp_path / "authfile", "password|198.51.100.*|hunter2\n")
    main([str(authfile)])
    out = capsys.readouterr().out
    assert "No explicit keys loaded" in out
    assert "for hosts matching: 198.51.100.*" in out


def test_dump_reports_an_empty_agent(capsys, monkeypatch):
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    monkeypatch.setattr(type(auth), "agent_available", property(lambda self: True))
    auth._agent_connection = SimpleNamespace(get_keys=lambda: [])  # property backing
    dump_auth(auth, show_secrets=False)
    out = capsys.readouterr().out
    assert "SSH Agent available (contains 0 keys)" in out
    assert "No explicit passwords loaded" in out


def test_agent_opens_lazily_and_close_releases_it(monkeypatch):
    # The agent socket opens lazily and close() releases it: an eager,
    # never-closed Agent() leaks one fd per AuthManager.
    opened = []

    class _FakeAgent:
        def __init__(self):
            opened.append(self)
            self.closed = False

        def close(self):
            self.closed = True

        def __bool__(self):
            return True

        def get_keys(self):
            return []

    monkeypatch.setattr(authmgr_mod.paramiko, "Agent", _FakeAgent)
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    assert opened == []  # init opened nothing
    assert auth.agent_connection is opened[0]  # first access opens
    assert len(opened) == 1
    auth.close()
    assert opened[0].closed
    # reopen on demand: a shared AuthManager survives one close()
    assert auth.agent_connection is not opened[0]
    assert len(opened) == 2


def test_keyboard_interactive_after_password_does_not_re_prompt(monkeypatch):
    # With preferredauthentications listing both methods, a failed
    # password round must not hand keyboard-interactive more prompts for
    # the same secret.
    prompts = []

    def scripted(_prompt):
        prompts.append(_prompt)
        return "wrong"

    monkeypatch.setattr(authmgr_mod, "user_password", scripted)
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    transport = _AuthTransport(allowed=("password", "keyboard-interactive"))
    result = auth.authenticate(
        transport,
        {
            "preferredauthentications": ["password", "keyboard-interactive"],
            "user": "tester",
        },
    )
    assert not result
    assert len(prompts) == 3  # one round of prompts, not two


def test_password_stage_loop_is_bounded():
    # A server that keeps answering "password" (Force10's multi-stage
    # quirk, weaponized) must not loop try_auth forever.
    class _Relentless(_AuthTransport):
        def auth_password(self, user, password):
            self.password_calls.append(password)
            if len(self.password_calls) > 50:
                raise AssertionError("unbounded password stage loop")
            return ["password"]  # always offers another stage

    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    transport = _Relentless(allowed=("password",))
    auth.try_auth(transport, [(None, PlainText("pw"))], as_password=True, auth_user="tester")
    assert 1 <= len(transport.password_calls) <= 4


def test_import_lock_free_during_network_auth(monkeypatch):
    # import_lock guards the key TABLE only, never T.auth_password: one
    # slow host must not stall every other thread's _importKey and
    # prompts. Probe the lock from a second thread while the network call
    # runs.
    import threading

    monkeypatch.setattr(authmgr_mod, "user_password", lambda _p: "pw")
    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    observed = []

    class _Probing(_AuthTransport):
        def auth_password(self, user, password):
            outcome = {}

            def probe():
                got = auth.import_lock.acquire(timeout=1.0)
                outcome["free"] = got
                if got:
                    auth.import_lock.release()

            th = threading.Thread(target=probe)
            th.start()
            th.join(3.0)
            observed.append(outcome.get("free", False))
            return super().auth_password(user, password)

    transport = _Probing(allowed=("password",), accept={"pw"})
    auth.authenticate(transport, {"preferredauthentications": ["password"], "user": "tester"})
    assert transport.authenticated
    assert observed and all(observed), "import_lock was held during network auth"


def test_invalid_numberofpasswordprompts_falls_back_to_three(monkeypatch, caplog):
    # A garbage ssh_config value must not raise ValueError out of
    # authenticate() as an opaque connect failure with no hint
    import logging

    auth = AuthManager("tester", auth_file=None, try_auth_none=False)
    monkeypatch.setattr(authmgr_mod, "user_password", lambda _p: "guess")
    transport = _AuthTransport(allowed=("password",))
    with caplog.at_level(logging.WARNING, logger="radssh.auth"):
        result = auth.authenticate(
            transport,
            {
                "preferredauthentications": ["password"],
                "numberofpasswordprompts": "plenty",
                "user": "tester",
            },
        )
    assert not result
    # the fallback value bounds the prompt loop instead of raising: 3
    # rounds at the OpenSSH default, then a clean falsy return
    assert len(transport.password_calls) == 3
    assert any("NumberOfPasswordPrompts" in r.getMessage() for r in caplog.records)
