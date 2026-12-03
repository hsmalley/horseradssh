"""Embedded default settings (radssh.config): the keys the shell reads at runtime.

The defaults live in one commented "keyword=value" blob inside config.py, so a
careless edit can drop a key that the shell and the documentation both
reference. Tests for the merged precedence order and the file format belong
here too.
"""

from radssh.config import load_default_settings


def test_auto_tty_present_in_embedded_defaults():
    # Audit finding 6: the key was missing from the blob entirely, and the
    # shell raised KeyError at startup for a documented setting.
    settings = load_default_settings()
    assert settings.get("auto_tty") == "off"
