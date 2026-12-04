"""Settings loading (radssh.config): the four-source precedence chain,
the keyword=value file format, and the guards around obsolete and
invalid input.

The contract lives in docs/reference/config-settings.md and
docs/explanation/configuration-precedence.md; these tests pin it so a
change to the merge order or a guard breaks the suite instead of a
running shell. The documented-keys test also guards the pre-fork defect: a
key the shell reads that the embedded defaults never provide raised a
startup KeyError.

Tests that call load_settings() isolate HOME and the system settings
path first, so a developer's own config files never leak into a run.
"""

from pathlib import Path

import pytest

from radssh import config

DOC = Path(__file__).resolve().parents[1] / "docs" / "reference" / "config-settings.md"

# Tables whose first column is a real setting key. The plugin-specific
# table is excluded: those keys are optional pass-throughs, absent by
# default by design. The obsolete table is excluded because absence is
# the point of it.
SETTING_SECTIONS = {
    "General",
    "Session logging",
    "Command safety",
    "Host key / SSH config",
    "Quotas",
    "Plugins and auth",
}


@pytest.fixture
def isolated_home(monkeypatch, tmp_path):
    """Point HOME and the system settings file at an empty temp dir, so
    load_settings() only ever sees files the test creates."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(config, "system_settings_file", str(tmp_path / "radssh_config"))
    return tmp_path


def documented_setting_keys() -> set[str]:
    keys: set[str] = set()
    section = ""
    for line in DOC.read_text().splitlines():
        if line.startswith("## "):
            section = line[3:]
        elif line.startswith("### "):
            # Subsections are deep dives (the ssh_config keyword table),
            # not RadSSH settings tables
            section = ""
        elif line.startswith("| `") and section in SETTING_SECTIONS:
            keys.add(line.split("`")[1])
    return keys


def test_every_documented_setting_has_a_default():
    # Doc/code drift in either direction is a bug: a documented setting
    # no layer provides reads back as None (or raises) at runtime.
    settings = config.load_default_settings()
    missing = documented_setting_keys() - settings.keys()
    assert not missing, f"documented settings absent from defaults: {sorted(missing)}"


def test_auto_tty_present_in_embedded_defaults():
    # Pre-fix: the key was missing from the blob entirely, and the
    # shell raised KeyError at startup for a documented setting. The value
    # is pinned too — "on" would change startup behavior for everyone.
    settings = config.load_default_settings()
    assert settings.get("auto_tty") == "off"


def test_quota_bytes_default_is_four_mib():
    # 4 MiB per host (2026-12-04): N times the cap is the session's memory
    # worst case — 4 GiB at the assumed 1,000 hosts. Pinned because "0"
    # would silently restore unbounded in-memory retention per host.
    settings = config.load_default_settings()
    assert settings.get("quota.bytes") == "4194304"


def test_load_settings_with_no_files_returns_defaults(isolated_home):
    # The common path: no system file, no user file. Missing files must
    # fall through to the embedded defaults, not raise.
    settings = config.load_settings()
    assert settings["max_threads"] == "120"
    assert settings["user.settings"] == "~/.radssh_config"


def test_load_settings_merges_layers_in_documented_order(isolated_home):
    # default < system < user < command line. Each layer only adds or
    # overrides: one distinct key per layer proves no layer was skipped,
    # and the shared key proves the override order.
    (isolated_home / "radssh_config").write_text("shared=from_system\nsystem_only=yes\n")
    (isolated_home / ".radssh_config").write_text("shared=from_user\nuser_only=yes\n")
    settings = config.load_settings(["host1", "--shared=from_cli"])
    assert settings["shared"] == "from_cli"
    assert settings["system_only"] == "yes"
    assert settings["user_only"] == "yes"
    assert settings["max_threads"] == "120"


def test_blank_user_settings_disables_user_and_command_line(isolated_home):
    # Documented admin control: one blank assignment in the system file
    # turns off both the user file and --keyword=value options.
    (isolated_home / "radssh_config").write_text("user.settings=\n")
    (isolated_home / ".radssh_config").write_text("shared=from_user\n")
    settings = config.load_settings(["--shared=from_cli"])
    assert settings["user.settings"] == ""
    assert "shared" not in settings


def test_command_line_options_are_applied_and_stripped_from_positionals():
    # Mirrors radssh_shell_main: --keyword=value options are pulled out of
    # argv; whatever remains is positional (the host list).
    args = ["host1", "--auto_tty=on", "--loglevel=DEBUG", "host2"]
    options = config.command_line_settings(args, permitted=True)
    assert options == {"auto_tty": "on", "loglevel": "DEBUG"}
    assert args == ["host1", "host2"]


def test_command_line_options_ignored_when_user_settings_disabled():
    # Same guard as the blank user.settings case, exercised through the
    # shell's direct call: warn, return nothing, still strip the option.
    args = ["host1", "--auto_tty=on"]
    with pytest.warns(RuntimeWarning, match="ignored"):
        options = config.command_line_settings(args, permitted=False)
    assert options == {}
    assert args == ["host1"]


def test_command_line_option_without_equals_warns_and_is_dropped():
    args = ["host1", "--no_equals_sign"]
    with pytest.warns(RuntimeWarning, match="Invalid command line option"):
        options = config.command_line_settings(args)
    assert options == {}
    assert args == ["host1"]


def test_obsolete_setting_warns_and_never_lands(isolated_home):
    # obsoleted_check warns with the default category (UserWarning); the
    # invalid-input paths pass RuntimeWarning explicitly. The docs promise
    # only "a warning is printed", so the test pins what is emitted.
    (isolated_home / ".radssh_config").write_text("verbose=on\nloglevel=INFO\n")
    with pytest.warns(UserWarning, match="OBSOLETE"):
        settings = config.load_settings()
    assert "verbose" not in settings
    assert settings["loglevel"] == "INFO"


def test_invalid_line_in_settings_file_warns_and_is_skipped(isolated_home):
    path = isolated_home / ".radssh_config"
    path.write_text("good=1\nnot a setting\ntwo=2\n")
    with pytest.warns(RuntimeWarning, match="Invalid line in settings file"):
        settings = config.load_settings()
    assert settings["good"] == "1"
    assert settings["two"] == "2"


def test_username_default_follows_env_precedence(monkeypatch):
    # Documented default: $SSH_USER, then $USER, then $USERNAME.
    monkeypatch.delenv("SSH_USER", raising=False)
    monkeypatch.setenv("USER", "from_user")
    monkeypatch.setenv("USERNAME", "from_username")
    assert config.load_default_settings()["username"] == "from_user"
    monkeypatch.setenv("SSH_USER", "from_ssh_user")
    assert config.load_default_settings()["username"] == "from_ssh_user"


def test_space_separated_option_for_known_setting_is_accepted():
    # OpenSSH-style spacing ("--loglevel DEBUG") applies the setting with
    # a hint toward the = form, and does not leave "DEBUG" in the connect
    # list for the shell to dial as a host.
    args = ["host1", "--loglevel", "DEBUG"]
    with pytest.warns(RuntimeWarning, match="space-separated"):
        options = config.command_line_settings(args, known={"loglevel"})
    assert options == {"loglevel": "DEBUG"}
    assert args == ["host1"]


def test_space_separated_form_never_eats_a_host_under_unknown_keyword():
    # The inverse guard: only a KNOWN keyword consumes its neighbor, so a
    # mistyped bare flag can never swallow a hostname into the settings dict
    args = ["host1", "--logglevel", "DEBUG"]
    with pytest.warns(RuntimeWarning, match="Invalid command line option"):
        options = config.command_line_settings(args, known={"loglevel"})
    assert options == {}
    assert args == ["host1", "DEBUG"]


def test_numeric_settings_parse_strings_and_api_numbers():
    # Config files hold strings; API callers pass real numbers - both must
    # work, and a fractional string must not be rejected where truncation
    # is enough (quota.bytes=10.9 -> 10)
    assert config.parse_int("120", "max_threads") == 120
    assert config.parse_int(120, "max_threads") == 120
    assert config.parse_int("10.9", "quota.bytes") == 10
    assert config.parse_float("0.5", "quota.time") == 0.5
    assert config.parse_float(2, "connect.retry_delay") == 2.0


def test_bad_numeric_settings_warn_and_fall_back():
    # int("soon") / int("0.9") raised inside Cluster construction: one bad
    # line in a config file must not end the session before the first
    # connection is attempted. Non-finite values warn too - int(inf) would
    # raise OverflowError, and nan silently disables every comparison.
    for bad in ("soon", "", None, float("nan"), float("inf")):
        with pytest.warns(RuntimeWarning, match="quota.time"):
            assert config.parse_float(bad, "quota.time", 3.0) == 3.0
        with pytest.warns(RuntimeWarning, match="max_threads"):
            assert config.parse_int(bad, "max_threads", 120) == 120
