"""python -m radssh.setup: the scripted modes over the user settings
file, the schema's consistency with the defaults it claims to cover, and
the validation rules the editor, --set, and --check all share.

The curses loop is deliberately untested here: it only moves a cursor
and calls these functions, and driving a real terminal from pytest is
how test suites grow flaky. Everything that can regress - what gets
written, what gets validated, what gets backed up, what each flag
returns - is a plain function exercised below.
"""

import os
import sys
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from radssh import config, setup


@pytest.fixture
def isolated_home(monkeypatch, tmp_path):
    """HOME and the system settings path point at an empty temp dir, so
    the tool only ever sees files the test creates."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(config, "system_settings_file", str(tmp_path / "radssh_config"))
    return tmp_path


def user_file(home: Path) -> Path:
    return home / ".radssh_config"


# --- schema consistency ------------------------------------------------


def test_schema_covers_every_default_setting():
    # A default the editor cannot show or edit is a setting users can
    # only reach by hand-editing the file.
    defaults = config.load_default_settings()
    missing = set(defaults) - set(config.settings_schema)
    assert not missing, f"defaults missing from the schema: {sorted(missing)}"


def test_schema_extras_are_only_documented_plugin_keys():
    # The five keys the embedded defaults never provide (plugins ship
    # their own fallback) are the sanctioned extras; anything else means
    # a key was added to the schema without landing in the defaults.
    extras = set(config.settings_schema) - set(config.load_default_settings())
    assert extras == {
        "genders_file",
        "plugin.sftp.script_exec",
        "plugin.sftp.temp_dir",
        "plugin.star_cd.paths",
        "plugin.star_tty.rc_file",
    }


def test_schema_entries_are_well_formed():
    allowed = {"str", "int", "float", "bool", "choice"}
    for key, spec in config.settings_schema.items():
        assert spec.kind in allowed, key
        assert spec.help.strip(), key
        if spec.kind == "choice":
            assert spec.choices, key


def test_alias_source_default_is_off():
    # The opt-in contract: shipping anything but off would spawn an
    # interactive shell against the operator's rc files at every startup.
    assert config.load_default_settings()["plugin.alias.source"] == "off"


# --- validate_setting ---------------------------------------------------


def test_valid_values_pass():
    for key, value in [
        ("loglevel", "DEBUG"),
        ("output_mode", "ordered"),
        ("shell.console", "color"),
        ("shell.console", "monochrome"),
        ("shell.console", "formatters.ansi256"),  # plugin formatter form
        ("auto_tty", "on"),
        ("try_auth_none", "off"),
        ("max_threads", "120"),
        ("connect.retry_delay", "0.5"),
        ("quota.time", "0"),
        ("shell.prompt", "anything goes"),
        ("commands.forbidden", "telnet,ftp"),
        ("plugin.sftp.temp_dir", "/var/tmp"),
        ("plugin.anything.undocumented", "free"),  # plugin namespace
    ]:
        assert config.validate_setting(key, value) is None, key


def test_invalid_values_name_the_key_and_the_rule():
    assert "on or off" in config.validate_setting("auto_tty", "yes")
    assert "CRITICAL" in config.validate_setting("loglevel", "LOUD")
    assert "stream" in config.validate_setting("output_mode", "fast")
    assert "whole number" in config.validate_setting("max_threads", "many")
    assert "whole number" in config.validate_setting("max_threads", "10.5")
    assert "number" in config.validate_setting("quota.time", "soon")
    assert "number" in config.validate_setting("socket.timeout", "inf")


def test_unknown_key_suggests_the_closest_real_one():
    problem = config.validate_setting("logglevel", "DEBUG")
    assert "did you mean [loglevel]" in problem


def test_obsolete_key_names_its_replacement():
    problem = config.validate_setting("verbose", "on")
    assert "obsolete" in problem
    assert "loglevel" in problem


# --- model layer: render, save, rows ------------------------------------


def test_render_writes_header_then_only_overrides_sorted():
    text = setup.render({"loglevel": "DEBUG", "auto_tty": "on"})
    parsed = config.load_settings_file(StringIO(text))
    assert parsed == {"loglevel": "DEBUG", "auto_tty": "on"}
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    assert lines == ["auto_tty=on", "loglevel=DEBUG"]
    assert text.startswith("# RadSSH user settings")


def test_save_backs_up_the_previous_file_and_sets_0600(isolated_home):
    path = user_file(isolated_home)
    path.write_text("loglevel=INFO\n# their comment\n")
    backup = setup.save(path, {"loglevel": "DEBUG"})
    assert backup == path.with_name(path.name + ".bak")
    assert backup.read_text() == "loglevel=INFO\n# their comment\n"
    assert setup.read_overrides(path) == {"loglevel": "DEBUG"}
    assert (os.stat(path).st_mode & 0o777) == 0o600


def test_save_without_a_previous_file_creates_no_backup(isolated_home):
    path = user_file(isolated_home)
    assert setup.save(path, {"loglevel": "DEBUG"}) is None
    assert not path.with_name(path.name + ".bak").exists()


def test_save_preserves_keys_the_schema_does_not_know(isolated_home):
    # plugin.* keys (and hand-added ones) belong to the file; the editor
    # rewrites the file but must never drop them.
    path = user_file(isolated_home)
    path.write_text("plugin.custom.thing=value\nloglevel=INFO\n")
    overrides = setup.read_overrides(path)
    overrides["loglevel"] = "DEBUG"
    setup.save(path, overrides)
    assert setup.read_overrides(path)["plugin.custom.thing"] == "value"


def test_build_rows_shows_user_then_system_then_default(isolated_home):
    overrides = {"loglevel": "DEBUG"}
    system = {"loglevel": "INFO", "keepalive": "60"}
    defaults = config.load_default_settings()
    rows = {row.key: row for row in setup.build_rows(overrides, system, defaults)}
    assert (rows["loglevel"].value, rows["loglevel"].source) == ("DEBUG", "user")
    assert (rows["keepalive"].value, rows["keepalive"].source) == ("60", "system")
    assert rows["auto_tty"].source == "default"
    assert rows["plugin.sftp.temp_dir"].source == "unset"


def test_build_rows_appends_unknown_file_keys_without_spec():
    rows = setup.build_rows({"custom.key": "v"}, {}, {})
    tail = rows[-1]
    assert (tail.key, tail.value, tail.spec) == ("custom.key", "v", None)


# --- scripted mode: main() ---------------------------------------------


def test_set_writes_overrides_and_reports(isolated_home, capsys):
    assert setup.main(["--set", "loglevel=DEBUG", "--set", "auto_tty=on"]) == 0
    assert setup.read_overrides(user_file(isolated_home)) == {
        "loglevel": "DEBUG",
        "auto_tty": "on",
    }
    assert "Wrote 2 setting(s)" in capsys.readouterr().out


def test_invalid_set_leaves_the_file_untouched(isolated_home, capsys):
    path = user_file(isolated_home)
    path.write_text("loglevel=INFO\n")
    assert setup.main(["--set", "loglevel=LOUD"]) == 2
    assert setup.read_overrides(path) == {"loglevel": "INFO"}
    assert "Nothing was written" in capsys.readouterr().err


def test_set_backs_up_an_existing_file(isolated_home):
    path = user_file(isolated_home)
    path.write_text("loglevel=INFO\n")
    setup.main(["--set", "loglevel=DEBUG"])
    assert (path.with_name(path.name + ".bak")).read_text() == "loglevel=INFO\n"


def test_get_prints_user_override_then_system_then_default(isolated_home, capsys):
    (isolated_home / "radssh_config").write_text("loglevel=INFO\nkeepalive=60\n")
    path = user_file(isolated_home)
    path.write_text("keepalive=300\n")

    assert setup.main(["--get", "loglevel"]) == 0
    assert capsys.readouterr().out == "INFO\n"  # system file beats default
    assert setup.main(["--get", "keepalive"]) == 0
    assert capsys.readouterr().out == "300\n"  # user file beats system
    assert setup.main(["--get", "auto_tty"]) == 0
    assert capsys.readouterr().out == "off\n"  # default


def test_get_unknown_key_fails_with_a_suggestion(isolated_home, capsys):
    assert setup.main(["--get", "logglevel"]) == 1
    assert "did you mean [loglevel]" in capsys.readouterr().err


def test_unset_removes_only_an_existing_override(isolated_home, capsys):
    path = user_file(isolated_home)
    path.write_text("loglevel=DEBUG\nauto_tty=on\n")
    assert setup.main(["--unset", "loglevel", "--unset", "never_set"]) == 0
    assert setup.read_overrides(path) == {"auto_tty": "on"}
    out = capsys.readouterr().out
    assert "not set" in out  # the no-op says so instead of failing


def test_list_marks_each_value_source(isolated_home, capsys):
    (isolated_home / "radssh_config").write_text("keepalive=60\n")
    user_file(isolated_home).write_text("loglevel=DEBUG\n")
    assert setup.main(["--list"]) == 0
    out = capsys.readouterr().out
    assert "loglevel" in out and "[user file]" in out
    assert "keepalive" in out and "[system file]" in out
    assert "auto_tty" in out and "[default]" in out


def test_check_passes_a_clean_or_unknown_key_file(isolated_home, capsys):
    path = user_file(isolated_home)
    path.write_text("loglevel=DEBUG\nplugin.custom.thing=v\nnot_a_setting=1\n")
    assert setup.main(["--check"]) == 0
    out = capsys.readouterr().out
    assert "OK:" in out
    assert "note:" in out  # unknown key: kept, mentioned, not fatal


def test_check_fails_on_invalid_value_and_obsolete_key(isolated_home, capsys):
    user_file(isolated_home).write_text("loglevel=LOUD\nverbose=on\n")
    assert setup.main(["--check"]) == 1
    out = capsys.readouterr().out
    assert out.count("error:") == 2
    assert "2 problem(s)" in out


def test_check_on_a_missing_file_is_not_an_error(isolated_home, capsys):
    assert setup.main(["--check"]) == 0
    assert "nothing to check" in capsys.readouterr().out


def test_dump_round_trips_through_the_file_reader(isolated_home, capsys):
    user_file(isolated_home).write_text("# a comment\nloglevel=DEBUG\n")
    assert setup.main(["--dump"]) == 0
    parsed = config.load_settings_file(StringIO(capsys.readouterr().out))
    assert parsed == {"loglevel": "DEBUG"}


def test_conflicting_modes_are_a_usage_error(isolated_home):
    assert setup.main(["--list", "--check"]) == 2
    assert setup.main(["--list", "--set", "loglevel=DEBUG"]) == 2


def test_disabled_user_settings_is_reported_not_crashed(isolated_home, capsys):
    (isolated_home / "radssh_config").write_text("user.settings=\n")
    assert setup.main(["--list"]) == 2
    assert "disabled" in capsys.readouterr().err


def test_bare_invocation_without_a_terminal_exits_2(monkeypatch, isolated_home, capsys):
    # The curses editor needs a real terminal; from a pipe or CI the tool
    # must point at the scripted flags instead of raising. Only stdin is
    # replaced: the code short-circuits on it, so stdout is never touched
    # (patching stdout would collide with capsys's own capture).
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert setup.main([]) == 2
    assert "--list" in capsys.readouterr().err


def test_shell_console_options_offer_256_color_and_typing_escape():
    # The discoverability contract: the 256-color modes must be pickable,
    # every offered value must pass validation, and every formatter name
    # must name a real function in the formatters plugin.
    from radssh.plugins import formatters

    row = setup.Row("shell.console", "color", "default", config.settings_schema["shell.console"])
    options = setup.options_for(row)
    assert "formatters.ansi256" in options
    assert options[-1] == setup._CUSTOM_VALUE
    for option in options[:-1]:
        assert config.validate_setting("shell.console", option) is None
    for option in options:
        if option.startswith("formatters."):
            assert hasattr(formatters, option.split(".", 1)[1])


def test_options_for_constrained_and_free_keys():
    schema = config.settings_schema
    bool_row = setup.Row("auto_tty", "off", "default", schema["auto_tty"])
    assert setup.options_for(bool_row) == ["on", "off"]
    loglevel_row = setup.Row("loglevel", "ERROR", "default", schema["loglevel"])
    assert setup.options_for(loglevel_row) == ["CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"]
    str_row = setup.Row("logdir", "session_x", "default", schema["logdir"])
    assert setup.options_for(str_row) == []
    unknown_row = setup.Row("custom.key", "v", "user", None)
    assert setup.options_for(unknown_row) == []


def test_store_applies_minimal_file_discipline():
    # Picking what is already in force stores nothing; picking anything
    # else stores one line; picking the in-force value again drops the
    # override instead of leaving a redundant line behind.
    state = setup._TuiState(
        path=user_file(Path("/unused")),
        overrides={},
        system={"keepalive": "60"},
        defaults=config.load_default_settings(),
    )
    row = setup.Row("keepalive", "60", "system", config.settings_schema["keepalive"])
    setup._store(state, row, "60")
    assert state.overrides == {}
    assert not state.dirty
    setup._store(state, row, "180")
    assert state.overrides == {"keepalive": "180"}
    assert state.dirty
    setup._store(state, row, "60")
    assert state.overrides == {}


def test_tui_state_dirty_tracks_edits_and_save(isolated_home):
    # The quit guard's whole logic: edits mark the state dirty, a save
    # clears it, a further edit marks it again.
    state = setup._TuiState(
        path=user_file(isolated_home),
        overrides={},
        system={},
        defaults=config.load_default_settings(),
    )
    assert not state.dirty
    state.overrides["loglevel"] = "DEBUG"
    assert state.dirty
    state.snapshot = dict(state.overrides)
    assert not state.dirty
