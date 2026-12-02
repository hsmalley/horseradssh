"""Pytest conversion of the legacy PKCS round-trip script (Phase 2.1).

The original asserted nothing (it printed) and required a real
~/.ssh/id_rsa. Keys are generated here instead, so the suite is hermetic
and CI-safe.
"""

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from radssh.pkcs import PKCS_OAEP, PKCSError

PLAINTEXTS = ["Correct Horse Battery Staple", "PurpleMonkeyDishwasher", "Klaatu Barada Nikto"]


def _write_keys(tmp_path, *, encryption, priv_format, name="id_rsa"):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = tmp_path / name
    private.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=priv_format,
            encryption_algorithm=encryption,
        )
    )
    public = tmp_path / f"{name}.pub"
    public.write_bytes(
        key.public_key().public_bytes(
            encoding=serialization.Encoding.OpenSSH,
            format=serialization.PublicFormat.OpenSSH,
        )
    )
    return private, public


@pytest.fixture
def pem_keys(tmp_path):
    return _write_keys(
        tmp_path,
        encryption=serialization.NoEncryption(),
        priv_format=serialization.PrivateFormat.TraditionalOpenSSL,
    )


def test_public_encrypt_private_decrypt_roundtrip(pem_keys):
    private_pem, public_openssh = pem_keys
    public = PKCS_OAEP(str(public_openssh))
    private = PKCS_OAEP(str(private_pem))
    if private.unsupported:
        pytest.skip("PKCS1_OAEP unavailable in this environment")

    cipher_sets = [
        [public.encrypt(text) for text in PLAINTEXTS],
        [public.encrypt(text) for text in PLAINTEXTS],
        [private.encrypt(text) for text in PLAINTEXTS],
        [private.encrypt(text) for text in PLAINTEXTS],
    ]
    # OAEP is randomized: every ciphertext must be distinct
    flat = [cipher for ciphers in cipher_sets for cipher in ciphers]
    assert len(set(flat)) == len(flat)

    for index, text in enumerate(PLAINTEXTS):
        for ciphers in cipher_sets:
            assert private.decrypt(ciphers[index]) == text


def test_public_only_key_cannot_decrypt(pem_keys):
    _, public_openssh = pem_keys
    public = PKCS_OAEP(str(public_openssh))
    if public.unsupported:
        pytest.skip("PKCS1_OAEP unavailable in this environment")
    ciphertext = public.encrypt("secret")
    with pytest.raises(PKCSError):
        public.decrypt(ciphertext)


def test_openssh_format_private_key_roundtrip(tmp_path):
    # Phase 0.6: ssh-keygen's default format must load (audit finding 17)
    private, _ = _write_keys(
        tmp_path,
        encryption=serialization.NoEncryption(),
        priv_format=serialization.PrivateFormat.OpenSSH,
        name="id_openssh",
    )
    ring = PKCS_OAEP(str(private))
    if ring.unsupported:
        pytest.skip("PKCS1_OAEP unavailable in this environment")
    ciphertext = ring.encrypt("openssh-format-secret")
    assert ring.decrypt(ciphertext) == "openssh-format-secret"


def test_encrypted_openssh_key_with_passphrase(tmp_path):
    private, _ = _write_keys(
        tmp_path,
        encryption=serialization.BestAvailableEncryption(b"correct horse"),
        priv_format=serialization.PrivateFormat.OpenSSH,
        name="id_encrypted",
    )
    ring = PKCS_OAEP(str(private), default_passphrase=b"correct horse")
    if ring.unsupported:
        pytest.skip("PKCS1_OAEP unavailable in this environment")
    ciphertext = ring.encrypt("encrypted-secret")
    assert ring.decrypt(ciphertext) == "encrypted-secret"

    wrong = PKCS_OAEP(str(private), default_passphrase=b"wrong")
    if wrong.unsupported:
        pytest.skip("PKCS1_OAEP unavailable in this environment")
    with pytest.raises(PKCSError):
        wrong.encrypt("will not load")
