"""Tests for authmgr._importKey: key-type fallback, reporting, passphrases."""

import shutil
import subprocess

import paramiko
import pytest

import radssh.authmgr as authmgr
from radssh.authmgr import _importKey

PASSPHRASE = "correct horse battery staple"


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
