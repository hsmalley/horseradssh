"""The shell entry point's command line help and version flags.

`--help` used to fall through as an invalid option (a RuntimeWarning,
then the interactive host prompt) and `-h` was taken as a hostname, so
the shell dialed a machine named "-h". Both flags are answered before
any config is read, so the help path must touch nothing: no settings
files, no ~/.ssh, no plugins, no connection.

The unknown-setting warning covers the sibling defect: a typo'd
--keyword=value pair was accepted and read by nothing, so the session
ran on the default in silence.
"""

import warnings

import pytest

import radssh
import radssh.shell


def _no_settings(*args, **kwargs):
    raise AssertionError("--help must be answered before settings are read")


def run_main(monkeypatch, capsys, *argv):
    monkeypatch.setattr(radssh.shell.config, "load_settings", _no_settings)
    monkeypatch.setattr(radssh.shell.sys, "argv", ["horseradssh", *argv])
    radssh.shell.radssh_shell_main()
    return capsys.readouterr()


def test_long_help_prints_usage_and_exits_cleanly(monkeypatch, capsys):
    out = run_main(monkeypatch, capsys, "--help")
    assert out.err == ""
    assert f"HorseradSSH {radssh.version}" in out.out
    assert "usage: horseradssh [options] [host ...]" in out.out
    assert "-h, --help" in out.out
    assert "--setting=value" in out.out


def test_short_help_matches_long(monkeypatch, capsys):
    out = run_main(monkeypatch, capsys, "-h")
    assert "usage: horseradssh" in out.out


def test_help_wins_over_hosts_and_still_connects_to_nothing(monkeypatch, capsys):
    # --help alongside a host list is still help: it must not start a
    # session against those hosts. load_settings is booby-trapped above.
    out = run_main(monkeypatch, capsys, "huey", "--help", "dewey")
    assert "usage: horseradssh" in out.out


def test_version_prints_only_the_version(monkeypatch, capsys):
    out = run_main(monkeypatch, capsys, "--version")
    assert out.out.strip() == f"HorseradSSH {radssh.version}"


def test_unknown_setting_warns_and_names_the_close_match():
    known = {"loglevel": "ERROR", "max_threads": "120"}
    with pytest.warns(RuntimeWarning, match=r"did you mean --loglevel=DEBUG"):
        radssh.shell._warn_unknown_settings({"logglevel": "DEBUG"}, known)


def test_unknown_setting_without_a_close_match_still_warns():
    with pytest.warns(RuntimeWarning, match=r"Unknown command line setting: --frobnicate=1"):
        radssh.shell._warn_unknown_settings({"frobnicate": "1"}, {"loglevel": "ERROR"})


def test_known_settings_and_plugin_namespaces_are_silent():
    known = {"loglevel": "ERROR", "user.settings": "~/.radssh_config"}
    options = {"loglevel": "DEBUG", "plugin.sftp.script_exec": "sh -c %s"}
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        radssh.shell._warn_unknown_settings(options, known)
    assert not caught
