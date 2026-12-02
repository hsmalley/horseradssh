"""
Regression tests for Phase 1.6 (docs/planning/01-modernization.md):
known_hosts must read modern host-key types. Audit evidence 4 fed an
ssh-ed25519 and an ecdsa-sha2-nistp384 line to matching_keys and got
nothing back.
"""

import base64
import struct
from pathlib import Path

import paramiko
from cryptography.hazmat.primitives.asymmetric import ec
from nacl.signing import SigningKey  # PyNaCl ships with Paramiko

from radssh.known_hosts import HostKeyEntry, KnownHosts

REPO_ROOT = Path(__file__).resolve().parent.parent
HOST = "web1.example.org"


def _line(key, host=HOST):
    return f"{host} {key.get_name()} {base64.b64encode(key.asbytes()).decode()}"


def _ed25519_line(host=HOST):
    # Ed25519Key has no generate(); build the wire blob from a real key.
    raw = SigningKey.generate().verify_key.encode()
    blob = (
        struct.pack(">I", len(b"ssh-ed25519")) + b"ssh-ed25519" + struct.pack(">I", len(raw)) + raw
    )
    return f"{host} ssh-ed25519 {base64.b64encode(blob).decode()}"


def test_ed25519_line_loads():
    entry = HostKeyEntry.from_line(_ed25519_line())
    assert entry is not None
    assert entry.key.get_name() == "ssh-ed25519"


def test_ecdsa_nistp384_line_loads():
    key = paramiko.ECDSAKey.generate(curve=ec.SECP384R1())
    entry = HostKeyEntry.from_line(_line(key))
    assert entry is not None
    assert entry.key.get_name() == "ecdsa-sha2-nistp384"


def test_ecdsa_nistp521_line_loads():
    key = paramiko.ECDSAKey.generate(curve=ec.SECP521R1())
    entry = HostKeyEntry.from_line(_line(key))
    assert entry is not None
    assert entry.key.get_name() == "ecdsa-sha2-nistp521"


def test_matching_keys_returns_modern_types(tmp_path):
    # same shape as audit evidence 4, which previously yielded nothing
    kh = tmp_path / "known_hosts"
    kh.write_text(
        _ed25519_line() + "\n" + _line(paramiko.ECDSAKey.generate(curve=ec.SECP384R1())) + "\n"
    )
    names = {entry.key.get_name() for entry in KnownHosts(str(kh)).matching_keys(HOST)}
    assert names == {"ssh-ed25519", "ecdsa-sha2-nistp384"}


def test_default_hostkeyalgorithms_prefers_ed25519():
    source = (REPO_ROOT / "radssh" / "ssh.py").read_text()
    assert '"ssh-ed25519,ecdsa-sha2-nistp256,ssh-rsa"' in source
