"""
Regression tests for Phase 1.6 (docs/planning/01-modernization.md):
known_hosts must read modern host-key types. Audit evidence 4 fed an
ssh-ed25519 and an ecdsa-sha2-nistp384 line to matching_keys and got
nothing back.
"""

import base64
import os
import shutil
import stat
import struct
import subprocess
from pathlib import Path

import paramiko
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from nacl.signing import SigningKey  # PyNaCl ships with Paramiko

from radssh.known_hosts import HostKeyEntry, KnownHosts, UnreadableKey
from radssh.ssh import DEFAULT_HOSTKEY_ALGORITHMS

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


def test_default_hostkeyalgorithms_prefers_ed25519_and_omits_dss():
    # Import the value, not the source text: a grep against ssh.py breaks on
    # any reformat and silently passes if the string is merely reflowed
    algorithms = DEFAULT_HOSTKEY_ALGORITHMS.split(",")
    assert algorithms[0] == "ssh-ed25519"
    assert "ssh-dss" not in algorithms  # Paramiko 4+ removed DSSKey: never offered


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


# --- verify_transport_key: the security-relevant verification path --------


def _write_kh(path, lines):
    path.write_text("".join(line + "\n" for line in lines))
    return str(path)


def _fake_transport(key, peer="198.51.100.4"):
    from types import SimpleNamespace

    return SimpleNamespace(
        get_remote_server_key=lambda: key,
        getpeername=lambda: (peer, 22),
    )


def _sshconfig(user_kh, sys_kh, strict="yes", **extra):
    config = {
        "userknownhostsfile": user_kh,
        "globalknownhostsfile": sys_kh,
        "stricthostkeychecking": strict,
        "checkhostip": "no",
        "hashknownhosts": "no",
    }
    config.update(extra)
    return config


def test_verify_transport_key_accepts_a_matching_record(tmp_path):
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    recorded = _write_kh(tmp_path / "known_hosts", [f"h.test {key.get_name()} {key.get_base64()}"])
    config = _sshconfig(recorded, str(tmp_path / "no_sys_file"))
    # strict mode, matching key: verification passes and adds nothing
    kh.verify_transport_key(_fake_transport(key), "h.test", 22, config)
    assert len(Path(recorded).read_text().splitlines()) == 1


def test_verify_transport_key_rejects_a_conflicting_record(tmp_path):
    import radssh.known_hosts as kh

    recorded_key = paramiko.RSAKey.generate(2048)
    offered = paramiko.RSAKey.generate(2048)
    recorded = _write_kh(
        tmp_path / "known_hosts", [f"h.test {recorded_key.get_name()} {recorded_key.get_base64()}"]
    )
    config = _sshconfig(recorded, str(tmp_path / "no_sys_file"))
    with pytest.raises(Exception) as excinfo:
        kh.verify_transport_key(_fake_transport(offered), "h.test", 22, config)
    assert "failed SSH key validation" in str(excinfo.value)
    assert "conflicting entry" in str(excinfo.value)


def test_verify_transport_key_strict_mode_refuses_a_missing_record(tmp_path):
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    config = _sshconfig(str(tmp_path / "empty"), str(tmp_path / "no_sys_file"), strict="yes")
    with pytest.raises(Exception) as excinfo:
        kh.verify_transport_key(_fake_transport(key), "h.test", 22, config)
    assert "Missing known_hosts entry for: h.test" in str(excinfo.value)


def test_verify_transport_key_prompt_mode_declined_by_user(tmp_path, monkeypatch):
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    monkeypatch.setattr(kh, "user_input", lambda prompt: "N")
    config = _sshconfig(str(tmp_path / "empty"), str(tmp_path / "no_sys_file"), strict="ask")
    with pytest.raises(Exception) as excinfo:
        kh.verify_transport_key(_fake_transport(key), "h.test", 22, config)
    assert "Declined host key" in str(excinfo.value)


def test_verify_transport_key_ask_mode_records_an_accepted_key(tmp_path, monkeypatch):
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    monkeypatch.setattr(kh, "user_input", lambda prompt: "Y")
    user_kh = tmp_path / "known_hosts"
    config = _sshconfig(str(user_kh), str(tmp_path / "no_sys_file"), strict="ask")
    kh.verify_transport_key(_fake_transport(key), "h.test", 22, config)
    content = user_kh.read_text()
    assert f"h.test {key.get_name()} {key.get_base64()}" in content


def test_verify_transport_key_strict_mode_checks_the_ip_too(tmp_path):
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    recorded = _write_kh(tmp_path / "known_hosts", [f"h.test {key.get_name()} {key.get_base64()}"])
    config = _sshconfig(recorded, str(tmp_path / "no_sys_file"), strict="yes", checkhostip="yes")
    with pytest.raises(Exception) as excinfo:
        kh.verify_transport_key(_fake_transport(key), "h.test", 22, config)
    assert "Missing known_hosts entry for IP: 198.51.100.4 (h.test)" in str(excinfo.value)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_save_creates_owner_only_file(tmp_path):
    target = tmp_path / "known_hosts"
    KnownHosts().save(str(target))
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_save_tightens_existing_file_and_keeps_its_lines(tmp_path):
    # Audit 2.5: save() wrote with the process umask, so a 0644 known_hosts
    # stayed group/world - and anyone who can write it can mint a trusted
    # host key. The lines must survive the rewrite untouched.
    target = tmp_path / "known_hosts"
    original = _ed25519_line() + "\n"
    target.write_text(original)
    target.chmod(0o644)

    KnownHosts(str(target)).save()

    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert target.read_text() == original


def test_from_line_rejections_are_not_double_wrapped():
    # from_line raises UnreadableKey for reasons it has already worked out
    # (unknown key type, no DSSKey support in this Paramiko); the generic
    # handler must not wrap those in a second "Invalid known_hosts line"
    # layer that buries the real reason.
    with pytest.raises(UnreadableKey) as unknown:
        HostKeyEntry.from_line("myhost ssh-unsupported-key AAAAB3NzaC1kc2M=")
    # The rejection's own reason survives as args[0]; a double-wrap would
    # replace it with "Invalid known_hosts line (...)"
    assert unknown.value.args[0] == "Unsupported key type"
