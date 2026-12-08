"""
Regression tests for known_hosts reading modern host-key types:
ssh-ed25519 and ecdsa-sha2-nistp384 lines must come back from
matching_keys.
"""

import base64
import logging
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


def _first_key(host, path, port=22):
    """First entry matching `host` in the file at `path`, else None."""
    import radssh.known_hosts as kh

    return next(kh.load(str(path)).matching_keys(host, port), None)


class _TtyStub:
    """stdin that claims to be a terminal (pytest's captured one does not)."""

    def isatty(self):
        return True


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
    # OpenSSH 8.8 disabled SHA-1 host signatures: the TOFU fallback must not
    # offer the weakest type first. Legacy RSA-only hosts set HostKeyAlgorithms.
    assert "ssh-rsa" not in algorithms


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
    monkeypatch.setattr("sys.stdin", _TtyStub())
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


def test_verify_transport_key_messages_show_one_based_line_numbers(tmp_path):
    # Pre-fix: the four operator-facing refusals printed the 0-based _lines
    # index, sending the operator to the wrong known_hosts line (off by one)
    # during a possible-spoofing incident. load()'s skip messages always
    # printed lineno + 1; the refusals must match
    import radssh.known_hosts as kh

    recorded_key = paramiko.RSAKey.generate(2048)
    offered = paramiko.RSAKey.generate(2048)
    recorded = _write_kh(
        tmp_path / "known_hosts",
        [
            "# first line is a comment",
            f"h.test {recorded_key.get_name()} {recorded_key.get_base64()}",
        ],
    )
    config = _sshconfig(recorded, str(tmp_path / "no_sys_file"))
    with pytest.raises(kh.HostKeyError) as excinfo:
        kh.verify_transport_key(_fake_transport(offered), "h.test", 22, config)
    assert f"{recorded}:2]" in str(excinfo.value)


def test_verify_transport_key_refuses_a_revoked_key(tmp_path):
    # An @revoked line names a key that must never
    # be accepted again, however perfect its fingerprint match is. Before
    # this check the exact match returned "already present" and the
    # connection proceeded - revocation silently did nothing.
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    recorded = _write_kh(
        tmp_path / "known_hosts",
        [f"@revoked h.test {key.get_name()} {key.get_base64()}"],
    )
    config = _sshconfig(recorded, str(tmp_path / "no_sys_file"))
    with pytest.raises(kh.HostKeyError) as excinfo:
        kh.verify_transport_key(_fake_transport(key), "h.test", 22, config)
    assert "@revoked" in str(excinfo.value)


def test_verify_transport_key_revocation_names_exactly_one_key(tmp_path):
    # Pins the key-equality oracle: @revoked names ONE key, so a
    # distinct key of the same type falls through to "no record", never an
    # over-broad revocation. Passes before and after the blob-equality
    # change - it exists so a future fingerprint/type shortcut fails here
    import radssh.known_hosts as kh

    revoked = paramiko.RSAKey.generate(2048)
    offered = paramiko.RSAKey.generate(2048)
    recorded = _write_kh(
        tmp_path / "known_hosts",
        [f"@revoked h.test {revoked.get_name()} {revoked.get_base64()}"],
    )
    config = _sshconfig(recorded, str(tmp_path / "no_sys_file"))
    with pytest.raises(kh.HostKeyError) as excinfo:
        kh.verify_transport_key(_fake_transport(offered), "h.test", 22, config)
    assert "@revoked" not in str(excinfo.value)
    assert "Missing known_hosts entry" in str(excinfo.value)


def test_revocation_beats_permissive_strict_mode(tmp_path):
    # OpenSSH rejects revoked keys under any StrictHostKeyChecking, including
    # "no": revocation is not a strict-mode feature
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    recorded = _write_kh(
        tmp_path / "known_hosts",
        [f"@revoked h.test {key.get_name()} {key.get_base64()}"],
    )
    config = _sshconfig(recorded, str(tmp_path / "no_sys_file"), strict="no")
    with pytest.raises(kh.HostKeyError) as excinfo:
        kh.verify_transport_key(_fake_transport(key), "h.test", 22, config)
    assert "@revoked" in str(excinfo.value)


def test_verify_transport_key_refuses_unsupported_cert_authority(tmp_path):
    # @cert-authority cannot be validated (paramiko exposes no CA-signature
    # API), so a matching CA line must refuse loudly instead of letting a
    # fingerprint comparison stand in for CA validation
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    recorded = _write_kh(
        tmp_path / "known_hosts",
        [f"@cert-authority h.test {key.get_name()} {key.get_base64()}"],
    )
    config = _sshconfig(recorded, str(tmp_path / "no_sys_file"))
    with pytest.raises(kh.HostKeyError) as excinfo:
        kh.verify_transport_key(_fake_transport(key), "h.test", 22, config)
    assert "@cert-authority" in str(excinfo.value)


def test_revoked_line_for_another_key_is_not_a_conflict(tmp_path):
    # A revocation of key A must not reject a different offered key B as a
    # "conflicting entry": B has no record at all, so strict mode refuses it
    # as missing - the same path as an empty file
    import radssh.known_hosts as kh

    revoked = paramiko.RSAKey.generate(2048)
    offered = paramiko.RSAKey.generate(2048)
    recorded = _write_kh(
        tmp_path / "known_hosts",
        [f"@revoked h.test {revoked.get_name()} {revoked.get_base64()}"],
    )
    config = _sshconfig(recorded, str(tmp_path / "no_sys_file"))
    with pytest.raises(kh.HostKeyError) as excinfo:
        kh.verify_transport_key(_fake_transport(offered), "h.test", 22, config)
    assert "Missing known_hosts entry" in str(excinfo.value)
    assert "conflicting entry" not in str(excinfo.value)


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
    monkeypatch.setattr("sys.stdin", _TtyStub())
    config = _sshconfig(str(tmp_path / "empty"), str(tmp_path / "no_sys_file"), strict="ask")
    with pytest.raises(Exception) as excinfo:
        kh.verify_transport_key(_fake_transport(key), "h.test", 22, config)
    assert "Declined host key" in str(excinfo.value)


def test_verify_transport_key_ask_mode_records_an_accepted_key(tmp_path, monkeypatch):
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    monkeypatch.setattr(kh, "user_input", lambda prompt: "Y")
    monkeypatch.setattr("sys.stdin", _TtyStub())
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


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_save_leaves_non_regular_file_alone():
    # Real-world fleet run: UserKnownHostsFile /dev/null (the OpenSSH idiom
    # for "record nothing") made save() fchmod the device node. That raised
    # EPERM for a normal user - and connection_worker read it as a host-key
    # failure and closed the connection, so every host in the fleet dropped.
    # As root the fchmod would instead have chmod'ed /dev/null itself to 0600.
    before = stat.S_IMODE(os.stat(os.devnull).st_mode)
    KnownHosts().save(os.devnull)
    assert stat.S_IMODE(os.stat(os.devnull).st_mode) == before


@pytest.mark.skipif(os.name != "posix", reason="symlinks with permission bits")
def test_save_follows_a_symlinked_known_hosts(tmp_path):
    # Deliberate: dotfiles setups symlink known_hosts, and OpenSSH follows
    # the link too. save() writes through it - the regular-file and ownership
    # checks run on the opened target - instead of replacing the link with a
    # regular file (what O_NOFOLLOW + rename would have done).
    target = tmp_path / "real_known_hosts"
    link = tmp_path / "known_hosts"
    original = _ed25519_line()  # fresh random key per call: capture, then compare
    target.write_text(original + "\n")
    target.chmod(0o600)
    link.symlink_to(target)
    key = paramiko.RSAKey.generate(2048)
    kh = KnownHosts(str(target))  # load the existing line, so the rewrite must keep it
    kh.add("other.test", key)
    kh.save(str(link))
    assert link.is_symlink()
    saved = target.read_text()
    assert original in saved  # original content untouched
    assert key.get_base64() in saved  # the write went through the link
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_verify_transport_key_accepts_devnull_user_file(tmp_path):
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    config = _sshconfig(os.devnull, str(tmp_path / "no_sys_file"), strict="no")
    kh.verify_transport_key(_fake_transport(key), "h.test", 22, config)
    # Nothing is written to /dev/null, but the key stays trusted for this
    # session - that is what OpenSSH does with the same setting.
    assert [e.key for e in kh.load(os.devnull).matching_keys("h.test", 22)]


def test_from_line_rejections_are_not_double_wrapped():
    # from_line raises UnreadableKey for reasons it has already worked out
    # (unknown key type, no DSSKey support in this Paramiko); the generic
    # handler must not wrap those in a second "Invalid known_hosts line"
    # layer that buries the real reason.
    with pytest.raises(UnreadableKey) as unknown:
        line = "myhost ssh-unsupported-key AAAAB3NzaC1kc2M="
        HostKeyEntry.from_line(line, 3, "kh-file")
    # The rejection's own reason survives as args[0] - a double-wrap would
    # replace it with "Invalid known_hosts line (...)" - and the whole
    # context rides along beside it
    assert unknown.value.args == ("Unsupported key type", line, 3, "kh-file")


def test_conditional_add_fails_loudly_when_stdin_is_not_a_terminal(monkeypatch):
    # Headless (redirected stdin) must not die inside input() with a bare
    # EOFError in a dispatcher thread - a failed connect with no hint
    # that a prompt was the cause. Fail with host, fingerprint, and fix.
    import io

    import radssh.known_hosts as kh

    monkeypatch.setattr(kh, "unconditional_add", False)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))  # isatty() -> False
    hosts = KnownHosts()
    key = paramiko.RSAKey.generate(2048)
    with pytest.raises(kh.HostKeyError) as exc:
        hosts.conditional_add("newhost.example", key)
    # The whole message, fragment by fragment: each string piece is a
    # mutation site, and a substring assert lets a mangled fragment pass
    assert str(exc.value) == (
        f"New {key.get_name()} key for newhost.example "
        f"(fingerprint [{kh.printable_fingerprint(key)}]) "
        "needs confirmation, but stdin is not a terminal. Connect once from a "
        "terminal to accept it, or set StrictHostKeyChecking=yes with this key "
        "already in known_hosts (StrictHostKeyChecking=no accepts new keys "
        "without asking)."
    )
    # The prompt never ran: nothing was added on the way to the failure
    assert hosts._lines == []


def test_load_reloads_when_the_file_changes(tmp_path):
    # The cache must not outlive the file: a key added by another tool
    # mid-session has to reach verification. The size/mtime signature
    # reloads the file on the next lookup.
    import os

    path = tmp_path / "known_hosts"
    first = paramiko.RSAKey.generate(2048)
    second = paramiko.RSAKey.generate(2048)
    path.write_text(_line(first, "one.example") + "\n")
    assert _first_key("one.example", path) is not None
    assert _first_key("two.example", path) is None

    # Another process appends a key; size alone already differs
    with open(path, "a") as f:
        f.write(_line(second, "two.example") + "\n")
    assert _first_key("two.example", path) is not None
    # and the reload sees the whole file, not just the new line
    assert _first_key("one.example", path) is not None
    assert os.path.exists(path)


def test_line_parser_accepts_tabs_and_double_spaces():
    # split() must accept tabs and double spaces: split(" ") rejects those
    # lines as UnreadableKey, logging an error and silently dropping a
    # real key
    key = paramiko.RSAKey.generate(2048)
    line = _line(key)
    assert HostKeyEntry.from_line(line.replace(" ", "\t")) is not None
    assert HostKeyEntry.from_line(line.replace(" ", "  ")) is not None


def test_checkhostip_checks_the_configured_target_not_the_jump_host(tmp_path):
    # CheckHostIP must compare the configured target: getpeername() on a
    # tunneled connection reports the jump host, so (strict=yes) a
    # perfectly pinned target would raise HostKeyError
    from types import SimpleNamespace

    from radssh import known_hosts as kh

    key = paramiko.ECDSAKey.generate(curve=ec.SECP384R1())
    target, jump = "198.51.100.4", "203.0.113.9"
    user_kh = tmp_path / "known_hosts"
    user_kh.write_text(_line(key, "web1.example.org") + "\n" + _line(key, target) + "\n")
    empty = tmp_path / "empty_known_hosts"
    empty.write_text("")
    t = SimpleNamespace(
        get_remote_server_key=lambda: key,
        getpeername=lambda: (jump, 2222),
        radssh_peer=(target, 22),
    )
    sshconfig = {
        "userknownhostsfile": str(user_kh),
        "globalknownhostsfile": str(empty),
        "stricthostkeychecking": "yes",
        "checkhostip": "yes",
    }
    # Pre-fix this raised "Missing known_hosts entry for IP: 203.0.113.9"
    kh.verify_transport_key(t, "web1.example.org", 22, sshconfig)
    # The claim has two sides: with a configured target the jump host's
    # address is never compared; without one, getpeername() is what gets
    # checked, and the unpinned jump address must still be refused
    del t.radssh_peer
    with pytest.raises(kh.HostKeyError, match="203\\.0\\.113\\.9"):
        kh.verify_transport_key(t, "web1.example.org", 22, sshconfig)


# The next two pin EFFICIENCY through private state - AGENTS.md forbids
# that and gives efficiency to benchmarks/. Accepted deliberately:
# unbounded memory growth on misses has no behavioral oracle
def test_repeated_misses_do_not_grow_the_index(tmp_path):
    # _index is a defaultdict - READING it for a missing host creates the
    # key, so distinct misses must not grow the table for the session's life
    key = paramiko.RSAKey.generate(2048)
    path = tmp_path / "known_hosts"
    path.write_text(_line(key) + "\n")
    hosts = KnownHosts(str(path))
    before = len(hosts._index)
    for name in ("a.example", "b.example", "c.example"):
        assert list(hosts.matching_keys(name)) == []
    assert len(hosts._index) == before  # misses must not index


def test_parsed_entries_reuse_until_the_table_changes(tmp_path, monkeypatch):
    # A repeat lookup must be free (parsed entries are memoized - one
    # connect re-parses them otherwise); add() must drop the memo so a
    # newly accepted key is still found.
    import radssh.known_hosts as kh

    key1 = paramiko.RSAKey.generate(2048)
    key2 = paramiko.RSAKey.generate(2048)
    path = tmp_path / "known_hosts"
    path.write_text(_line(key1, "one.example") + "\n")
    hosts = KnownHosts(str(path))
    assert list(hosts.matching_keys("one.example"))

    real = kh.HostKeyEntry.from_line
    calls = []

    def counting(line, lineno=None, filename=None):
        calls.append(line)
        return real(line, lineno, filename)

    monkeypatch.setattr(kh.HostKeyEntry, "from_line", staticmethod(counting))
    assert list(hosts.matching_keys("one.example"))
    assert list(hosts.matching_keys("one.example"))
    assert calls == []  # memo hit: zero re-parses

    hosts.add("two.example", key2)
    found = list(hosts.matching_keys("two.example"))
    assert found and calls  # invalidation: the new entry parses and matches


def test_add_reload_add_does_not_lose_keys(tmp_path):
    # add() persisted but never refreshed the recorded file signature, so
    # the next load() saw its own write as an external edit, forked a SECOND
    # cached KnownHosts, and the two instances' saves truncated each other:
    # kh1.add -> load -> kh2.add -> kh1.add left only [host1, host3] on disk.
    import radssh.known_hosts as kh

    path = str(tmp_path / "known_hosts")
    key = paramiko.RSAKey.generate(2048)
    kh1 = kh.load(path)
    kh1.add("host1.example", key)
    kh2 = kh.load(path)
    assert kh2 is kh1, "a session's own write must not fork the cache"
    kh2.add("host2.example", key)
    kh1.add("host3.example", key)
    hosts = sorted(line.split()[0] for line in Path(path).read_text().splitlines() if line.strip())
    assert hosts == ["host1.example", "host2.example", "host3.example"]


def test_save_preserves_lines_written_by_another_tool(tmp_path):
    # Another tool appends a key between our load and our save: a
    # truncate-then-write must not erase a line this instance never saw.
    path = tmp_path / "known_hosts"
    path.write_text("")
    key = paramiko.RSAKey.generate(2048)
    hosts = KnownHosts(str(path))
    hosts.add("mine.example", key)
    with open(path, "a") as f:
        f.write(_line(key, "external.example") + "\n")
    hosts.add("mine2.example", key)
    names = {line.split()[0] for line in path.read_text().splitlines() if line.strip()}
    assert names == {"mine.example", "external.example", "mine2.example"}


def test_save_respects_an_externally_removed_line(tmp_path):
    # The flip side of the merge: if another tool removed a line (a
    # revocation), save() must not resurrect it from our stale copy.
    path = tmp_path / "known_hosts"
    path.write_text("")
    key = paramiko.RSAKey.generate(2048)
    hosts = KnownHosts(str(path))
    hosts.add("gone.example", key)
    path.write_text("")  # external tool empties the file
    hosts.add("stay.example", key)
    names = {line.split()[0] for line in path.read_text().splitlines() if line.strip()}
    assert names == {"stay.example"}


def test_load_stops_caching_a_deleted_file(tmp_path):
    # stat_key None must not count as "unchanged": a known_hosts deleted
    # mid-session stops vouching for its keys on the next lookup.
    import radssh.known_hosts as kh

    path = tmp_path / "known_hosts"
    key = paramiko.RSAKey.generate(2048)
    path.write_text(_line(key, "bye.example") + "\n")
    assert _first_key("bye.example", path) is not None
    path.unlink()
    assert len(kh.load(str(path))._lines) == 0
    assert _first_key("bye.example", path) is None


def test_checkhostip_ignores_a_non_ip_peer(tmp_path):
    # A ProxyCommand peer reports ("unknown", 0) and a tunneled radssh_peer
    # may hold a DNS name; neither is an IP, so CheckHostIP must skip its
    # IP pass instead of demanding an entry for the literal "unknown"
    # (or writing "host,unknown" into the file).
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    recorded = _write_kh(tmp_path / "known_hosts", [_line(key, "h.test")])
    before = Path(recorded).read_text()
    config = _sshconfig(recorded, str(tmp_path / "no_sys_file"), checkhostip="yes")
    for peer in ("unknown", "gateway.example.org"):
        kh.verify_transport_key(_fake_transport(key, peer=peer), "h.test", 22, config)
    assert Path(recorded).read_text() == before  # no IP pass, nothing written


def test_strict_off_and_accept_new_add_without_prompting(tmp_path):
    # "off"/"accept-new" must add silently: under a headless stdin the
    # "ask" path is a HostKeyError, not the add the setting promises.
    # "off" is deliberately stricter than OpenSSH - conflicts are still
    # refused, only the PROMPT disappears.
    import radssh.known_hosts as kh

    for mode in ("off", "accept-new"):
        key = paramiko.RSAKey.generate(2048)
        target = tmp_path / f"kh_{mode}"
        target.write_text("")
        config = _sshconfig(str(target), str(tmp_path / "no_sys_file"), strict=mode)
        kh.verify_transport_key(_fake_transport(key), "new.test", 22, config)
        assert "new.test" in target.read_text()


def test_a_line_matching_by_name_and_wildcard_yields_once(tmp_path):
    # "web1,* ..." is indexed under the exact name AND the wildcard scan;
    # matching_keys yielded the same lineno twice, so check_record saw
    # duplicate entries for one line.
    key = paramiko.RSAKey.generate(2048)
    path = _write_kh(tmp_path / "known_hosts", [f"web1,* {key.get_name()} {key.get_base64()}"])
    hosts = KnownHosts(str(path))
    assert len(list(hosts.matching_keys("web1"))) == 1
    assert len(list(hosts.matching_keys("web2"))) == 1  # wildcard-only still matches


# --- the StrictHostKeyChecking contract: one table per scenario ----------

STRICT_MODES = ["yes", "ask", "bogus", "accept-new", "no", "off"]


@pytest.mark.parametrize(
    "strict, recorded",
    [
        # A host with NO known_hosts entry at all: is the key recorded
        # without a prompt? ask/unrecognized reach conditional_add, which
        # raises headless instead of prompting (pytest's stdin is no tty).
        ("yes", False),
        ("ask", False),
        ("bogus", False),
        ("accept-new", True),  # OpenSSH accept-new: auto-add, no prompt
        ("no", True),
        ("off", True),
    ],
)
def test_strict_mode_records_a_new_host(tmp_path, strict, recorded):
    import radssh.known_hosts as kh

    target = tmp_path / "kh_new"
    target.write_text("")
    offered = paramiko.ECDSAKey.generate(curve=ec.SECP384R1())
    config = _sshconfig(str(target), str(tmp_path / "no_sys_file"), strict=strict)
    if recorded:
        kh.verify_transport_key(_fake_transport(offered), "new.test", 22, config)
        assert len(target.read_text().splitlines()) == 1
    else:
        with pytest.raises(kh.HostKeyError):
            kh.verify_transport_key(_fake_transport(offered), "new.test", 22, config)
        assert target.read_text() == ""


@pytest.mark.parametrize(
    "strict, recorded",
    [
        # The host IS pinned, but under a different key type: is a new type
        # accepted? accept-new must REFUSE it - OpenSSH adds only for hosts
        # with no entry at all, so a new type here is a changed key, not a
        # new host, and accepting it would let anyone who forces a different
        # host-key algorithm walk around the pin. no/off let changed keys
        # proceed; yes refuses; ask/bogus raise headless at the prompt.
        ("yes", False),
        ("ask", False),
        ("bogus", False),
        ("accept-new", False),
        ("no", True),
        ("off", True),
    ],
)
def test_strict_mode_pinned_host_offers_a_new_key_type(tmp_path, strict, recorded):
    import radssh.known_hosts as kh

    pinned = _write_kh(tmp_path / "known_hosts", [_ed25519_line("pin.test")])
    offered = paramiko.ECDSAKey.generate(curve=ec.SECP384R1())
    config = _sshconfig(pinned, str(tmp_path / "no_sys_file"), strict=strict)
    if recorded:
        kh.verify_transport_key(_fake_transport(offered), "pin.test", 22, config)
        assert len(Path(pinned).read_text().splitlines()) == 2  # new type appended
    else:
        with pytest.raises(kh.HostKeyError):
            kh.verify_transport_key(_fake_transport(offered), "pin.test", 22, config)
        assert len(Path(pinned).read_text().splitlines()) == 1  # pin untouched


@pytest.mark.parametrize("strict", STRICT_MODES)
def test_same_type_conflict_refused_under_every_mode(tmp_path, strict):
    # Deliberately stricter than OpenSSH, whose no/off let changed keys
    # proceed: a same-type line exists but does not match -> refused, and
    # the file is not rewritten under any mode.
    import radssh.known_hosts as kh

    recorded_key = paramiko.ECDSAKey.generate(curve=ec.SECP384R1())
    offered = paramiko.ECDSAKey.generate(curve=ec.SECP384R1())
    path = _write_kh(tmp_path / "known_hosts", [_line(recorded_key, "pin.test")])
    config = _sshconfig(path, str(tmp_path / "no_sys_file"), strict=strict)
    with pytest.raises(kh.HostKeyError):
        kh.verify_transport_key(_fake_transport(offered), "pin.test", 22, config)
    assert len(Path(path).read_text().splitlines()) == 1


@pytest.mark.parametrize("strict", STRICT_MODES)
def test_exact_match_accepted_under_every_mode(tmp_path, strict):
    import radssh.known_hosts as kh

    key = paramiko.ECDSAKey.generate(curve=ec.SECP384R1())
    path = _write_kh(tmp_path / "known_hosts", [_line(key, "pin.test")])
    config = _sshconfig(path, str(tmp_path / "no_sys_file"), strict=strict)
    kh.verify_transport_key(_fake_transport(key), "pin.test", 22, config)
    assert len(Path(path).read_text().splitlines()) == 1  # nothing added


def test_save_survives_a_pending_line_that_no_longer_parses(tmp_path, caplog, monkeypatch):
    # _save_locked re-parses this instance's own appended lines when an
    # external writer changed the file. from_line raises UnreadableKey on
    # a line it cannot parse; before, that escaped save() -> add() ->
    # verify_transport_key and took down the connection with an
    # unrelated-looking error. Same handling as load(): log the reason,
    # skip the index entry, still write the line.
    import logging as _logging

    key = paramiko.ECDSAKey.generate(curve=ec.SECP384R1())
    path = _write_kh(tmp_path / "known_hosts", [_line(key, "h1")])
    hosts = KnownHosts(path)
    # External writer touches the file between load and save, so the
    # add() below rebuilds from disk and re-parses its own pending line
    Path(path).write_text(Path(path).read_text() + "other ssh-ed25519 BBBB\n")

    real_from_line = HostKeyEntry.from_line

    def poison(cls, line, lineno=None, filename=None):
        if "h2" in str(line):
            raise UnreadableKey("Invalid known_hosts line", line, lineno)
        return real_from_line(line, lineno, filename)

    monkeypatch.setattr(HostKeyEntry, "from_line", classmethod(poison))
    with caplog.at_level(_logging.ERROR, logger="radssh.keys"):
        hosts.add("h2", paramiko.ECDSAKey.generate(curve=ec.SECP384R1()))  # must not raise

    written = Path(path).read_text()
    assert "h2" in written  # the pending line was still persisted
    assert any("during save" in record.getMessage() for record in caplog.records)


@pytest.mark.skipif(os.name != "posix", reason="POSIX file descriptors")
def test_save_does_not_empty_the_file_a_concurrent_reader_holds(tmp_path):
    # A reader in another process (a parallel ssh or ssh-keyscan) holds the
    # file open across our save: an in-place truncate-and-rewrite showed it
    # an empty or half-written known_hosts, and with
    # StrictHostKeyChecking=yes a truncated file makes legitimate hosts
    # look unknown. The reader must keep seeing the complete old file
    # until it reopens.
    path = tmp_path / "known_hosts"
    original = _ed25519_line() + "\n"
    path.write_text(original)
    reader = os.open(path, os.O_RDONLY)
    try:
        hosts = KnownHosts(str(path))
        hosts.add("other.test", paramiko.RSAKey.generate(2048))
        hosts.save()
        assert os.read(reader, 65536) == original.encode()
    finally:
        os.close(reader)
    # and no temp file from the save was left beside it
    assert [p.name for p in tmp_path.iterdir()] == ["known_hosts"]


# --- mutation-audit survivors: verify_transport_key -----------------------
# Each test below was written for mutants that survived the whole suite;
# the comment says which claim none of the 522 existing tests pinned.


def test_configured_known_hosts_files_are_the_ones_read(tmp_path, monkeypatch):
    # Both loads are claims: the configured paths must be the files read,
    # and omitted options fall back to OpenSSH's defaults - the survivors
    # that renamed a config key or a default path all land here
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    glob = tmp_path / "global_known_hosts"
    glob.write_text(_line(key, "g.example.org") + "\n")
    user = tmp_path / "known_hosts"
    user.write_text("")
    loaded: list[str] = []
    real_load = kh.load

    def spy(name: str):
        loaded.append(name)
        return real_load(name)

    monkeypatch.setattr(kh, "load", spy)
    # configured paths: the global file's entry is enough to verify
    kh.verify_transport_key(
        _fake_transport(key),
        "g.example.org",
        22,
        {
            "globalknownhostsfile": str(glob),
            "userknownhostsfile": str(user),
            "stricthostkeychecking": "yes",
            "checkhostip": "no",
        },
    )
    assert loaded == [str(glob), str(user)]
    # omitted paths: OpenSSH's defaults, in the order the code reads them
    loaded.clear()
    with pytest.raises(kh.HostKeyError):  # the probe host is in neither file
        kh.verify_transport_key(
            _fake_transport(key),
            "absent.example.org",
            22,
            {"stricthostkeychecking": "yes", "checkhostip": "no"},
        )
    assert loaded == ["/etc/ssh/ssh_known_hosts", "~/.ssh/known_hosts"]


def test_add_at_the_default_port_writes_host_and_address_on_one_line(tmp_path):
    # strict=no adds without prompting: host and address share one line at
    # port 22. The entry-format flips (==22 -> !=22, ==23), the dropped
    # join separator, the inverted decline check, and the mangled add_key
    # arguments all die on this exact-content assert. hashknownhosts is
    # deliberately absent so the default path runs too.
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    user = tmp_path / "known_hosts"
    user.write_text("")
    kh.verify_transport_key(
        _fake_transport(key),
        "new.example.org",
        22,
        {
            "userknownhostsfile": str(user),
            "stricthostkeychecking": "no",
            "checkhostip": "yes",
        },
    )
    assert user.read_text().splitlines() == [_line(key, "new.example.org,198.51.100.4")]


def test_a_comma_joined_entry_is_found_by_the_session_that_wrote_it(tmp_path):
    # CheckHostIP=yes records "host,address" on one line. add() indexed the
    # whole string as a single name, so the cached table load() hands back
    # until the file changes could not find either name: the next connect in
    # the same process prompted again (or refused under strict=yes) and
    # appended a duplicate line. Both names must resolve, and a second
    # verification must add nothing.
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    user = tmp_path / "known_hosts"
    user.write_text("")
    config = _sshconfig(str(user), str(tmp_path / "no_sys_file"), strict="no", checkhostip="yes")
    kh.verify_transport_key(_fake_transport(key), "new.example.org", 22, config)

    for name in ("new.example.org", "198.51.100.4"):
        entry = _first_key(name, user)
        assert entry is not None, name
        assert entry.key.get_base64() == key.get_base64()
    kh.verify_transport_key(_fake_transport(key), "new.example.org", 22, config)
    assert len(user.read_text().splitlines()) == 1


def test_an_omitted_checkhostip_never_adds_an_address_line(tmp_path):
    # default for checkhostip is no: one line, host only - and this is the
    # only test whose config omits the key, so a deleted default (a bare
    # get() that raises KeyError) cannot hide behind _sshconfig
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    user = tmp_path / "known_hosts"
    user.write_text("")
    kh.verify_transport_key(
        _fake_transport(key),
        "plain.example.org",
        22,
        {"userknownhostsfile": str(user), "stricthostkeychecking": "no"},
    )
    assert user.read_text().splitlines() == [_line(key, "plain.example.org")]


def test_hashknownhosts_records_host_and_address_separately(tmp_path):
    # hashknownhosts=yes adds each entry as its own hashed line: two lines,
    # both in OpenSSH's |1|salt|hmac format. Config-key renames and the
    # == "XXyesXX"/"YES" comparison flips fall back to one plain line.
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    user = tmp_path / "known_hosts"
    user.write_text("")
    kh.verify_transport_key(
        _fake_transport(key),
        "hashed.example.org",
        22,
        {
            "userknownhostsfile": str(user),
            "stricthostkeychecking": "no",
            "checkhostip": "yes",
            "hashknownhosts": "yes",
        },
    )
    lines = user.read_text().splitlines()
    assert len(lines) == 2
    assert all(line.startswith("|1|") for line in lines)
    # a hashed entry is only findable through the hashed scan: the session
    # that wrote it must be able to look it up again
    entry = _first_key("hashed.example.org", user)
    assert entry is not None and entry.key.get_base64() == key.get_base64()


def test_strict_missing_address_logs_the_ip_before_refusing(tmp_path, caplog):
    # The strict=yes refusal already had its exception asserted; the
    # warning that names the address pass did not - found = hostname
    # (and its or/and flips) and the logger name at this site survived
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    user = tmp_path / "known_hosts"
    user.write_text(_line(key, "h.test") + "\n")  # host pinned, address not
    config = _sshconfig(str(user), str(tmp_path / "no_sys_file"), strict="yes", checkhostip="yes")
    with pytest.raises(kh.HostKeyError, match="Missing known_hosts entry for IP: 198.51.100.4"):
        kh.verify_transport_key(_fake_transport(key), "h.test", 22, config)
    assert any(
        r.name == "radssh.keys"
        and "No host key found for IP 198.51.100.4 (h.test)" in r.getMessage()
        for r in caplog.records
    )
    # host direction of the same claim: the warning names the host, not
    # an IP context flipped in by `or True`
    caplog.clear()
    user.write_text("")  # drop the pin: now the host pass misses too
    with pytest.raises(kh.HostKeyError, match="Missing known_hosts entry for: h.test"):
        kh.verify_transport_key(_fake_transport(key), "h.test", 22, config)
    assert any(
        r.name == "radssh.keys"
        and "No host key found for h.test and StrictHostKeyChecking=yes" in r.getMessage()
        for r in caplog.records
    )


def test_accept_new_refuses_a_changed_key_type_on_a_pinned_host(tmp_path, caplog):
    # accept-new must not accept a changed key for a pinned host, and the
    # refusal says what was pinned and what was offered. The contiguous
    # match pins the message's shape (a context flipped into the host
    # direction breaks it) and the log record's logger name.
    import radssh.known_hosts as kh

    pinned = paramiko.ECDSAKey.generate()
    offered = paramiko.RSAKey.generate(2048)
    user = tmp_path / "known_hosts"
    user.write_text(_line(pinned, "h.test") + "\n")
    config = _sshconfig(str(user), str(tmp_path / "no_sys_file"), strict="accept-new")
    with pytest.raises(
        kh.HostKeyError,
        match=r"Host h\.test is pinned to a ecdsa-sha2-nistp256 key, but the server offered",
    ):
        kh.verify_transport_key(_fake_transport(offered), "h.test", 22, config)
    assert any(
        r.name == "radssh.keys" and "is pinned to a" in r.getMessage() for r in caplog.records
    )


def test_a_revocation_below_a_different_key_type_line_still_refuses(tmp_path, caplog):
    # Pass 1 must scan every line: a plain entry of another type above the
    # @revoked line cannot end the loop (continue -> break survived), or
    # the revocation is never seen and strict=yes reports a missing entry
    # instead of the refusal
    import radssh.known_hosts as kh

    offered = paramiko.RSAKey.generate(2048)
    other = paramiko.ECDSAKey.generate()
    user = tmp_path / "known_hosts"
    user.write_text(
        _line(other, "h.test")
        + "\n"
        + f"@revoked h.test {offered.get_name()} {offered.get_base64()}\n"
    )
    config = _sshconfig(str(user), str(tmp_path / "no_sys_file"), strict="yes")
    with pytest.raises(kh.HostKeyError, match="marked @revoked"):
        kh.verify_transport_key(_fake_transport(offered), "h.test", 22, config)
    assert any(r.name == "radssh.keys" and "@revoked" in r.getMessage() for r in caplog.records)


def test_a_key_conflict_on_the_address_pass_names_the_address(tmp_path, caplog):
    # The conflict message carries (IP ...) context only from the address
    # pass: None in place of the context, the and-False flip, and the
    # logger name at this site all survived without a contiguous match
    import radssh.known_hosts as kh

    offered = paramiko.RSAKey.generate(2048)
    wrong = paramiko.RSAKey.generate(2048)
    user = tmp_path / "known_hosts"
    user.write_text(_line(offered, "h.test") + "\n" + _line(wrong, "198.51.100.4") + "\n")
    config = _sshconfig(str(user), str(tmp_path / "no_sys_file"), strict="yes", checkhostip="yes")
    with pytest.raises(
        kh.HostKeyError,
        match=r"Host h\.test \(IP 198\.51\.100\.4\) failed SSH key validation",
    ):
        kh.verify_transport_key(_fake_transport(offered), "h.test", 22, config)
    assert any(
        r.name == "radssh.keys" and "conflicting entry" in r.getMessage() for r in caplog.records
    )


def test_a_nonstandard_port_is_looked_up_in_bracket_notation(tmp_path):
    # Lookup half of the port claim: [host]:2222 entries match only when
    # the port rides along - matching_keys defaults to port 22, so a
    # dropped port argument misses every bracketed line. One file at a
    # time: with entries in both, the intact lookup of the other file
    # rescues the mutant.
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    bracketed = _line(key, "[web.example.org]:2222") + "\n"
    config = _sshconfig(str(tmp_path / "no_user_file"), str(tmp_path / "no_sys_file"), strict="yes")
    glob = tmp_path / "global_known_hosts"
    glob.write_text(bracketed)
    kh.verify_transport_key(
        _fake_transport(key), "web.example.org", 2222, {**config, "globalknownhostsfile": str(glob)}
    )
    user = tmp_path / "known_hosts"
    user.write_text(bracketed)
    kh.verify_transport_key(
        _fake_transport(key), "web.example.org", 2222, {**config, "userknownhostsfile": str(user)}
    )


def test_add_at_a_nonstandard_port_writes_bracketed_entries(tmp_path):
    # Write half of the port claim: at port 2222 both the host and the
    # address lines carry [name]:2222 - the two bracketed appends mutated
    # to None and joined into a TypeError, which no port-22 test reaches
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    user = tmp_path / "known_hosts"
    user.write_text("")
    kh.verify_transport_key(
        _fake_transport(key),
        "new.example.org",
        2222,
        {
            "userknownhostsfile": str(user),
            "stricthostkeychecking": "no",
            "checkhostip": "yes",
        },
    )
    assert user.read_text().splitlines() == [
        _line(key, "[new.example.org]:2222,[198.51.100.4]:2222")
    ]


def test_cert_authority_refusal_is_logged_on_the_keys_logger(tmp_path, caplog):
    # The @cert-authority refusal must land on the radssh.keys logger with
    # its reason - the exception was pinned, the .error() call's message
    # and logger name were not (None, getLogger(None), XX/UPPERCASE names)
    import radssh.known_hosts as kh

    offered = paramiko.RSAKey.generate(2048)
    user = tmp_path / "known_hosts"
    user.write_text(f"@cert-authority h.test {offered.get_name()} {offered.get_base64()}\n")
    config = _sshconfig(str(user), str(tmp_path / "no_sys_file"), strict="yes")
    with pytest.raises(kh.HostKeyError):
        kh.verify_transport_key(_fake_transport(offered), "h.test", 22, config)
    assert any(
        r.name == "radssh.keys" and "@cert-authority validation is unsupported" in r.getMessage()
        for r in caplog.records
    )


def test_declining_the_add_prompt_aborts_naming_the_entries(tmp_path, monkeypatch):
    # Answering no at the add prompt aborts with the exact entries it
    # refused, in both add modes: anchored from the start (the XX-wrapped
    # message survives a search) and naming both entries (the XX,XX join
    # only bites when two are joined)
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    monkeypatch.setattr(
        kh.KnownHosts, "conditional_add", lambda self, hostname, key, hash_hostname=False: False
    )
    user = tmp_path / "known_hosts"
    user.write_text("")
    config = _sshconfig(str(user), str(tmp_path / "no_sys_file"), strict="ask", checkhostip="yes")
    with pytest.raises(
        kh.HostKeyError,
        match=r"^Declined host key for new\.example\.org,198\.51\.100\.4 - aborting connection",
    ):
        kh.verify_transport_key(_fake_transport(key), "new.example.org", 22, config)
    user.write_text("")
    config = _sshconfig(
        str(user),
        str(tmp_path / "no_sys_file"),
        strict="ask",
        checkhostip="yes",
        hashknownhosts="yes",
    )
    with pytest.raises(
        kh.HostKeyError,
        match=r"^Declined host key for new\.example\.org - aborting connection",
    ):
        kh.verify_transport_key(_fake_transport(key), "new.example.org", 22, config)


def test_omitted_ssh_options_behave_like_openssh_defaults(tmp_path):
    # Only userknownhostsfile is configured: strict defaults to ask (the
    # headless conditional refusal here), checkhostip to no, hashknownhosts
    # to no. Each default deleted from its get() raises KeyError instead,
    # and this is the only test that reaches those lines with the key
    # absent - _sshconfig always sets them.
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    user = tmp_path / "known_hosts"
    user.write_text("")
    with pytest.raises(kh.HostKeyError, match="new.example.org"):
        kh.verify_transport_key(
            _fake_transport(key), "new.example.org", 22, {"userknownhostsfile": str(user)}
        )


# --- mutation-audit survivors: HostKeyEntry.from_line ---------------------
# 89 survivors triaged to 75 killable and 14 equivalents; each test names
# the mutants' claim. Equivalents nobody should re-chase: encode("ASCII")
# (codec lookup is case-insensitive), the hasattr name flips that still
# yield False on a Paramiko without DSSKey, the unreachable DSS parse arm,
# and validate_point truthy-flips that parse valid keys identically.


def test_from_line_returns_none_for_absent_blank_and_comment_lines():
    # None must reach the return without being stripped - the or
    # short-circuit is the guard - and a comment line is content: losing
    # the startswith check raised on a one-field line instead of None
    assert HostKeyEntry.from_line(None) is None
    assert HostKeyEntry.from_line("") is None
    assert HostKeyEntry.from_line("   ") is None
    assert HostKeyEntry.from_line("# trailing comment only") is None
    assert HostKeyEntry.from_line("#") is None


def test_from_line_pins_every_field_of_a_parsed_line():
    # The parser's whole output contract: comma names split, key loaded,
    # marker None (not ""), and lineno/filename carried through - operator
    # messages print them as "[{filename}:{lineno + 1}]" (1-based; lineno
    # itself stays the 0-based index used for _lines lookups)
    rsa = paramiko.RSAKey.generate(2048)
    line = f"a.example.org,b.example.org ssh-rsa {rsa.get_base64()}"
    entry = HostKeyEntry.from_line(line, 42, "kh-file")
    assert entry is not None
    assert entry.hostnames == ["a.example.org", "b.example.org"]
    assert entry.key.get_fingerprint() == rsa.get_fingerprint()
    assert entry.marker is None
    assert entry.lineno == 42
    assert entry.filename == "kh-file"


@pytest.mark.parametrize(
    "bad_line, lineno, expected_args",
    [
        # fewer than three fields: this site raises with three arguments
        ("onlyhost ssh-rsa", 7, ("Invalid known_hosts line", "onlyhost ssh-rsa", 7)),
        # unknown key type and unknown cert base type carry the filename too
        (
            "h.example.org ssh-unsupported-key AAAAB3NzaC1kc2M=",
            3,
            (
                "Unsupported key type",
                "h.example.org ssh-unsupported-key AAAAB3NzaC1kc2M=",
                3,
                "kh-file",
            ),
        ),
        (
            "h.example.org ssh-foo-cert-v01@openssh.com AAAAbm90YQ==",
            9,
            (
                "Unknown certificate type",
                "h.example.org ssh-foo-cert-v01@openssh.com AAAAbm90YQ==",
                9,
                "kh-file",
            ),
        ),
    ],
)
def test_from_line_rejections_carry_message_line_lineno_and_filename(
    bad_line, lineno, expected_args
):
    # Every rejection site hands UnreadableKey the same context: the
    # reason first, then the line, its number, and the file - a dropped,
    # shifted, or rewritten argument breaks the tuple
    with pytest.raises(UnreadableKey) as excinfo:
        HostKeyEntry.from_line(bad_line, lineno, "kh-file")
    assert excinfo.value.args == expected_args


def test_from_line_reads_past_the_key_when_a_line_carries_extra_fields():
    # Paramiko parity, the class docstring's claim: only the first three
    # fields are the entry - paramiko's own from_line slices fields[:3] -
    # so trailing text after the key must not turn a parseable line into
    # a rejection (fields[:4] unpacks wrong and wraps the error)
    rsa = paramiko.RSAKey.generate(2048)
    line = f"h.example.org ssh-rsa {rsa.get_base64()} trailing-text"
    entry = HostKeyEntry.from_line(line, 4, "kh-file")
    assert entry.hostnames == ["h.example.org"]
    assert entry.key.get_fingerprint() == rsa.get_fingerprint()


def test_from_line_names_the_missing_dss_support_with_full_context():
    # ssh-dss is refused before any decode on a Paramiko without DSSKey
    # (the matrix is paramiko>=4: DSSKey is gone), and the refusal keeps
    # its whole context - branch condition, reason text, and arguments
    line = "h.example.org ssh-dss AAAAB3NzaC1kc2M="
    with pytest.raises(UnreadableKey) as excinfo:
        HostKeyEntry.from_line(line, 6, "kh-file")
    assert excinfo.value.args == (
        "ssh-dss host keys require Paramiko with DSSKey support",
        line,
        6,
        "kh-file",
    )


def test_from_line_cert_suffixed_types_dispatch_on_their_base_type():
    # A *-cert-v01@openssh.com rsa line loads through its base type: each
    # tuple member is pinned by parsing a line that needs exactly it (the
    # blob is the embedded key paramiko loads). The ecdsa case parses too,
    # but through the plain nistp prefix branch - keytype.startswith(
    # "ecdsa-sha2-nistp") shadows the cert arm for every ecdsa cert line,
    # which is why the cert arm's ecdsa mutants are unreachable equivalents.
    rsa = paramiko.RSAKey.generate(2048)
    ecdsa = paramiko.ECDSAKey.generate()
    for base in ("ssh-rsa", "rsa-sha2-256", "rsa-sha2-512"):
        entry = HostKeyEntry.from_line(
            f"h.example.org {base}-cert-v01@openssh.com {rsa.get_base64()}", 8, "kh-file"
        )
        assert entry.key.get_fingerprint() == rsa.get_fingerprint()
    entry = HostKeyEntry.from_line(
        f"h.example.org ecdsa-sha2-nistp256-cert-v01@openssh.com {ecdsa.get_base64()}",
        8,
        "kh-file",
    )
    assert entry.key.get_fingerprint() == ecdsa.get_fingerprint()


def test_from_line_wraps_a_malformed_key_keeping_the_context():
    # The generic handler wraps only what it has not already reasoned
    # about - with the underlying reason appended, and line, lineno, and
    # filename intact beside it
    line = "h.example.org ssh-rsa !!!not-base64!!!"
    with pytest.raises(UnreadableKey) as excinfo:
        HostKeyEntry.from_line(line, 11, "kh-file")
    reason, got_line, got_lineno, got_file = excinfo.value.args
    assert reason.startswith("Invalid known_hosts line (")
    assert (got_line, got_lineno, got_file) == (line, 11, "kh-file")


def test_load_survives_a_non_utf8_known_hosts(tmp_path):
    # Pre-fix: a Latin-1 byte raised UnicodeDecodeError mid-iteration and
    # failed the connect with a traceback unrelated to the host key. OpenSSH
    # reads known_hosts byte-oriented: a garbage comment must not poison it
    import radssh.known_hosts as kh

    path = tmp_path / "known_hosts"
    path.write_bytes(b"# caf\xe9 comment\n")
    store = kh.load(str(path))
    assert list(store.matching_keys("h.test", 22)) == []


def test_load_missing_known_hosts_stays_quiet(tmp_path, caplog):
    # A missing trust store is routine (fresh accounts; /etc/ssh/ssh_known_hosts
    # is optional): it must not shout ERROR at first contact, while still
    # yielding a usable empty store
    import radssh.known_hosts as kh

    with caplog.at_level(logging.DEBUG, logger="radssh.keys"):
        store = kh.load(str(tmp_path / "absent"))
    assert list(store.matching_keys("h.test", 22)) == []
    keys_records = [r for r in caplog.records if r.name == "radssh.keys"]
    assert not any(r.levelno >= logging.ERROR for r in keys_records)


def test_load_unreadable_known_hosts_logs_error(tmp_path, caplog):
    # Pre-fix: a known_hosts that EXISTS but cannot load degraded to an
    # empty trust store with one info line - accept-new then TOFU'd the
    # fleet on a permission-broken file. Must log at error (log-only fix)
    import radssh.known_hosts as kh

    with caplog.at_level(logging.DEBUG, logger="radssh.keys"):
        # a directory: stat succeeds, reading it as a file cannot
        store = kh.load(str(tmp_path))
    assert list(store.matching_keys("h.test", 22)) == []
    assert any(
        r.levelno == logging.ERROR and "Unable to load" in r.getMessage()
        for r in caplog.records
        if r.name == "radssh.keys"
    )


def test_printable_fingerprint_shows_sha256_and_legacy_md5():
    # The TOFU prompt must offer a fingerprint comparable out-of-band
    # (Claims oracle: OpenSSH SHA256 = unpadded base64 of the SHA-256 of the
    # key blob; legacy colon MD5 stays for old docs)
    import hashlib

    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    blob = base64.b64decode(key.get_base64())
    expected_sha = base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    expected_md5 = ":".join(f"{x:02x}" for x in key.get_fingerprint())
    assert kh.printable_fingerprint(key) == f"SHA256:{expected_sha} {expected_md5}"


def test_save_to_another_file_does_not_poison_the_load_cache(tmp_path):
    # Pre-fix: saving to another name recorded its signature while the cache
    # kept the stale object - load(other) returned it, missing the keys just
    # written.
    import radssh.known_hosts as kh

    src = _write_kh(tmp_path / "known_hosts", [])
    other = str(tmp_path / "other")
    stale = kh.load(other)  # prime the cache with an empty object for the name
    hosts = kh.load(src)
    hosts.add("h.test", paramiko.RSAKey.generate(2048))
    hosts.save(other)
    reloaded = kh.load(other)
    assert reloaded is not stale
    assert [e.key.get_name() for e in reloaded.matching_keys("h.test", 22)] == ["ssh-rsa"]


# --- conditional_add: what reaches the table, hashed or plain --------------
# The TOFU path (verify_transport_key's ask-mode add) calls conditional_add
# with the default hash_hostname. No test observed that default, so a write
# that silently hashed — or silently stopped hashing — passed the suite.


def _plain_line(key, host="h.test"):
    return f"{host} {key.get_name()} {key.get_base64()}"


def test_conditional_add_default_writes_a_plain_entry(monkeypatch):
    import radssh.known_hosts as kh

    monkeypatch.setattr(kh, "unconditional_add", True)
    hosts = KnownHosts()
    key = paramiko.RSAKey.generate(2048)
    assert hosts.conditional_add("h.test", key) is True
    assert hosts._lines == [_plain_line(key)], "the default must write an unhashed line"


def test_conditional_add_hash_hostname_writes_a_hashed_entry(monkeypatch):
    import radssh.known_hosts as kh

    monkeypatch.setattr(kh, "unconditional_add", True)
    hosts = KnownHosts()
    key = paramiko.RSAKey.generate(2048)
    assert hosts.conditional_add("h.test", key, True) is True
    (line,) = hosts._lines
    assert line.startswith("|1|"), "hash_hostname=True must hash the written name"
    # ...and the hashed line must still answer a lookup for the plain host
    assert [e.key.get_base64() for e in hosts.matching_keys("h.test", 22)] == [key.get_base64()]


def test_conditional_add_accepted_prompt_stores_a_plain_entry(monkeypatch):
    # The y-path (verify_transport_key's ask mode) also carries the default:
    # accepting at the prompt must store the line exactly as offered
    import radssh.known_hosts as kh

    monkeypatch.setattr(kh, "unconditional_add", False)
    prompts = []
    monkeypatch.setattr(kh, "user_input", lambda prompt: prompts.append(prompt) or "Y")
    monkeypatch.setattr("sys.stdin", _TtyStub())
    hosts = KnownHosts()
    key = paramiko.RSAKey.generate(2048)
    assert hosts.conditional_add("h.test", key) is True
    assert hosts._lines == [_plain_line(key)]
    # "y" accepts once; only "a" arms the unconditional flag
    assert kh.unconditional_add is False
    # the operator is asked, with the answer keys spelled out
    assert prompts and "(y/n/a)" in prompts[0]


def test_verify_transport_key_ask_mode_hashes_the_accepted_key(tmp_path, monkeypatch):
    # ask + hashknownhosts=yes is the TOFU call that carries
    # hash_hostname=True into conditional_add's prompt path: the accepted
    # key must land as a hashed line, not the plain default
    import radssh.known_hosts as kh

    key = paramiko.RSAKey.generate(2048)
    monkeypatch.setattr(kh, "user_input", lambda prompt: "Y")
    monkeypatch.setattr("sys.stdin", _TtyStub())
    user_kh = tmp_path / "known_hosts"
    config = _sshconfig(
        str(user_kh), str(tmp_path / "no_sys_file"), strict="ask", hashknownhosts="yes"
    )
    kh.verify_transport_key(_fake_transport(key), "h.test", 22, config)
    (line,) = user_kh.read_text().splitlines()
    assert line.startswith("|1|"), "hashknownhosts must survive the accept prompt"


def test_conditional_add_accept_all_arms_the_unconditional_flag(monkeypatch):
    import radssh.known_hosts as kh

    monkeypatch.setattr(kh, "unconditional_add", False)
    monkeypatch.setattr(kh, "user_input", lambda prompt: "A")
    monkeypatch.setattr("sys.stdin", _TtyStub())
    hosts = KnownHosts()
    key = paramiko.RSAKey.generate(2048)
    assert hosts.conditional_add("h.test", key) is True
    assert kh.unconditional_add is True
    assert hosts._lines == [_plain_line(key)]


def test_add_returns_an_entry_holding_what_it_added():
    # Purpose oracle: add() hands the new entry back for callers to compare
    # or store; a return that drops the key would poison later host-key checks.
    key = paramiko.RSAKey.generate(2048)
    entry = KnownHosts().add("added.test", key)
    assert entry.hostnames == ["added.test"]
    assert entry.key.get_base64() == key.get_base64()


def test_wildcard_match_treats_brackets_as_literal_characters():
    # Claims oracle: the docstring promises '*' and '?' patterns, so brackets
    # in a pattern are literal name characters, not a character class.
    assert HostKeyEntry.wildcard_match("db[1].example.org", "db[1].example.org")
    assert not HostKeyEntry.wildcard_match("db1.example.org", "db[1].example.org")
    assert HostKeyEntry.wildcard_match("x]y.example.org", "x]y.example.org")


def test_wildcard_match_star_and_question_are_wildcards():
    # Claims oracle: the docstring names '*' and '?' as the wildcards.
    assert HostKeyEntry.wildcard_match("web1.example.org", "*.example.org")
    assert HostKeyEntry.wildcard_match("web1.example.org", "web?.example.org")
    assert not HostKeyEntry.wildcard_match("web10.example.org", "web?.example.org")
