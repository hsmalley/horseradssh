"""
Regression tests for Phase 1.6 (docs/planning/01-modernization.md):
known_hosts must read modern host-key types. Audit evidence 4 fed an
ssh-ed25519 and an ecdsa-sha2-nistp384 line to matching_keys and got
nothing back.
"""

import base64
import shutil
import struct
import subprocess
from pathlib import Path

import paramiko
import pytest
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


def test_host_certificate_line_matches_plain_key(tmp_path):
    """A cert-typed line loads the embedded key and compares identically to
    the plain host key — the basis for cert-pinned verification (backlog C)."""
    if not shutil.which("ssh-keygen"):
        pytest.skip("ssh-keygen unavailable")
    host_key = tmp_path / "host_key"
    ca_key = tmp_path / "ca_key"
    subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(host_key), "-q"], check=True)
    subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(ca_key), "-q"], check=True)
    subprocess.run(
        ["ssh-keygen", "-s", str(ca_key), "-I", "test-host", "-h", f"{host_key}.pub"],
        check=True,
        capture_output=True,
    )
    cert_blob = (tmp_path / "host_key-cert.pub").read_text().split()[1]
    plain_blob = (tmp_path / "host_key.pub").read_text().split()[1]
    cert_entry = HostKeyEntry.from_line(f"myhost ssh-ed25519-cert-v01@openssh.com {cert_blob}")
    plain_entry = HostKeyEntry.from_line(f"myhost ssh-ed25519 {plain_blob}")
    assert cert_entry is not None
    assert plain_entry is not None
    assert cert_entry.key.get_name() == plain_entry.key.get_name() == "ssh-ed25519"
    assert cert_entry.key.get_fingerprint() == plain_entry.key.get_fingerprint()


def test_conditional_add_does_not_hold_the_lock_while_prompting(monkeypatch):
    # Pre-fix: the module lock was held across the y/n/a prompt, so every
    # other thread that only wanted to load or look up keys blocked behind
    # a human answer. Prompts stay serialized by console_mutex instead.
    import threading

    import radssh.known_hosts as kh

    monkeypatch.setattr(kh, "unconditional_add", False)
    observed = []

    def probe_lock():
        acquired = kh._lock.acquire(timeout=0.5)
        if acquired:
            kh._lock.release()
        observed.append(acquired)

    def fake_prompt(prompt):
        probe = threading.Thread(target=probe_lock)
        probe.start()
        probe.join()
        return "N"

    monkeypatch.setattr(kh, "user_input", fake_prompt)
    hosts = KnownHosts()
    key = paramiko.RSAKey.generate(2048)
    assert hosts.conditional_add("h.example", key) is False
    assert hosts._lines == [], "a declined key must not be added"
    assert observed == [True], "module lock was still held during the prompt"
