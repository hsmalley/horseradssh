"""Tab completion never raises into readline (R9).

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
