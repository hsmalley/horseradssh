"""Session artifacts are private regardless of the ambient umask (FIND-04).

A default desktop umask (022) leaves the session logdir 0755 and every file
in it - command log, out/err logs, tapes, *get output - 0644, world-readable
on a shared machine. _prepare_session_logdir sets 077 before creating the
directory, and the umask must stay in force for every artifact created later
in the session.
"""

import os
import stat

from radssh.shell import _prepare_session_logdir


def test_session_logdir_and_artifacts_are_private(tmp_path):
    ambient = os.umask(0o022)  # the ordinary default this must override
    try:
        logdir = _prepare_session_logdir({"logdir": str(tmp_path / "sess")})
        assert logdir == str(tmp_path / "sess")
        assert stat.S_IMODE(os.stat(logdir).st_mode) == 0o700
        # The umask remains set: a file created later in the session (the
        # command log, out.log, a VCR tape) inherits the same privacy
        artifact = tmp_path / "sess" / "session.commands"
        artifact.write_text("uptime\n")
        assert stat.S_IMODE(artifact.stat().st_mode) == 0o600
    finally:
        os.umask(ambient)


def test_blank_logdir_creates_nothing_but_still_sets_the_umask(tmp_path):
    # Logging to stdout only: no directory gets created, but the umask
    # must still be set - the shell writes ~/.radssh_history on exit even
    # with logging off, and an ambient 022 would leave it 0644
    ambient = os.umask(0o022)
    try:
        assert _prepare_session_logdir({"logdir": ""}) == ""
        # Write before reading the umask back: os.umask(x) both sets and
        # returns, so reading it here would undo 077 for the file below
        history = tmp_path / ".radssh_history"
        history.write_text("uptime\n")
        assert stat.S_IMODE(history.stat().st_mode) == 0o600
        assert os.umask(0o022) == 0o077
    finally:
        os.umask(ambient)
