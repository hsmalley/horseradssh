"""
Regression tests for Phase 0 (docs/planning/01-modernization.md).

One test per Phase 0 fix. These are the defects the third-pass audit found
because nothing else in the repository exercised the code; the repro commands
in docs/audit.md ("Verified evidence") are the historical basis for them.

Run: python -m pytest tests/test_phase0.py
"""

import os
import subprocess  # nosec B404
import sys
from pathlib import Path

import paramiko
import pytest

from radssh.__main__ import _paramiko_release
from radssh.authmgr import AuthManager, RSAES_OAEP_Text, _dsa_key
from radssh.config import load_default_settings
from radssh.core_plugins import StarCommand, alias, discover_plugin, load_plugin
from radssh.dispatcher import Dispatcher
from radssh.known_hosts import HostKeyEntry, UnreadableKey
from radssh.pkcs import PKCS_OAEP, PKCSError

REPO_ROOT = Path(__file__).resolve().parent.parent

OPENSSH_KEY_HEADER = (
    "-----BEGIN OPENSSH PRIVATE KEY-----\nbogus\n-----END OPENSSH PRIVATE KEY-----\n"
)


# --- 0.1: imp removed in Python 3.12 -----------------------------------------


def test_load_plugin_imports_module_with_star_commands(tmp_path):
    plugin = tmp_path / "phase0_probe.py"
    plugin.write_text(
        "def lookup():\n"
        "    return None\n"
        "\n"
        "def _plain_command(*args):\n"
        "    return None\n"
        "\n"
        "star_commands = {'*hello': _plain_command}\n"
    )
    module = load_plugin(str(plugin))
    assert callable(module.lookup)
    # plain *command callables are patched into StarCommand wrappers
    assert isinstance(module.star_commands["*hello"], StarCommand)


def test_load_plugin_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_plugin(str(tmp_path / "no_such_plugin.py"))


def test_load_plugin_rejects_non_python_file(tmp_path):
    not_python = tmp_path / "plugin.txt"
    not_python.write_text("not python")
    with pytest.raises(RuntimeError):
        load_plugin(str(not_python))


def test_discover_plugin_translates_failure_to_empty_triple(tmp_path):
    assert discover_plugin(str(tmp_path / "no_such_plugin.py")) == (None, None, {})


# --- 0.2: paramiko.__version_info__ removed in Paramiko 4 --------------------


def test_main_module_reads_paramiko_release_tolerantly():
    # pre-fix: importing radssh.__main__ raised AttributeError on Paramiko 4/5
    assert _paramiko_release >= (2, 0)
    assert _paramiko_release == tuple(int(part) for part in paramiko.__version__.split(".")[:2])


# --- 0.3: DSSKey removed in Paramiko 4 ---------------------------------------


def test_dsa_shim_raises_native_failure_when_paramiko_has_no_dsskey():
    if hasattr(paramiko, "DSSKey"):
        pytest.skip("this Paramiko still ships DSSKey")
    with pytest.raises(paramiko.SSHException):
        _dsa_key(filename="unused")


def test_known_hosts_dss_line_degrades_to_unreadable_key():
    if hasattr(paramiko, "DSSKey"):
        pytest.skip("this Paramiko still ships DSSKey")
    with pytest.raises(UnreadableKey) as excinfo:
        HostKeyEntry.from_line("h.example ssh-dss AAAAB3NzaC1kc3M= cmt", 1, "kh")
    assert "ssh-dss" in str(excinfo.value)


def test_default_host_key_preferences_dropped_ssh_dss():
    # source-level check: the HostKeyAlgorithms fallback no longer offers ssh-dss
    source = (REPO_ROOT / "radssh" / "ssh.py").read_text()
    assert '"ecdsa-sha2-nistp256,ssh-rsa,ssh-dss"' not in source


# --- 0.4: StarCommand help attribute typo ------------------------------------


def test_starcommand_help_text_fallback_without_docstring():
    def undocumented(cluster, logdir, cmd, *args):
        pass

    command = StarCommand(undocumented)
    assert command.synopsis == "Synopsis not provided and no docstring available"
    assert command.help_text == "Help not provided and no docstring available"


# --- 0.5: auto_tty missing from embedded defaults ----------------------------


def test_auto_tty_present_in_embedded_defaults():
    settings = load_default_settings()
    # defined, and the feature starts disabled (documented behavior)
    assert settings.get("auto_tty") == "off"


# --- 0.6: PKCS_OAEP at class body; OPENSSH key format not recognized ---------


def test_decoder_ring_is_not_built_at_import_time():
    # no test in this module decrypts, so the ring must still be unbuilt here
    assert RSAES_OAEP_Text._decoder_ring is None


def test_import_authmgr_survives_stock_modern_key(tmp_path):
    # audit evidence 7: a stock OpenSSH-format ~/.ssh/id_rsa aborted the import
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_rsa").write_text(OPENSSH_KEY_HEADER)
    env = dict(os.environ, HOME=str(home))
    proc = subprocess.run(  # nosec B603
        [sys.executable, "-c", "import radssh.authmgr, radssh.pkcs; print('OK')"],
        capture_output=True,
        text=True,
        env=env,
        cwd=REPO_ROOT,
    )
    assert proc.returncode == 0, proc.stderr
    assert "OK" in proc.stdout


def test_pkcs_recognizes_and_defers_openssh_format(tmp_path):
    keyfile = tmp_path / "id_rsa"
    keyfile.write_text(OPENSSH_KEY_HEADER)
    ring = PKCS_OAEP(str(keyfile))
    assert ring.keydata is not None
    assert ring.cipher_object is None  # deferred to first use, not rejected


def test_pkcs_still_rejects_unrecognized_format(tmp_path):
    keyfile = tmp_path / "id_rsa"
    keyfile.write_text("this is not a key\n")
    with pytest.raises(PKCSError):
        PKCS_OAEP(str(keyfile))


def test_pkcs_tolerates_missing_keyfile(tmp_path):
    ring = PKCS_OAEP(str(tmp_path / "no_such_key"))
    assert ring.keydata is None
    assert ring.cipher_object is None


# --- 0.7: history expansion crashes ------------------------------------------


def test_history_expansion_guards():
    # audit evidence 8: !$ with empty history, !nnn past the end of history
    alias.last_command = ""
    assert alias.command_listener("echo !$") is None
    alias.last_command = ""
    assert alias.command_listener("!999") is None
    alias.last_command = ""


# --- 0.8: AuthManager default_user; StopIteration in a generator -------------


def test_authmanager_constructs_with_no_arguments(monkeypatch, tmp_path):
    # audit evidence 9: TypeError - missing 1 required positional argument
    monkeypatch.chdir(tmp_path)  # default auth_file path is relative to cwd
    monkeypatch.setenv("USER", "phase0-test")
    auth = AuthManager()
    assert auth.default_user


def test_dispatcher_iterator_ends_without_pep479_runtime_error():
    # audit evidence 9: RuntimeError - generator raised StopIteration
    dispatcher = Dispatcher(outQ=None, threadpool_size=1)
    try:
        assert list(dispatcher.async_results(0.1)) == []
    finally:
        dispatcher.terminate()
