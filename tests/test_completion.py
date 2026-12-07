"""Tab completion never raises into readline.

A completer exception prints a traceback into the prompt instead of
completing. The three paths that could raise: a remote parent directory
that does not exist yet (the common absolute-path-under-construction
case), the same for local paths, and *command completion indexing one
past its list on readline's final Tab press - the path completers append
a None sentinel for that, star never did.
"""

from types import SimpleNamespace

import radssh.shell as shell_module
from tests.test_ssh import _FakeTransport


class _RaisingSFTP:
    def listdir(self, path):
        raise FileNotFoundError(path)

    def close(self):
        pass


class _SFTPTransport(_FakeTransport):
    def open_sftp_client(self):
        return _RaisingSFTP()


def _handler(cluster=None, star=None):
    cluster = cluster if cluster is not None else SimpleNamespace(connections={})
    star = star if star is not None else SimpleNamespace(commands=("*aaa",))
    return shell_module.radssh_tab_handler(cluster, star)


def test_remote_completion_survives_a_missing_parent_directory():
    handler = _handler(cluster=SimpleNamespace(connections={"h1": _SFTPTransport()}))
    # Pre-fix: listdir's FileNotFoundError propagated out of the completer
    assert handler.complete_remote_path("/no/such/dir/ab", "", 0) is None


def test_remote_path_completion_names_a_live_session_without_sftp(capsys):
    # Purpose: on the mitogen back end every session is live but none is
    # paramiko - "No authenticated connections" named the wrong condition
    # for a cluster that was fully connected.
    class _Live:
        def is_active(self):
            return True

        def is_authenticated(self):
            return True

    handler = _handler(cluster=SimpleNamespace(connections={"h1": _Live()}))

    assert handler.complete_remote_path("", "", 0) is None

    out = capsys.readouterr().out
    assert "needs a paramiko session" in out
    assert "No authenticated connections" not in out


def test_local_completion_survives_a_missing_parent_directory():
    handler = _handler()
    # Pre-fix: os.listdir raised the same way as the remote path
    assert handler.complete_local_path("/nonexistent-parent-xyz/ab", "", 0) is None


def test_star_completion_past_the_last_choice_returns_none():
    handler = _handler()
    # Pre-fix: IndexError on readline's final Tab press
    assert handler.complete_star_command("*aaa", "*aaa", 5) is None
    # the in-range case still returns the choice
    assert handler.complete_star_command("*aaa", "*aaa", 0) is not None


def test_first_word_tab_completes_loaded_aliases(monkeypatch):
    # Upstream radssh #19: aliases known from *alias / the shell rc never
    # took part in completion - the first word went straight to the remote
    # path completer (which prints "No authenticated connections").
    handler = shell_module.radssh_tab_handler(
        SimpleNamespace(connections={}),
        SimpleNamespace(commands=("*aaa",)),
        aliases={"ll": "ls -l", "la": "ls -la"},
    )
    monkeypatch.setattr(shell_module.readline, "get_line_buffer", lambda: "l")
    monkeypatch.setattr(shell_module.readline, "get_endidx", lambda: 1)
    assert handler.complete("l", 0) == "la "  # sorted order
    assert handler.complete("l", 1) == "ll "
    assert handler.complete("l", 2) is None  # round over


def test_alias_completion_passes_through_when_nothing_matches(monkeypatch):
    # A non-alias first word keeps the old behavior: fall through to the
    # remote path completer instead of hijacking the round.
    handler = shell_module.radssh_tab_handler(
        SimpleNamespace(connections={}),
        SimpleNamespace(commands=("*aaa",)),
        aliases={"ll": "ls -l"},
    )
    monkeypatch.setattr(shell_module.readline, "get_line_buffer", lambda: "web1")
    monkeypatch.setattr(shell_module.readline, "get_endidx", lambda: 4)
    assert handler.complete("web1", 0) is None  # no alias match -> path path


def test_alias_completion_sees_an_alias_added_mid_session():
    # The constructor must keep the LIVE dict: *alias additions after the
    # completer is built have to complete too.
    live = {"old": "echo old"}
    handler = shell_module.radssh_tab_handler(
        SimpleNamespace(connections={}), SimpleNamespace(commands=("*aaa",)), aliases=live
    )
    live["new"] = "echo new"
    assert any(name.startswith("ne") for name in handler.aliases)
