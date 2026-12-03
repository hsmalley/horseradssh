"""*cd: session directory handling, including paths with spaces."""

from types import SimpleNamespace

import pytest

import radssh.plugins.star_cd as star_cd_plugin


@pytest.fixture(autouse=True)
def _reset_settings():
    star_cd_plugin.settings["curr_dir"] = "~"
    star_cd_plugin.settings["paths"] = ""
    yield
    star_cd_plugin.settings["curr_dir"] = "~"
    star_cd_plugin.settings["paths"] = ""


def _cluster():
    return SimpleNamespace(user_vars={})


def test_star_cd_rejoins_a_path_with_spaces():
    # The shell split()s the line, so `*cd /my dir` arrives as two arguments;
    # pre-fix only args[0] was used and the rest was silently dropped
    cluster = _cluster()
    star_cd_plugin.star_cd(cluster, None, "*cd /my dir", "/my", "dir")
    assert star_cd_plugin.settings["curr_dir"] == "/my dir"
    assert cluster.user_vars["%curr_dir%"] == "/my dir"


def test_star_cd_relative_path_appends_to_current():
    star_cd_plugin.settings["curr_dir"] = "/srv/data"
    star_cd_plugin.star_cd(_cluster(), None, "*cd sub dir", "sub", "dir")
    assert star_cd_plugin.settings["curr_dir"] == "/srv/data/sub dir"


def test_star_cd_bare_call_resets_to_home():
    star_cd_plugin.settings["curr_dir"] = "/srv"
    star_cd_plugin.star_cd(_cluster(), None, "*cd")
    assert star_cd_plugin.settings["curr_dir"] == "~"


def test_command_listener_quotes_spaces_but_keeps_tilde_expansion():
    star_cd_plugin.settings["curr_dir"] = "~/my dir"
    # Quote removal runs after the remote shell's tilde expansion, so
    # ~/my'dir' still expands home and stays a single word
    assert star_cd_plugin.command_listener("ls") == "cd ~/my' dir' && ls"


def test_command_listener_leaves_plain_paths_untouched():
    star_cd_plugin.settings["curr_dir"] = "~/subdir"
    assert star_cd_plugin.command_listener("ls -l") == "cd ~/subdir && ls -l"


def test_command_listener_quotes_paths_setting():
    star_cd_plugin.settings["paths"] = "/opt/my tools"
    assert star_cd_plugin.command_listener("echo hi") == "PATH=$PATH:/opt/my' tools'; echo hi"


def test_command_listener_ignores_star_commands_and_empty_lines():
    star_cd_plugin.settings["curr_dir"] = "/srv"
    assert star_cd_plugin.command_listener("*info") is None
    assert star_cd_plugin.command_listener("") is None
    # no cd/PATH configured: unchanged commands are not rewritten
    star_cd_plugin.settings["curr_dir"] = "~"
    assert star_cd_plugin.command_listener("uptime") is None
