"""PKCS round-trip tests: keys are generated here, so the suite is
hermetic and CI-safe (no real ~/.ssh/id_rsa required)."""

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from radssh.pkcs import PKCS_OAEP, PKCSError

# Looks like an OpenSSH-format private key; parses as nothing (see the defer test).
OPENSSH_KEY_HEADER = (
    "-----BEGIN OPENSSH PRIVATE KEY-----\nbogus\n-----END OPENSSH PRIVATE KEY-----\n"
)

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


def test_oaep_hash_defaults_to_sha256_and_sha1_still_roundtrips(pem_keys):
    # New ciphertext is SHA-256 (PKCSOAEP256 lines); SHA-1 stays available
    # to decode legacy PKCSOAEP lines — and a wrong-hash pairing must fail
    # closed with PKCSError, never return garbage
    private_pem, _ = pem_keys
    modern = PKCS_OAEP(str(private_pem))
    legacy = PKCS_OAEP(str(private_pem), oaep_hash="sha1")

    c_modern = modern.encrypt("modern-secret")
    c_legacy = legacy.encrypt("legacy-secret")

    assert modern.decrypt(c_modern) == "modern-secret"
    assert legacy.decrypt(c_legacy) == "legacy-secret"
    with pytest.raises(PKCSError):
        legacy.decrypt(c_modern)
    with pytest.raises(PKCSError):
        modern.decrypt(c_legacy)


def test_unknown_oaep_hash_is_rejected(pem_keys):
    private_pem, _ = pem_keys
    ring = PKCS_OAEP(str(private_pem), oaep_hash="md5")
    with pytest.raises(PKCSError, match="Unsupported OAEP hash"):
        ring.encrypt("never")


def test_public_only_key_cannot_decrypt(pem_keys):
    _, public_openssh = pem_keys
    public = PKCS_OAEP(str(public_openssh))
    ciphertext = public.encrypt("secret")
    with pytest.raises(PKCSError):
        public.decrypt(ciphertext)


def test_openssh_format_private_key_roundtrip(tmp_path):
    # ssh-keygen's default format must load
    private, _ = _write_keys(
        tmp_path,
        encryption=serialization.NoEncryption(),
        priv_format=serialization.PrivateFormat.OpenSSH,
        name="id_openssh",
    )
    ring = PKCS_OAEP(str(private))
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
    ciphertext = ring.encrypt("encrypted-secret")
    assert ring.decrypt(ciphertext) == "encrypted-secret"

    wrong = PKCS_OAEP(str(private), default_passphrase=b"wrong")
    with pytest.raises(PKCSError):
        wrong.encrypt("will not load")


def test_recognizes_and_defers_openssh_format(tmp_path):
    # ssh-keygen's default format must be recognized and deferred.
    # The body is deliberately bogus: cipher_object stays None precisely
    # because nothing parses the file until first use.
    keyfile = tmp_path / "id_rsa"
    keyfile.write_text(OPENSSH_KEY_HEADER)
    ring = PKCS_OAEP(str(keyfile))
    assert ring.keydata is not None
    assert ring.cipher_object is None  # deferred to first use, not rejected


def test_rejects_unrecognized_format(tmp_path):
    keyfile = tmp_path / "id_rsa"
    keyfile.write_text("this is not a key\n")
    with pytest.raises(PKCSError):
        PKCS_OAEP(str(keyfile))


def test_tolerates_missing_keyfile(tmp_path):
    ring = PKCS_OAEP(str(tmp_path / "no_such_key"))
    assert ring.keydata is None
    assert ring.cipher_object is None


def test_prompted_passphrase_is_encoded_for_cryptography(tmp_path, monkeypatch):
    # user_password returns str; cryptography's password= wants bytes and
    # raises "Cannot convert str instance to a buffer" - so the interactive
    # passphrase path could prompt, collect a password, and still never load
    # the key. Pin the encode: prompt returns str, ring loads anyway.
    private, _public = _write_keys(
        tmp_path,
        encryption=serialization.BestAvailableEncryption(b"correct horse"),
        priv_format=serialization.PrivateFormat.TraditionalOpenSSL,
        name="id_prompted",
    )
    ring = PKCS_OAEP(str(private))
    monkeypatch.setattr("radssh.pkcs.user_password", lambda _prompt: "correct horse")
    assert ring.decrypt(ring.encrypt("s3cret")) == "s3cret"


def test_pkcs8_pem_headers_are_accepted(tmp_path):
    # load_pem_private_key accepts PKCS#8; PKCS_OAEP.__init__'s header
    # gate must not refuse "BEGIN PRIVATE KEY" / "BEGIN ENCRYPTED PRIVATE
    # KEY" - what openssl genpkey and most modern tools emit
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    path = tmp_path / "id_pkcs8"
    path.write_bytes(pem)
    ring = PKCS_OAEP(str(path))
    assert ring.decrypt(ring.encrypt("pw8")) == "pw8"


def test_main_masks_decrypted_values_unless_show_is_requested(monkeypatch, capsys):
    # The CLI's whole job is decrypting authfile secrets; its output lands
    # in scrollback, shell logs, and captured terminals, so the default
    # must print the length, not the value
    import radssh.pkcs as pkcs_mod

    class StubPKCS:
        def __init__(self, keypath, oaep_hash="sha256"):
            self.keyfile = keypath

        def decrypt(self, value):
            return "S3cret-Passw0rd"

        def encrypt(self, value):
            return "ciphertext"

    monkeypatch.setattr(pkcs_mod, "PKCS_OAEP", StubPKCS)
    pkcs_mod.main(["-d", "blob"])
    out = capsys.readouterr().out
    assert "S3cret-Passw0rd" not in out
    assert "15 chars" in out

    pkcs_mod.main(["-d", "--show", "blob"])
    assert "S3cret-Passw0rd" in capsys.readouterr().out


def test_main_reports_failed_operands_without_a_traceback(tmp_path, capsys):
    # Pre-fix: a missing key surfaced as a bare PKCSError traceback on the
    # first operand and the CLI died; it is a diagnostic tool and must
    # report the failure per operand and keep going (the hint is --key=)
    import radssh.pkcs as pkcs_mod

    pkcs_mod.main(["--key=" + str(tmp_path / "no-such-key"), "-d", "AAAA", "BBBB"])
    out = capsys.readouterr().out
    assert "[AAAA] -> [FAILED:" in out
    assert "[BBBB] -> [FAILED:" in out


def test_main_roundtrips_a_value_through_the_selected_key(pem_keys, capsys):
    # History oracle: main() takes operands as plaintext in encrypt mode and
    # base64 ciphertext after -d, per its docstring. Purpose oracle: the CLI
    # round-trips a value through the selected key and OAEP hash.
    import radssh.pkcs as pkcs_mod

    private_pem, _public = pem_keys
    pkcs_mod.main([f"--key={private_pem}", "--sha256", PLAINTEXTS[0]])
    encrypted = capsys.readouterr().out.rsplit("] -> [", 1)[-1].rstrip("]\n")
    pkcs_mod.main([f"--key={private_pem}", "--sha256", "-d", "--show", encrypted])
    assert f"-> [{PLAINTEXTS[0]}]" in capsys.readouterr().out


def test_main_uses_the_default_key_under_home(monkeypatch, capsys, tmp_path):
    # History oracle: main() documents ~/.ssh/id_rsa as the default key.
    # Purpose oracle: that default resolves through HOME to a usable key.
    import radssh.pkcs as pkcs_mod

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # expanduser on Windows
    (tmp_path / ".ssh").mkdir()
    private, _public = _write_keys(
        tmp_path / ".ssh",
        encryption=serialization.NoEncryption(),
        priv_format=serialization.PrivateFormat.TraditionalOpenSSL,
    )
    pkcs_mod.main([PLAINTEXTS[1]])
    out = capsys.readouterr().out
    assert f"Using RSA keyfile: [{private}]" in out
    assert f"[{PLAINTEXTS[1]}] -> [" in out
    assert "FAILED" not in out
