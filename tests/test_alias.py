"""Local alias loading and history/alias interaction.

The loading tests run the real shell subprocess against a controlled
$HOME, so the pipeline (source file -> alias -> sed -> parse) is
exercised end to end instead of mocked.
"""

import pytest

import radssh.plugins.alias as alias_plugin


@pytest.fixture(autouse=True)
def _clean_state():
    alias_plugin.aliases.clear()
    alias_plugin.last_command = ""
    yield
    alias_plugin.aliases.clear()
    alias_plugin.last_command = ""


@pytest.fixture
def alias_source_on():
    """The opt-in plugin.alias.source=on; loading tests only exercise the
    rc-sourcing path when the setting enables it."""
    alias_plugin.settings["source"] = "on"
    yield
    alias_plugin.settings["source"] = "off"


def _home_with(tmp_path, monkeypatch, filename, content):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    (home / filename).write_text(content)
    monkeypatch.setenv("HOME", str(home))


def test_init_loads_aliases_from_bashrc(tmp_path, monkeypatch, alias_source_on):
    _home_with(
        tmp_path,
        monkeypatch,
        ".bashrc",
        "alias ll='ls -l'\nalias gs='git status'\n",
    )
    alias_plugin.init()
    assert alias_plugin.aliases == {"ll": "ls -l", "gs": "git status"}


def test_init_strips_prefix_on_the_sh_profile_path_too(tmp_path, monkeypatch, alias_source_on):
    # bash prints `alias name='value'` (hence the sed on its two paths); the
    # sh path had no sed, so a shell emitting that reusable-input form left
    # keys as "alias ll", which the first-word match can never hit. bash,
    # dash, and macOS sh were probed while writing this test: dash and
    # macOS sh print unprefixed (sed no-ops), bash prints prefixed.
    _home_with(tmp_path, monkeypatch, ".profile", "alias ll='ls -l'\n")
    alias_plugin.init()
    assert alias_plugin.aliases == {"ll": "ls -l"}, (
        f"sh path must strip the 'alias ' prefix; got {sorted(alias_plugin.aliases)}"
    )


def test_init_ignores_stray_stdout_lines(tmp_path, monkeypatch, alias_source_on):
    # Pre-fix: a line without "=" raised ValueError out of init() and
    # disabled the whole alias plugin for the session
    _home_with(
        tmp_path,
        monkeypatch,
        ".bashrc",
        "echo 'Welcome to Ubuntu'\nalias ll='ls -l'\n",
    )
    alias_plugin.init()
    assert alias_plugin.aliases == {"ll": "ls -l"}


def test_init_tolerates_unquoted_alias_values(tmp_path, monkeypatch, alias_source_on):
    # Locks parser tolerance: bash, dash, and macOS sh were all probed and
    # quote even a plain `alias vi=vim`, but the format is shell-defined,
    # so value.strip()[1:-1] must not chop a bare word
    _home_with(tmp_path, monkeypatch, ".bashrc", "alias vi=vim\n")
    alias_plugin.init()
    assert alias_plugin.aliases == {"vi": "vim"}


def test_init_without_any_shell_file_loads_nothing(tmp_path, monkeypatch, alias_source_on):
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    alias_plugin.init()
    assert alias_plugin.aliases == {}


def test_history_expansion_scope_matches_substitution():
    # F-037: detection and replacement must agree - replace() rewrites every
    # occurrence anywhere in the line (bash-like), so "x!!" expands too. The
    # old word-based detection tested whole words but still rewrote the
    # substring
    alias_plugin.last_command = "ls -l"
    assert alias_plugin.command_listener("echo x!!") == "echo xls -l"


def test_alias_applies_to_history_expanded_line():
    alias_plugin.aliases["ll"] = "ls -l"
    alias_plugin.last_command = "ll"
    # Pre-fix: the alias lookup used the original first word ("!!"), so the
    # expanded line never reached its own alias
    assert alias_plugin.command_listener("!!") == "ls -l"
    # the alias result must not become last_command (comment in the code)
    assert alias_plugin.last_command == "ll"


def test_alias_expands_first_word_and_stores_pre_alias_line():
    alias_plugin.aliases["ll"] = "ls -l"
    assert alias_plugin.command_listener("ll -l") == "ls -l -l"
    assert alias_plugin.last_command == "ll -l"


def test_history_expansion_guards_do_not_crash():
    # Pre-fix: !$ with empty history and !999 past the end raised
    # IndexError straight out of the listener and killed the session. The
    # expansion must fall through unchanged instead. The autouse fixture has
    # already cleared last_command and the alias table; the !nnn path does not
    # consult last_command, so the first call cannot poison the second.
    assert alias_plugin.command_listener("echo !$") is None
    assert alias_plugin.command_listener("!999") is None


def test_init_survives_a_hanging_shell_rc(monkeypatch, tmp_path, alias_source_on):
    # rc sourcing is bounded: an rc file that prompts or hangs must not
    # stall shell startup forever
    (tmp_path / ".bashrc").write_text("alias ll='ls -l'\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(alias_plugin, "aliases", {})
    seen = {}

    def hang(cmd, **kwargs):
        seen["timeout"] = kwargs.get("timeout")
        raise alias_plugin.subprocess.TimeoutExpired(cmd, seen["timeout"])

    monkeypatch.setattr(alias_plugin.subprocess, "run", hang)
    alias_plugin.init()
    assert seen.get("timeout")  # a bound was passed at all
    assert alias_plugin.aliases == {}  # skipped, not crashed


def test_init_prefers_zshrc_when_zsh_is_the_shell(monkeypatch, tmp_path, alias_source_on):
    from types import SimpleNamespace

    (tmp_path / ".zshrc").write_text("alias zz='zig'\n")
    (tmp_path / ".bashrc").write_text("alias bb='zag'\n")  # must not win
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(alias_plugin.shutil, "which", lambda name: "/bin/zsh")
    monkeypatch.setattr(alias_plugin, "aliases", {})
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        assert kwargs.get("stderr") is not None  # rc stderr stays out of the session
        return SimpleNamespace(stdout=b"zz='zig'\n")  # post-sed shape

    monkeypatch.setattr(alias_plugin.subprocess, "run", fake_run)
    alias_plugin.init()
    assert seen["cmd"][0] == "zsh"
    assert alias_plugin.aliases == {"zz": "zig"}


def test_history_index_zero_and_negatives_stay_literal(monkeypatch):
    # history indexes are 1-based: !0 is the usage error bash treats it
    # as (not hist[-1], the MOST recent entry), and !-1 stays literal
    monkeypatch.setattr(alias_plugin, "gather_history", lambda: ["first cmd", "second cmd"])
    assert alias_plugin.command_listener("!0") is None
    assert alias_plugin.command_listener("!-1") is None
    # 1-based indexing still works
    assert alias_plugin.command_listener("!1") == "first cmd"


def test_init_keeps_rc_stderr_out_of_the_session(tmp_path, monkeypatch, capfd, alias_source_on):
    # subprocess.run captured stdout only: anything .bashrc printed to
    # stderr (a broken prompt, a missing command) landed unprefixed in
    # the middle of the shell session, unattributed to its source.
    _home_with(
        tmp_path,
        monkeypatch,
        ".bashrc",
        "echo 'bashrc is broken' >&2\nalias ll='ls -l'\n",
    )
    alias_plugin.init()
    assert "ll" in alias_plugin.aliases  # stdout side still parsed
    captured = capfd.readouterr()
    assert "bashrc is broken" not in captured.err


def test_init_does_not_source_rc_unless_opted_in(tmp_path, monkeypatch):
    # The default contract: no plugin.alias.source=on means no subprocess
    # and no aliases - the shell never sources a user rc file or rewrites
    # typed commands behind the operator's back.
    _home_with(
        tmp_path,
        monkeypatch,
        ".bashrc",
        "alias ll='ls -l'\n",
    )
    assert alias_plugin.settings.get("source") == "off"  # the shipped default
    runs = []
    monkeypatch.setattr(alias_plugin.subprocess, "run", lambda *a, **k: runs.append(a))
    alias_plugin.init()
    assert runs == []  # no shell was ever spawned
    assert alias_plugin.aliases == {}
