"""python -m radssh.plugins: usage, install refusal/success, listing."""

import warnings

import pytest

import radssh.plugins.__main__ as plugin_cli

_GOOD = (
    "settings = {}\n\n"
    "def init(**kwargs):\n    return None\n\n"
    "def noop(cluster, logdir, cmd, *args):\n    return None\n\n"
    'star_commands = {"*noop": noop}\n'
)
_BROKEN = "raise ValueError('boom-detail')\n"


def test_usage_prints_both_subcommands(capsys):
    plugin_cli.usage()
    out = capsys.readouterr().out
    assert "python -m radssh.plugins list" in out
    assert "python -m radssh.plugins install" in out


def test_install_copies_a_valid_plugin(tmp_path, capsys):
    src = tmp_path / "good.py"
    src.write_text(_GOOD)
    dest = tmp_path / "installed"
    dest.mkdir()
    plugin_cli.install(str(src), str(dest))
    assert "Installed plugin" in capsys.readouterr().out
    assert (dest / "good.py").read_text() == _GOOD


def test_install_refuses_a_module_that_fails_discovery(tmp_path, capsys):
    src = tmp_path / "bad.py"
    src.write_text(_BROKEN)
    dest = tmp_path / "installed"
    dest.mkdir()
    plugin_cli.install(str(src), str(dest))
    out = capsys.readouterr().out
    assert "Not installing" in out and "bad.py" in out
    assert not (dest / "bad.py").exists()


def test_install_plugins_without_arguments(capsys):
    plugin_cli.install_plugins()
    assert "Nothing to install" in capsys.readouterr().out


def test_install_plugins_skips_paths_that_are_neither(tmp_path, monkeypatch, capsys):
    # install_plugins expands ~/.radssh/plugins: without HOME pinned to
    # tmp_path this test walks the real home directory of whoever runs it
    monkeypatch.setenv("HOME", str(tmp_path))
    plugin_cli.install_plugins(str(tmp_path / "ghost"))
    assert "Skipping" in capsys.readouterr().out


def test_install_plugins_walks_a_directory(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    srcdir = tmp_path / "incoming"
    srcdir.mkdir()
    (srcdir / "good.py").write_text(_GOOD)
    (srcdir / "bad.py").write_text(_BROKEN)
    (srcdir / "notes.txt").write_text("not a plugin\n")
    plugin_cli.install_plugins(str(srcdir))
    out = capsys.readouterr().out
    assert "Installing plugins into" in out
    assert "Installed plugin" in out
    # the broken module and the non-Python file are refused, not copied
    assert out.count("Not installing") == 2
    target = tmp_path / ".radssh" / "plugins"
    assert (target / "good.py").exists()
    assert not (target / "bad.py").exists()
    assert not (target / "notes.txt").exists()


def test_list_plugins_reports_init_lookup_and_commands(tmp_path, capsys):
    pdir = tmp_path / "collection"
    pdir.mkdir()
    (pdir / "good.py").write_text(_GOOD)
    (pdir / "broken.py").write_text(_BROKEN)
    (pdir / "readme.txt").write_text("ignored\n")
    with pytest.warns(RuntimeWarning, match="boom-detail"):
        plugin_cli.list_plugins(str(pdir))
    out = capsys.readouterr().out
    assert f"Plugins in {pdir}" in out
    assert "plugin has init() function" in out
    assert "plugin defines 1 *commands" in out
    assert "*noop" in out
    # discover_plugin reports a broken module as a warning and a
    # (None, None, {}) tuple, so the listing shows the name and moves on;
    # non-Python files never reach discovery
    assert "readme.txt" not in out


def test_list_plugins_error_branch_when_warnings_are_errors(tmp_path, capsys):
    # The "*** Error loading plugin" arm is reachable when RuntimeWarning is
    # escalated (a -W error run): discover's warning then raises out of it
    # and the listing reports the module instead of dying
    pdir = tmp_path / "collection"
    pdir.mkdir()
    (pdir / "broken.py").write_text(_BROKEN)
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        plugin_cli.list_plugins(str(pdir))
    out = capsys.readouterr().out
    assert "*** Error loading plugin" in out and "boom-detail" in out


def test_list_plugins_defaults_to_the_package_directory(capsys):
    plugin_cli.list_plugins()
    out = capsys.readouterr().out
    # the shipped tree lists itself: the sftp plugin defines *propagate
    assert "Plugins in" in out
    assert "*propagate" in out


def test_list_plugins_tolerates_a_missing_directory(tmp_path, capsys):
    # os.listdir on a configured plugins dir that was never created
    # raised out of the listing (round-2 P3)
    plugin_cli.list_plugins(str(tmp_path / "never-created"))
    assert "(directory not found)" in capsys.readouterr().out
