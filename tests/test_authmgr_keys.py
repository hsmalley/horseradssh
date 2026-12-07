"""Tests for authmgr._importKey: key-type fallback, reporting, passphrases;
and the module's import-time behavior (the PKCS decoder ring must stay lazy)."""

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import paramiko
import pytest

import radssh.authmgr as authmgr
from radssh.authmgr import _importKey

PASSPHRASE = "correct horse battery staple"
REPO_ROOT = Path(__file__).resolve().parent.parent

# Looks like an OpenSSH-format private key; parses as nothing. Used to prove
# that recognition defers parsing instead of attempting it.
OPENSSH_KEY_HEADER = (
    "-----BEGIN OPENSSH PRIVATE KEY-----\nbogus\n-----END OPENSSH PRIVATE KEY-----\n"
)


@pytest.fixture(scope="module")
def plain_rsa(tmp_path_factory):
    key = paramiko.RSAKey.generate(2048)
    path = tmp_path_factory.mktemp("keys") / "plain_rsa"
    key.write_private_key_file(str(path))
    return str(path)


@pytest.fixture(scope="module")
def locked_ed25519(tmp_path_factory):
    if shutil.which("ssh-keygen") is None:
        pytest.skip("ssh-keygen not available")
    path = tmp_path_factory.mktemp("keys") / "locked_ed25519"
    subprocess.run(  # nosec B603
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", PASSPHRASE, "-f", str(path)],
        check=True,
        capture_output=True,
    )
    return str(path)


def test_import_key_loads_unencrypted_rsa(plain_rsa):
    key = _importKey(plain_rsa, allow_prompt=False)
    assert isinstance(key, paramiko.RSAKey)


def test_import_key_failure_names_every_key_type(tmp_path, caplog):
    # Pre-fix: the Ed25519 branch recorded its error in `ecdsa_exception`, so
    # the summary mislabeled the failure and said nothing about Ed25519
    garbage = tmp_path / "garbage"
    garbage.write_text("not a key at all\n")
    logger = logging.getLogger("radssh.keys.test")
    caplog.set_level(logging.DEBUG, logger=logger.name)
    result = _importKey(str(garbage), allow_prompt=False, logger=logger)
    assert isinstance(result, RuntimeError)
    for label in ("RSA failure", "ECDSA failure", "Ed25519 failure", "DSA failure"):
        assert label in str(result)
    # With a logger: one debug line per key type naming that type, and one
    # error line joining exactly four failures with exactly three separators
    messages = [r.getMessage() for r in caplog.records]
    per_type = [m for m in messages if m.startswith("Failed to load ")]
    assert len(per_type) == 4
    for label in ("RSA", "ECDSA", "Ed25519", "DSA"):
        assert any(m.startswith(f"Failed to load {garbage} as {label} key") for m in per_type)
    (summary,) = [m for m in messages if m.startswith("Unable to load key from")]
    prefix = f"Unable to load key from [{garbage}] | "
    assert summary.startswith(prefix)
    # Four failures, in key-type order, joined by exactly the one separator:
    # a mangled join puts its markers inside the second label
    parts = summary[len(prefix) :].split(" | ")
    assert [p.split(" failure:", 1)[0] for p in parts] == ["RSA", "ECDSA", "Ed25519", "DSA"]
    # each per-type line carries that type's exception repr, not a placeholder
    assert all(m.splitlines()[-1].endswith(")") for m in per_type)


def test_locked_key_without_prompt_returns_runtimeerror(locked_ed25519):
    result = _importKey(locked_ed25519, allow_prompt=False)
    assert isinstance(result, RuntimeError)
    assert "passphrase-protected" in str(result)


def test_locked_non_rsa_key_unlocks_with_passphrase(locked_ed25519, monkeypatch, caplog):
    # Pre-fix: the passphrase was only ever tried against RSAKey, so an
    # encrypted ed25519 key failed the RSA type check with the *correct*
    # passphrase and reported "3 failed passphrase attempts"
    monkeypatch.setattr(authmgr, "user_password", lambda prompt: PASSPHRASE)
    logger = logging.getLogger("radssh.keys.test")
    caplog.set_level(logging.DEBUG, logger=logger.name)
    key = _importKey(locked_ed25519, allow_prompt=True, logger=logger)
    assert isinstance(key, paramiko.Ed25519Key)
    assert key.get_name() == "ssh-ed25519"
    messages = [r.getMessage() for r in caplog.records]
    assert f"Loaded passphrase-protected ssh-ed25519 key from {locked_ed25519}" in messages


def test_import_key_defaults_to_prompting_for_a_passphrase(locked_ed25519, monkeypatch):
    # Every other call in this suite passes allow_prompt explicitly, so the
    # default itself was never observed: with it, the prompt runs and the
    # operator's answer opens the key
    monkeypatch.setattr(authmgr, "user_password", lambda prompt: PASSPHRASE)
    key = _importKey(locked_ed25519)
    assert isinstance(key, paramiko.Ed25519Key)


def test_import_key_reads_a_silent_prompt_as_a_failed_attempt(locked_ed25519, monkeypatch, capsys):
    # user_password can answer with nothing at all: each of the three rounds
    # is a failed attempt with no detail to show, never a loaded key
    monkeypatch.setattr(authmgr, "user_password", lambda prompt: None)
    result = _importKey(locked_ed25519, allow_prompt=True)
    assert isinstance(result, RuntimeError)
    assert "3 failed passphrase attempts" in str(result)
    out = capsys.readouterr().out
    assert out.count(f"Passphrase did not open {locked_ed25519}: no detail") == 3


def test_import_key_logs_a_plain_load(plain_rsa, caplog):
    # The unencrypted path with a logger: one line naming the type and the
    # file, nothing else
    logger = logging.getLogger("radssh.keys.test")
    caplog.set_level(logging.DEBUG, logger=logger.name)
    key = _importKey(plain_rsa, allow_prompt=False, logger=logger)
    assert isinstance(key, paramiko.RSAKey)
    assert [r.getMessage() for r in caplog.records] == [f"Loaded ssh-rsa key from {plain_rsa}"]


def test_locked_key_gives_up_after_three_wrong_passphrases(
    locked_ed25519, monkeypatch, caplog, capsys
):
    monkeypatch.setattr(authmgr, "user_password", lambda prompt: "wrong")
    logger = logging.getLogger("radssh.keys.test")
    caplog.set_level(logging.DEBUG, logger=logger.name)
    result = _importKey(locked_ed25519, allow_prompt=True, logger=logger)
    assert isinstance(result, RuntimeError)
    assert "3 failed passphrase attempts" in str(result)
    failed = [
        r.getMessage()
        for r in caplog.records
        if r.getMessage().startswith("Passphrase attempt failed")
    ]
    assert len(failed) == 3
    attempt_prefix = f"Passphrase attempt failed for {locked_ed25519}: "
    # each round joins all four key-type failures in type order
    for m in failed:
        assert m.startswith(attempt_prefix)
        labels = [p.split(" failure:", 1)[0] for p in m[len(attempt_prefix) :].split(" | ")]
        assert labels == ["RSA", "ECDSA", "Ed25519", "DSA"]
    # and the operator sees the FIRST failure's detail, not a placeholder:
    # RSA is always the first type tried, so its line leads every round
    out = capsys.readouterr().out
    assert out.count(f"Passphrase did not open {locked_ed25519}: RSA failure:") == 3


def test_missing_file_raises_rather_than_returning(tmp_path):
    # Callers guard with os.path.exists(); a vanished file is an environment
    # problem, not a "bad key" value to stash in deferred_keys
    with pytest.raises(OSError):
        _importKey(str(tmp_path / "no_such_key"), allow_prompt=False)


def test_import_survives_stock_modern_key_and_keeps_the_decoder_ring_lazy(tmp_path):
    # Both halves of the import case, checked in one fresh interpreter so
    # the assertions are about import behavior itself rather than about
    # what earlier tests happened to do first:
    #  - a stock OpenSSH-format ~/.ssh/id_rsa must not abort the import
    #  - the PKCS decoder rings must not be built at class-body time, which
    #    would also prompt on an encrypted key during import
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_rsa").write_text(OPENSSH_KEY_HEADER)
    env = dict(os.environ, HOME=str(home))
    proc = subprocess.run(  # nosec B603
        [
            sys.executable,
            "-c",
            "import radssh.authmgr, radssh.pkcs; "
            "print('OK ring=' + repr(radssh.authmgr.RSAES_OAEP_Text._decoder_rings))",
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=REPO_ROOT,
    )
    assert proc.returncode == 0, proc.stderr
    # The rings must still be unbuilt after import: eager construction prints
    # a PKCS_OAEP instance here, or dies before printing anything at all
    assert "OK ring={}" in proc.stdout


def test_dump_masks_passwords_unless_show_secrets(capsys):
    # F11: the diagnostic dump printed repr() of every password into
    # terminals, scrollback, and CI logs with no warning
    auth = authmgr.AuthManager("tester", auth_file=None)
    auth.add_password("s3cret-value", filter="198.51.100.1")
    authmgr.dump_auth(auth)
    out = capsys.readouterr().out
    assert "s3cret-value" not in out
    assert "--show-secrets" in out
    authmgr.dump_auth(auth, show_secrets=True)
    assert "s3cret-value" in capsys.readouterr().out


def test_dump_prints_a_key_that_has_no_deferred_entry(capsys):
    # key_info was assigned only inside `if keyfile in deferred_keys`, so
    # a key added through AuthManager.add_key() made the print raise
    auth = authmgr.AuthManager("tester", auth_file=None)
    auth.add_key("/nonexistent/never-deferred", filter="198.51.100.1")
    authmgr.dump_auth(auth)  # reports the entry, no NameError
    assert "/nonexistent/never-deferred" in capsys.readouterr().out


def test_main_prints_usage_with_the_flag_documented(capsys):
    authmgr.main([])
    out = capsys.readouterr().out
    assert "Usage: python -m radssh.authmgr [--show-secrets] <authfile> [...]" in out


def test_main_dumps_an_authfile_without_a_login_username(tmp_path, capsys):
    # Pre-fix: main() passed the authfile BASENAME as the login user, so
    # __str__ reported "AuthManager for <authfile>" - a username-shaped lie.
    # None lets default_username() fill the real value
    authfile = tmp_path / "sample.authfile"
    authfile.write_text("password|secret\n")
    authfile.chmod(0o600)
    authmgr.main([str(authfile)])
    out = capsys.readouterr().out
    assert "Loaded authfile:" in out and str(authfile) in out
    dumped = authmgr.AuthManager(None, auth_file=None, default_password="")
    assert "sample.authfile" not in str(dumped)
    assert authmgr.default_username() in str(dumped)


def test_dump_labels_an_unscoped_password_as_ALL(capsys):
    # dump_auth prints "(ALL)" when a scoped-password entry carries no
    # filter - a defensive fallback, since add_password routes unscoped
    # passwords to default_passwords instead of this table
    auth = authmgr.AuthManager("tester", auth_file=None)
    auth.passwords.append((None, "secret"))
    authmgr.dump_auth(auth)
    assert "for hosts matching: (ALL)" in capsys.readouterr().out


def test_pushkey_quotes_the_comment_for_the_remote_shell(tmp_path, monkeypatch):
    # Pre-fix: the user@hostname comment was interpolated inside the remote
    # command's double quotes - a quote, $, or backtick in either would be
    # evaluated by the REMOTE shell on every host
    import shlex

    import radssh.plugins.ssh_key as ssh_key

    keyfile = tmp_path / "id_rsa"
    paramiko.RSAKey.generate(1024).write_private_key_file(str(keyfile))
    monkeypatch.setattr(ssh_key.getpass, "getuser", lambda: "me")
    monkeypatch.setattr(ssh_key.socket, "gethostname", lambda: 'evil$(id)"host')
    sent = []

    class _Cluster:
        def run_command(self, cmd, *args, **kwargs):
            sent.append(cmd)

    ssh_key.push_key(_Cluster(), None, "*pushkey", str(keyfile))
    assert len(sent) == 1
    assert shlex.quote('me@evil$(id)"host') in sent[0]


def test_pushkey_reports_a_bad_key_without_crashing(tmp_path, capsys):
    # _importKey returns an exception object on failure: push_key must
    # report it, not call k.get_name() on it (AttributeError)
    import radssh.plugins.ssh_key as ssh_key

    bad = tmp_path / "garbage_key"
    bad.write_text("not a key\n")

    class _Cluster:
        def run_command(self, *args, **kwargs):
            raise AssertionError("must not dispatch for a bad key")

    ssh_key.push_key(_Cluster(), None, "*pushkey", str(bad))
    out = capsys.readouterr().out
    assert "Cannot use key" in out and str(bad) in out

    # the raise class (missing file - pinned by design to raise from
    # _importKey) gets the same report at this boundary
    capsys.readouterr()
    ssh_key.push_key(_Cluster(), None, "*pushkey", str(tmp_path / "missing-key"))
    assert "Cannot use key" in capsys.readouterr().out


def test_pushkey_prompts_for_the_keyfile_when_given_none(tmp_path, monkeypatch, capsys):
    # The no-arg form asks for the key location through the console mutex
    # (user_input); an unusable answer reports like any other bad key
    import radssh.plugins.ssh_key as ssh_key

    monkeypatch.setattr("builtins.input", lambda _prompt: str(tmp_path / "missing-key"))

    class _Cluster:
        def run_command(self, *args, **kwargs):
            raise AssertionError("must not dispatch for a bad key")

    ssh_key.push_key(_Cluster(), None, "*pushkey")
    assert "Cannot use key" in capsys.readouterr().out


def test_agent_reports_disabled_without_a_socket(monkeypatch, capsys):
    # bool(paramiko.Agent()) is True with SSH_AUTH_SOCK unset: __str__
    # and the dump must report the agent disabled, not "Enabled (0 keys)"
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    auth = authmgr.AuthManager("tester", auth_file=None)
    assert "Agent Disabled" in str(auth)
    authmgr.dump_auth(auth)
    out = capsys.readouterr().out
    assert "No SSH Agent connection" in out


def test_import_key_survives_an_unsupported_key_type(monkeypatch):
    # cryptography raises NotImplementedError - not SSHException - for
    # unnamed-curve ECDSA keys (old CentOS 6 files, upstream radssh #30).
    # It escaped _importKey and aborted the whole authentication while
    # other key types, other keys, and passwords all stayed untried.
    class _Unsupported:
        def __init__(self, filename=None, password=None):
            raise NotImplementedError("ECDSA certificates with unnamed curves are unsupported")

    monkeypatch.setattr(authmgr, "_KEY_TYPES", (("ECDSA", _Unsupported),))
    result = _importKey("/nonexistent/odd_key", allow_prompt=False)
    assert isinstance(result, Exception)  # returned, not raised
    assert "NotImplementedError" in str(result)


def test_dsa_key_fails_loudly_when_paramiko_ships_no_dsskey(monkeypatch):
    # Paramiko 4+ removed DSSKey: the wrapper must fail as an SSHException
    # naming the reason, not AttributeError on None mid-load
    monkeypatch.setattr(authmgr, "_DSSKey", None)
    with pytest.raises(paramiko.SSHException) as exc:
        authmgr._dsa_key(filename="/nonexistent/key")
    assert str(exc.value) == "DSA key support is not available in this Paramiko"
    # With the class present it is a plain delegation, positional and
    # keyword arguments both kept - a load must not lose its filename
    calls = []

    class _DSS:
        def __init__(self, *args, **kwargs):
            calls.append((args, kwargs))

    monkeypatch.setattr(authmgr, "_DSSKey", _DSS)
    authmgr._dsa_key("/nonexistent/key", password=None)
    assert calls == [(("/nonexistent/key",), {"password": None})]


def test_authfile_that_cannot_be_read_loads_nothing_but_says_so(tmp_path, caplog):
    # A directory (or unreadable file) in the authfile's place is an OSError
    # at open(): report it and load nothing, never raise out of the constructor
    caplog.set_level(logging.ERROR, logger="radssh.auth")
    auth = authmgr.AuthManager("tester", auth_file=str(tmp_path))
    assert auth.keys == [] and auth.passwords == []
    assert any(
        r.getMessage().startswith(f"Auth file {tmp_path} could not be read:")
        for r in caplog.records
    )


def test_authfile_that_is_not_utf8_warns_and_loads_nothing(tmp_path, caplog):
    # Decode errors are content problems, not environment ones: a RuntimeWarning
    # plus an error line, and no half-parsed credentials
    authfile = tmp_path / "binary.authfile"
    authfile.write_bytes(b"password|\xff\xfe binary\n")
    authfile.chmod(0o600)  # the mode guard refuses looser files first
    caplog.set_level(logging.ERROR, logger="radssh.auth")
    with pytest.warns(RuntimeWarning, match="not valid UTF-8"):
        auth = authmgr.AuthManager("tester", auth_file=str(authfile))
    assert auth.passwords == []
    assert any("not valid UTF-8" in r.getMessage() for r in caplog.records)


def test_dump_auth_reports_every_slot_in_one_exact_pass(capsys, monkeypatch, plain_rsa):
    # One exact output for the healthy state: a deferred key that loads, an
    # entry with no deferred record, agent keys, scoped and unscoped passwords
    from radssh.known_hosts import printable_fingerprint

    auth = authmgr.AuthManager("tester", auth_file=None)
    key = _importKey(plain_rsa, allow_prompt=False)
    auth.keys.append(("198.51.100.7", plain_rsa))
    auth.deferred_keys[plain_rsa] = None
    auth.keys.append((None, "/nonexistent/never-deferred"))
    auth.add_password("s3cret-value", filter="198.51.100.9")
    auth.passwords.append((None, "open-secret"))
    agent_key = paramiko.RSAKey.generate(2048)
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent.sock")
    monkeypatch.setattr(
        authmgr.AuthManager,
        "agent_connection",
        property(lambda self: SimpleNamespace(get_keys=lambda: [agent_key])),
    )
    authmgr.dump_auth(auth)
    assert capsys.readouterr().out.splitlines() == [
        str(auth),
        "Explicit keys (2)",
        f"\t {plain_rsa} ({key.get_name()}:{key.get_bits()} bit) for hosts matching: 198.51.100.7",
        "\t /nonexistent/never-deferred for hosts matching: (ALL)",
        "SSH Agent available (contains 1 keys)",
        f"\t {agent_key.get_name()} {printable_fingerprint(agent_key)}",
        "Explicit passwords (2); pass --show-secrets to reveal",
        "\t <hidden> for hosts matching: 198.51.100.9",
        "\t <hidden> for hosts matching: (ALL)",
    ]


def test_dump_auth_names_each_kind_of_unusable_deferred_key(tmp_path, capsys):
    # Two real failures, each with its own report: the failure _importKey
    # RETURNS for a file that never parses, and the OSError for one that
    # vanished since the authfile loaded it
    garbage = tmp_path / "garbage"
    garbage.write_text("not a key at all\n")
    auth = authmgr.AuthManager("tester", auth_file=None)
    auth.keys.append((None, str(garbage)))
    auth.deferred_keys[str(garbage)] = None
    auth.keys.append((None, "/nonexistent/key"))
    auth.deferred_keys["/nonexistent/key"] = None
    authmgr.dump_auth(auth)
    lines = capsys.readouterr().out.splitlines()
    assert any(
        line.startswith(f"\t {garbage} (Unrecognized key: ")
        and line.endswith(" for hosts matching: (ALL)")
        for line in lines
    )
    assert "\t /nonexistent/key (missing or unreadable) for hosts matching: (ALL)" in lines


def test_dump_auth_survives_a_key_import_that_raises(capsys, monkeypatch):
    # _importKey now returns its failures, but a raising one must still be
    # named in the dump rather than aborting it halfway through
    def boom(*args, **kwargs):
        raise ValueError("unexpected raise")

    monkeypatch.setattr(authmgr, "_importKey", boom)
    auth = authmgr.AuthManager("tester", auth_file=None)
    auth.keys.append((None, "/nonexistent/key"))
    auth.deferred_keys["/nonexistent/key"] = None
    authmgr.dump_auth(auth)
    assert (
        "\t /nonexistent/key (Passphrase-Protected) for hosts matching: (ALL)"
        in capsys.readouterr().out.splitlines()
    )


def test_dump_auth_masks_the_default_password_in_both_modes(capsys, monkeypatch):
    # The default-password slot is reported even when everything else is
    # empty: hidden by default, and with --show-secrets the plain values (a
    # repr of the dict itself would print object addresses)
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    auth = authmgr.AuthManager("tester", auth_file=None)
    auth.default_passwords["bob"] = "d3fault"
    authmgr.dump_auth(auth, show_secrets=False)
    hidden = capsys.readouterr().out.splitlines()
    authmgr.dump_auth(auth, show_secrets=True)
    shown = capsys.readouterr().out.splitlines()
    assert hidden == [
        str(auth),
        "No explicit keys loaded",
        "No SSH Agent connection",
        "No explicit passwords loaded",
        "Authfile includes a default password [<hidden>]; pass --show-secrets to reveal",
    ]
    assert shown == [
        str(auth),
        "No explicit keys loaded",
        "No SSH Agent connection",
        "No explicit passwords loaded",
        "Authfile includes a default password [{'bob': 'd3fault'}]",
    ]


def test_dump_auth_never_prompts_for_a_locked_deferred_key(locked_ed25519, capsys, monkeypatch):
    # The dump is diagnostic: it reports the locked key without asking for
    # its passphrase, whatever the interactive default for _importKey is
    prompts = []
    monkeypatch.setattr(
        authmgr, "user_password", lambda prompt: prompts.append(prompt) or PASSPHRASE
    )
    auth = authmgr.AuthManager("tester", auth_file=None)
    auth.keys.append((None, locked_ed25519))
    auth.deferred_keys[locked_ed25519] = None
    authmgr.dump_auth(auth)
    assert prompts == [], "the dump must never ask for a passphrase"
    assert (
        f"\t {locked_ed25519} (private key is passphrase-protected: {locked_ed25519}) "
        "for hosts matching: (ALL)" in capsys.readouterr().out.splitlines()
    )
