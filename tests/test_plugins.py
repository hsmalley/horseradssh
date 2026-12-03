"""Plugin loader isolation and failure reporting."""

import queue
import sys

import pytest

from radssh.plugins import StarCommand, discover_plugin, load_plugin


def test_plugin_name_does_not_replace_same_named_module(tmp_path):
    # Pre-fix: load_plugin registered the plugin under its bare filename, so
    # a plugin named queue.py replaced the stdlib module for the process
    plugin = tmp_path / "queue.py"
    plugin.write_text("MARKER = 'plugin'\n")
    module = load_plugin(str(plugin))
    try:
        assert module.MARKER == "plugin"
        assert module.__name__ == "radssh._plugins.queue"
        assert sys.modules["queue"] is queue
        assert hasattr(sys.modules["queue"], "Queue")
    finally:
        sys.modules.pop("radssh._plugins.queue", None)


def test_discover_plugin_warning_reports_the_error(tmp_path):
    # Pre-fix: the repr(e) was passed as the `category` argument, which
    # warnings.warn ignores for Warning instances, so the reason was dropped
    broken = tmp_path / "broken.py"
    broken.write_text("raise ValueError('boom-detail')\n")
    with pytest.warns(RuntimeWarning, match="boom-detail"):
        assert discover_plugin(str(broken)) == (None, None, {})


def test_load_plugin_imports_module_with_star_commands(tmp_path):
    # The loader must import the module, expose its callables, and wrap plain
    # *command functions in StarCommand - the shell reads StarCommand
    # attributes (tab_completion, min_args) without ever checking the type
    plugin = tmp_path / "sample_plugin.py"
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
    try:
        assert callable(module.lookup)
        assert isinstance(module.star_commands["*hello"], StarCommand)
    finally:
        sys.modules.pop(module.__name__, None)


def test_load_plugin_rejects_non_python_file(tmp_path):
    not_python = tmp_path / "plugin.txt"
    not_python.write_text("not python")
    with pytest.raises(RuntimeError):
        load_plugin(str(not_python))


def test_genders_plugin_loads_without_the_optional_package(capsys):
    # F13: module-scope `import genders` failed load_plugin with
    # ModuleNotFoundError, logged at ERROR on every startup of a default
    # install. The package is not a dependency, so gp.genders is None here;
    # the plugin must import, no-op, and keep its star command registered.
    import radssh.extra_plugins.genders_plugin as gp

    assert gp.genders is None
    assert gp.lookup("genders:everything") is None
    assert gp.lookup("plain-query") is None
    gp.gender_lookup(None, None, "*genders")
    assert "genders package not installed" in capsys.readouterr().out
    assert "*genders" in gp.star_commands


def test_install_targets_the_user_directory_and_refuses_broken_modules(
    tmp_path, monkeypatch, capsys
):
    # R19: install() copied into site-packages (unwritable under uv in
    # steady state) and installed modules that failed discovery - the old
    # comment read "Install anyway (may consider blocking)"
    import radssh.plugins.__main__ as plugin_cli

    monkeypatch.setenv("HOME", str(tmp_path))
    good = tmp_path / "good_plugin.py"
    good.write_text("star_commands = {}\n")
    bad = tmp_path / "bad_plugin.py"
    bad.write_text("raise RuntimeError('boom')\n")

    plugin_cli.install_plugins(str(good), str(bad))

    target = tmp_path / ".radssh" / "plugins"
    out = capsys.readouterr().out
    assert (target / "good_plugin.py").exists()
    assert not (target / "bad_plugin.py").exists()
    assert "Not installing" in out and "boom" in out
    assert "plugins setting" in out  # the enable hint
    assert oct(target.stat().st_mode)[-3:] == "700"
