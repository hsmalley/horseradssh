"""AuthFile loading: path handling, permission checks, and line parsing."""

import getpass
import os
import warnings

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from radssh.authmgr import AuthManager, RSAES_OAEP_Text
from radssh.pkcs import PKCS_OAEP

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")


def _home_with_rsa_key(tmp_path, monkeypatch):
    """HOME override with a generated ~/.ssh/id_rsa and an empty decoder-ring
    cache, so PKCS lines decrypt through a key the test owns."""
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
    return keyfile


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
    # default). One authfile holds both, and both must decrypt.
    keyfile = _home_with_rsa_key(tmp_path, monkeypatch)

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


def test_two_field_pkcs_line_registers_as_the_default_password(tmp_path, monkeypatch):
    # Claims (authfile-format.md): "The one-field and two-field forms both
    # register as default passwords; the three-field form's filter scopes
    # the entry to matching hosts." A two-field encrypted line landing in
    # the scoped list instead would try it only on filter matches.
    keyfile = _home_with_rsa_key(tmp_path, monkeypatch)
    ciphertext = PKCS_OAEP(str(keyfile)).encrypt("cluster-pw")
    authfile = tmp_path / "auth"
    authfile.write_text(f"PKCSOAEP256|{ciphertext}\n")
    authfile.chmod(0o600)

    manager = AuthManager(default_user="u", auth_file=str(authfile), try_auth_none=False)
    assert str(manager.default_passwords[None]) == "cluster-pw"
    assert manager.passwords == []


def test_keyfile_three_field_line_scopes_the_key(tmp_path):
    # Claims (authfile-format.md): the middle field of a three-field line
    # is the filter - the documented "keyfile|db*|..." shape must key the
    # entry to that filter, not offer the key to every host.
    keyfile = tmp_path / "id_ed25519"
    keyfile.write_bytes(b"never parsed: keyfile load is deferred")
    authfile = tmp_path / "auth"
    authfile.write_text(f"keyfile|db*|{keyfile}\n")
    authfile.chmod(0o600)

    manager = AuthManager(default_user="u", auth_file=str(authfile), try_auth_none=False)
    assert manager.keys == [("db*", str(keyfile))]
    assert str(keyfile) in manager.deferred_keys


def test_pipe_inside_a_password_splits_as_documented(tmp_path):
    # Claims (authfile-format.md): "a | inside a password silently becomes
    # part of the filter... password|p@ss|word is indistinguishable from a
    # scoped entry" - a documented misparse, pinned so it can't drift.
    authfile = tmp_path / "auth"
    authfile.write_text("password|p@ss|word\n")
    authfile.chmod(0o600)

    manager = AuthManager(default_user="u", auth_file=str(authfile), try_auth_none=False)
    assert [(scope, str(pw)) for scope, pw in manager.passwords] == [("p@ss", "word")]
    assert not manager.default_passwords


def test_non_utf8_authfile_is_skipped_whole(tmp_path):
    # Claims (authfile-format.md, Security notes): "A file that isn't valid
    # UTF-8 is skipped whole with a warning... rather than loading a prefix
    # of its credentials" - the good first line must NOT load.
    authfile = tmp_path / "auth"
    authfile.write_bytes(b"good-prefix-pw\npassword|neptune|\xff\xfe\n")
    authfile.chmod(0o600)

    with pytest.warns(RuntimeWarning, match="not valid UTF-8"):
        manager = AuthManager(default_user="u", auth_file=str(authfile), try_auth_none=False)
    assert not manager.passwords
    assert not manager.default_passwords


def test_unsupported_three_field_type_never_lands_in_a_password_slot(tmp_path):
    # Purpose: a typo'd type on a scoped line must warn and load nothing -
    # falling through to a password slot would try "bogus" fleet-wide.
    authfile = tmp_path / "auth"
    authfile.write_text("bogus|neptune|value\n")
    authfile.chmod(0o600)

    with pytest.warns(RuntimeWarning, match="Unsupported auth type"):
        manager = AuthManager(default_user="u", auth_file=str(authfile), try_auth_none=False)
    assert not manager.passwords
    assert not manager.default_passwords


@pytest.mark.parametrize(("plaintext", "expected"), [(b"", ""), (b"secret", "secret")])
def test_encrypted_password_decodes_once_even_when_empty(monkeypatch, plaintext, expected):
    # History: __str__ cached on "is None" - an empty decrypted password is
    # falsy, and caching on truthiness re-ran the decrypt on every call.
    # The bytes-to-str decode is load-bearing too: the TypeError from
    # returning bytes was swallowed by try_auth's "Unusable password
    # value" skip, silently failing every PKCSOAEP entry.
    calls = []

    class _Ring:
        def decrypt_binary(self, ciphertext):
            calls.append(ciphertext)
            return plaintext

    monkeypatch.setattr(RSAES_OAEP_Text, "decoder_ring", property(lambda self: _Ring()))
    entry = RSAES_OAEP_Text("eA==")
    assert str(entry) == expected
    assert str(entry) == expected  # second call must hit the cache
    assert len(calls) == 1
