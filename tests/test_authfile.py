"""AuthFile loading: path handling and permission checks."""

import getpass
import os
import warnings

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from radssh.authmgr import AuthManager, RSAES_OAEP_Text
from radssh.pkcs import PKCS_OAEP

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")


def _clear_login_env(monkeypatch):
    for name in ("SSH_USER", "USER", "USERNAME", "LOGNAME"):
        monkeypatch.delenv(name, raising=False)


def test_default_user_resolves_without_user_in_the_environment(monkeypatch):
    # Pre-fix: os.environ["USER"] raised KeyError here, so Cluster(auth=None)
    # crashed in cron, systemd units, containers, CI runners, and on Windows
    # (where the variable is USERNAME) — the documented API path
    _clear_login_env(monkeypatch)
    manager = AuthManager(auth_file=None, try_auth_none=False)
    # getpass falls back to the password database; only if that fails too
    # does the old settings chain's "default" stand - so the resolved name
    # must be the OS login, not None, "" or the last-resort "default"
    assert manager.default_user == getpass.getuser()


def test_default_user_keeps_the_documented_env_precedence(monkeypatch):
    _clear_login_env(monkeypatch)
    monkeypatch.setenv("USERNAME", "from_username")
    assert AuthManager(auth_file=None, try_auth_none=False).default_user == "from_username"
    monkeypatch.setenv("USER", "from_user")
    assert AuthManager(auth_file=None, try_auth_none=False).default_user == "from_user"
    monkeypatch.setenv("SSH_USER", "from_ssh_user")
    assert AuthManager(auth_file=None, try_auth_none=False).default_user == "from_ssh_user"


def test_pkcs_password_lines_decrypt_with_their_own_hash(tmp_path, monkeypatch):
    # PKCSOAEP256 is the writing type (radssh.pkcs default: SHA-256 OAEP);
    # PKCSOAEP stays decode-only for existing lines (SHA-1, PyCrypto-era
    # default). One authfile holds both, and both must decrypt — through
    # the same key the test owns, so HOME points at a generated key and the
    # class-level decoder-ring cache starts empty
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    keyfile = home / ".ssh" / "id_rsa"
    keyfile.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(RSAES_OAEP_Text, "_decoder_rings", {})

    modern = PKCS_OAEP(str(keyfile)).encrypt("modern-pw")  # default: sha256
    legacy = PKCS_OAEP(str(keyfile), oaep_hash="sha1").encrypt("legacy-pw")
    authfile = tmp_path / "auth"
    authfile.write_text(f"PKCSOAEP256|*|{modern}\nPKCSOAEP|*|{legacy}\n")
    authfile.chmod(0o600)

    manager = AuthManager(auth_file=str(authfile), try_auth_none=False)

    loaded = {str(entry) for _filter, entry in manager.passwords}
    assert loaded == {"modern-pw", "legacy-pw"}


def test_read_auth_file_expands_home(tmp_path, monkeypatch):
    # Pre-fix: open("~/.radssh_auth") ran unexpanded, the OSError was
    # swallowed, and the authfile silently loaded nothing - while every doc
    # shows auth_file="~/.radssh_auth"
    home = tmp_path / "home"
    home.mkdir()
    auth = home / ".radssh_auth"
    auth.write_text("password|neptune|s3cret\n")
    auth.chmod(0o600)  # read_auth_file refuses group/other access
    monkeypatch.setenv("HOME", str(home))

    manager = AuthManager(default_user="u", auth_file="~/.radssh_auth", try_auth_none=False)
    assert len(manager.passwords) == 1
    scope, password = manager.passwords[0]
    assert scope == "neptune"
    assert str(password) == "s3cret"


def test_read_auth_file_missing_file_stays_quiet(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    manager = AuthManager(default_user="u", auth_file="~/.no_such_authfile", try_auth_none=False)
    assert manager.passwords == []
    assert manager.keys == []


@posix_only
@pytest.mark.parametrize("mode", [0o644, 0o640], ids=["world", "group"])
def test_read_auth_file_refuses_reachable_by_others(tmp_path, monkeypatch, mode):
    # Pre-fix: the authfile was opened unconditionally, so one left at an
    # editor's default 0644 handed its plaintext passwords to every account
    # on the box. The refusal is non-fatal, like a missing file - it names
    # the mode and the fix instead of failing silently.
    home = tmp_path / "home"
    home.mkdir()
    auth = home / ".radssh_auth"
    auth.write_text("password|neptune|s3cret\n")
    auth.chmod(mode)
    monkeypatch.setenv("HOME", str(home))

    with pytest.warns(RuntimeWarning, match=r"chmod 600 .*\.radssh_auth"):
        manager = AuthManager(default_user="u", auth_file="~/.radssh_auth", try_auth_none=False)
    assert manager.passwords == []
    assert manager.keys == []


@posix_only
def test_read_auth_file_loads_owner_only_file(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    auth = home / ".radssh_auth"
    auth.write_text("password|neptune|s3cret\n")
    auth.chmod(0o600)
    monkeypatch.setenv("HOME", str(home))

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        manager = AuthManager(default_user="u", auth_file="~/.radssh_auth", try_auth_none=False)
    assert len(manager.passwords) == 1


def test_read_auth_file_ignores_indented_comments(tmp_path):
    # fields[0].startswith("#") only matched comments flush with column 1:
    # "  # note" had len(fields) == 1 and was loaded as the default
    # password for every host in the file.
    authfile = tmp_path / "auth"
    authfile.write_text("  # indented note\nreal-default\npassword|neptune|real-secret\n")
    authfile.chmod(0o600)
    manager = AuthManager(default_user="u", auth_file=str(authfile), try_auth_none=False)
    assert str(manager.default_passwords[None]) == "real-default"
    assert [(scope, str(pw)) for scope, pw in manager.passwords] == [("neptune", "real-secret")]


def test_unreadable_authfile_logs_an_error(tmp_path, caplog):
    # Pre-fix: read_auth_file swallowed OSError silently (except OSError:
    # pass), so a permission-broken authfile produced later "auth failed"
    # symptoms with no hint that zero credentials had loaded
    blocker = tmp_path / "authdir"
    # A directory at 0600: stat passes the group/other check and open()
    # then fails with EISDIR - deterministic even as root, unlike chmod 000
    blocker.mkdir()
    blocker.chmod(0o600)
    AuthManager(default_user="u", auth_file=str(blocker), try_auth_none=False)
    assert any("could not be read" in r.getMessage() for r in caplog.records)
