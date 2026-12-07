"""Tests for authmgr._importKey: key-type fallback, reporting, passphrases;
and the module's import-time behavior (the PKCS decoder ring must stay lazy)."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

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


def test_import_key_failure_names_every_key_type(tmp_path):
    # Pre-fix: the Ed25519 branch recorded its error in `ecdsa_exception`, so
    # the summary mislabeled the failure and said nothing about Ed25519
    garbage = tmp_path / "garbage"
    garbage.write_text("not a key at all\n")
    result = _importKey(str(garbage), allow_prompt=False)
    assert isinstance(result, RuntimeError)
    for label in ("RSA failure", "ECDSA failure", "Ed25519 failure", "DSA failure"):
        assert label in str(result)


def test_locked_key_without_prompt_returns_runtimeerror(locked_ed25519):
    result = _importKey(locked_ed25519, allow_prompt=False)
    assert isinstance(result, RuntimeError)
    assert "passphrase-protected" in str(result)


def test_locked_non_rsa_key_unlocks_with_passphrase(locked_ed25519, monkeypatch):
    # Pre-fix: the passphrase was only ever tried against RSAKey, so an
    # encrypted ed25519 key failed the RSA type check with the *correct*
    # passphrase and reported "3 failed passphrase attempts"
    monkeypatch.setattr(authmgr, "user_password", lambda prompt: PASSPHRASE)
    key = _importKey(locked_ed25519, allow_prompt=True)
    assert isinstance(key, paramiko.Ed25519Key)
    assert key.get_name() == "ssh-ed25519"


def test_locked_key_gives_up_after_three_wrong_passphrases(locked_ed25519, monkeypatch):
    monkeypatch.setattr(authmgr, "user_password", lambda prompt: "wrong")
    result = _importKey(locked_ed25519, allow_prompt=True)
    assert isinstance(result, RuntimeError)
    assert "3 failed passphrase attempts" in str(result)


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
    # evaluated by the REMOTE shell on every host (F-035)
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
