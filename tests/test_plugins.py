"""Plugin loader isolation and failure reporting."""

import queue
import sys

import pytest

from radssh.plugins import discover_plugin, load_plugin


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
