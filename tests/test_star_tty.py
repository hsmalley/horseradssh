"""*tty must restore the terminal state when the session ends early.

setcbreak leaves ISIG enabled, so Ctrl-C during a session raises
KeyboardInterrupt, which no except-Exception in radssh_tty catches: it
propagates to the shell handler. Without the finally block, termios state
and the stdin flags would stay mutated (a raw terminal) for the rest of
the shell session.
"""

import threading

import paramiko
import pytest

import radssh.plugins.star_tty as star_tty
from tests.test_ssh import _LiveSession


class _InterruptingCluster:
    """Raises KeyboardInterrupt where radssh_tty resolves the first host."""

    def locate(self, name):
        raise KeyboardInterrupt


class _FakeStdin:
    def fileno(self):
        return 0

    def isatty(self):
        return True


def test_terminal_state_restored_when_session_is_interrupted(monkeypatch):
    restored = {}
    fcntl_ops = []

    def fake_fcntl(fd, op, *rest):
        fcntl_ops.append(op)
        return 0

    def fake_tcsetattr(fd, when, mode):
        restored["mode"] = mode

    monkeypatch.setattr(star_tty, "terminal_size", lambda: (80, 24))
    monkeypatch.setattr(star_tty.sys, "stdin", _FakeStdin())
    monkeypatch.setattr(star_tty.termios, "tcgetattr", lambda fd: "OLDMODE")
    monkeypatch.setattr(star_tty.termios, "tcsetattr", fake_tcsetattr)
    monkeypatch.setattr(star_tty.tty, "setraw", lambda fd: None)
    monkeypatch.setattr(star_tty.tty, "setcbreak", lambda fd: None)
    monkeypatch.setattr(star_tty.fcntl, "fcntl", fake_fcntl)

    with pytest.raises(KeyboardInterrupt):
        star_tty.radssh_tty(_InterruptingCluster(), None, "*tty", "host1")

    # Terminal mode restored, and stdin flags restored (F_SETFL written twice:
    # once to go non-blocking, once to put the original flags back)
    assert restored.get("mode") == "OLDMODE"
    assert fcntl_ops.count(star_tty.fcntl.F_SETFL) == 2


def test_settings_carries_the_rc_commands_default():
    # rc_commands ships as a default: *tty through the API (or a loader
    # skip that never runs init()) must not raise KeyError at the first rc
    # consumption
    assert star_tty.settings.get("rc_commands") == []


def test_radssh_tty_refuses_when_stdin_is_not_a_terminal(monkeypatch, capsys):
    # termios.tcgetattr ran before any guard: a piped stdin (cron, CI,
    # redirect) crashed with termios.error instead of explaining what is
    # missing - and nothing should touch terminal state on that path
    monkeypatch.setattr(star_tty, "terminal_size", lambda: (80, 24))
    monkeypatch.setattr(star_tty.sys, "stdin", type("_Pipe", (), {"isatty": lambda self: False})())
    monkeypatch.setattr(star_tty.termios, "tcgetattr", lambda fd: pytest.fail("tcgetattr ran"))

    cluster = _TtyCluster(["h1"])
    star_tty.radssh_tty(cluster, None, "*tty")

    assert "interactive terminal" in capsys.readouterr().out
    assert cluster.connections["h1"].opened == 0


def test_terminal_size_falls_back_when_stdin_is_not_a_tty(monkeypatch):
    # fd 0 under piped stdin (cron, CI, API embeds) - the ioctl raises
    # OSError before *tty's restore path even exists; fall back to 80x24
    def boom(*args, **kwargs):
        raise OSError(25, "Inappropriate ioctl for device")

    monkeypatch.setattr(star_tty.fcntl, "ioctl", boom)
    assert star_tty.terminal_size() == (80, 24)


def test_terminal_size_reads_the_window_size(monkeypatch):
    import struct

    monkeypatch.setattr(
        star_tty.fcntl,
        "ioctl",
        lambda fd, req, buf: struct.pack("HHHH", 24, 80, 0, 0),
    )
    assert star_tty.terminal_size() == (80, 24)  # (cols, lines)


# ---------------------------------------------------------------------------
# init(), posix_shell(), and the radssh_tty session paths beyond the
# interrupt regression above


@pytest.fixture(autouse=True)
def _reset_settings():
    star_tty.settings["rc_file"] = None
    star_tty.settings["rc_commands"] = []
    star_tty.settings["prompt_delay"] = "5.0"
    yield
    star_tty.settings["rc_file"] = None
    star_tty.settings["rc_commands"] = []
    star_tty.settings["prompt_delay"] = "5.0"


def test_init_reads_the_rc_file_skipping_comments_and_blanks(tmp_path):
    rc = tmp_path / "rcfile"
    rc.write_text("# comment line\necho hi\n\n  pwd  \n")
    star_tty.settings["rc_file"] = str(rc)
    star_tty.init()
    # blank lines survive the strip and are sent as empty commands - the
    # documented reading order, pinned so a "helpful" skip is a visible change
    assert star_tty.settings["rc_commands"] == ["echo hi", "", "pwd"]


def test_init_without_an_rc_file_resets_the_command_list():
    star_tty.settings["rc_commands"] = ["stale from last session"]
    star_tty.settings["rc_file"] = None
    star_tty.init()
    assert star_tty.settings["rc_commands"] == []


def test_init_tolerates_an_unreadable_rc_file():
    star_tty.settings["rc_file"] = "/nonexistent/rc/file"
    star_tty.init()
    assert star_tty.settings["rc_commands"] == []


class _Chan:
    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.sent = []

    def recv(self, size):
        item = next(self.chunks)
        if isinstance(item, Exception):
            raise item
        return item

    def send(self, data):
        # paramiko Channel.send() may write fewer bytes than given and the
        # caller discarded the count - model the worst case (one byte lands)
        self.sent.append(data[:1])

    def sendall(self, data):
        self.sent.append(data)


def test_posix_shell_relays_output_until_eof(monkeypatch, capsys):
    chan = _Chan([b"hello\r\n", b""])

    def fake_select(read, write, err, timeout=None):
        if read:
            return ([read[0]], [], [])
        return ([], list(write), [])

    monkeypatch.setattr(star_tty.select, "select", fake_select)
    star_tty.posix_shell(chan, "UTF-8")
    out = capsys.readouterr().out
    assert "hello" in out
    assert "*** EOF ***" in out


def test_posix_shell_sends_stdin_to_the_channel(monkeypatch, capsys):
    chan = _Chan([b""])
    calls = {"delay": 0}
    stdin = type(
        "_Stdin",
        (),
        {"read": lambda self: "ls -l\n", "fileno": lambda self: 0},
    )()

    def fake_select(read, write, err, timeout=None):
        if read and len(read) == 2:
            # [chan, stdin]: first round the user types, later rounds the
            # channel has data (EOF)
            calls["delay"] += 1
            return ([read[1] if calls["delay"] == 1 else read[0]], [], [])
        if read:
            return ([read[0]], [], [])
        return ([], list(write), [])

    monkeypatch.setattr(star_tty.select, "select", fake_select)
    monkeypatch.setattr(star_tty.sys, "stdin", stdin)
    # stdin bytes come through os.read (fd 0 is O_NONBLOCK in a real *tty
    # session - TextIOWrapper.read() there can raise or desync select)
    monkeypatch.setattr(star_tty.os, "read", lambda fd, n: b"ls -l\n")
    star_tty.posix_shell(chan, "UTF-8")
    # Pre-fix: the relay used chan.send() (paramiko: may write fewer bytes
    # than given, count discarded) so keystrokes truncated; _Chan.send now
    # models that worst case and sendall() must carry the full buffer
    assert chan.sent == [b"ls -l\n"]


def test_posix_shell_decodes_past_an_undecodable_byte(monkeypatch, capsys):
    # An undecodable byte must be replaced once, not held: a bad byte in
    # the buffer re-fails on every later read and stalls output for the
    # rest of the session.
    chan = _Chan([b"\xff", b"hi", b""])

    def fake_select(read, write, err, timeout=None):
        if read:
            return ([read[0]], [], [])
        return ([], list(write), [])

    monkeypatch.setattr(star_tty.select, "select", fake_select)
    star_tty.posix_shell(chan, "ascii")
    out = capsys.readouterr().out
    assert "hi" in out  # kept flowing past the bad byte
    assert "*** EOF ***" in out


def test_posix_shell_joins_a_character_split_across_reads(monkeypatch, capsys):
    # incremental decoding: the two halves of a UTF-8 character arriving in
    # separate recv() calls still render as one character
    chan = _Chan([b"\xc3", b"\xa9", b""])

    def fake_select(read, write, err, timeout=None):
        if read:
            return ([read[0]], [], [])
        return ([], list(write), [])

    monkeypatch.setattr(star_tty.select, "select", fake_select)
    star_tty.posix_shell(chan, "UTF-8")
    assert "é" in capsys.readouterr().out


class _Session:
    def __init__(self):
        self.sent = []
        self.pty = None
        self.closed = False
        self.recv_calls = 0

    def get_pty(self, width=None, height=None):
        self.pty = (width, height)

    def invoke_shell(self):
        pass

    def send(self, data):
        self.sent.append(data)

    def recv(self, size):
        self.recv_calls += 1
        return b""

    def recv_ready(self):
        return False  # silent host: nothing buffered

    def close(self):
        self.closed = True


class _Transport(paramiko.Transport):
    """paramiko instance (radssh_tty isinstance-checks) with no socket."""

    def __init__(self, authenticated=True):
        # Transport is a Thread subclass: start no thread, open no socket
        threading.Thread.__init__(self)
        self.authenticated = authenticated
        self.session = _Session()
        self.opened = 0

    def is_authenticated(self):
        return self.authenticated

    def open_session(self):
        self.opened += 1
        return self.session


class _TtyCluster:
    defaults = {"character_encoding": "UTF-8"}
    disabled = set()

    def __init__(self, hosts):
        self.connections = {name: _Transport() for name in hosts}

    def __iter__(self):
        return iter(self.connections)

    def locate(self, name):
        return name if name in self.connections else None


def _patch_terminal(monkeypatch):
    monkeypatch.setattr(star_tty, "terminal_size", lambda: (80, 24))
    monkeypatch.setattr(
        star_tty.sys,
        "stdin",
        type("_In", (), {"fileno": lambda self: 0, "isatty": lambda self: True})(),
    )
    monkeypatch.setattr(star_tty.termios, "tcgetattr", lambda fd: "OLDMODE")
    monkeypatch.setattr(star_tty.termios, "tcsetattr", lambda *a: None)
    monkeypatch.setattr(star_tty.tty, "setraw", lambda fd: None)
    monkeypatch.setattr(star_tty.tty, "setcbreak", lambda fd: None)
    monkeypatch.setattr(star_tty.fcntl, "fcntl", lambda *a: 0)


def test_radssh_tty_sends_rc_commands_then_runs_the_session(monkeypatch, capsys):
    _patch_terminal(monkeypatch)
    monkeypatch.setattr(star_tty.time, "sleep", lambda s: None)
    invoked = {}
    monkeypatch.setattr(
        star_tty, "posix_shell", lambda chan, encoding: invoked.update(chan=chan, enc=encoding)
    )
    star_tty.settings["prompt_delay"] = "0"
    star_tty.settings["rc_file"] = "/etc/rc"
    star_tty.settings["rc_commands"] = ["echo hi"]

    cluster = _TtyCluster(["h1"])
    star_tty.radssh_tty(cluster, None, "*tty")

    session = cluster.connections["h1"].session
    assert session.pty == (80, 24)  # terminal_size feeds get_pty
    # rc lines go out encoded; the final prompt-forcing newline goes out as
    # str - paramiko's Channel.send accepts both, and this asymmetry is the
    # code's, not the test's
    assert session.sent == [b"echo hi\n", "\n"]
    assert session.closed
    assert invoked == {"chan": session, "enc": "UTF-8"}
    assert "# sending commands from /etc/rc" in capsys.readouterr().out


def test_radssh_tty_skips_hosts_it_cannot_use(monkeypatch, capsys):
    _patch_terminal(monkeypatch)
    star_tty.settings["prompt_delay"] = "0"
    cluster = _TtyCluster(["good"])
    cluster.connections["dead"] = _Transport(authenticated=False)

    star_tty.radssh_tty(cluster, None, "*tty", "ghost", "dead")

    out = capsys.readouterr().out
    assert "(not found)" in out and "ghost" in out
    assert "(not authenticated)" in out and "dead" in out
    assert cluster.connections["good"].opened == 0


def test_radssh_tty_skip_and_abort_keystrokes(monkeypatch, capsys):
    _patch_terminal(monkeypatch)
    star_tty.settings["prompt_delay"] = "0.05"
    keys = iter([b"s", b"x"])
    stdin = type(
        "_Keys",
        (),
        {
            "fileno": lambda self: 0,
            "isatty": lambda self: True,
            # no read(): a regression back to sys.stdin.read() must fail
            # here, not quietly satisfy the keystroke sequence
        },
    )()

    def fake_select(read, write, err, timeout=None):
        return (list(read), [], [])

    monkeypatch.setattr(star_tty.select, "select", fake_select)
    monkeypatch.setattr(star_tty.sys, "stdin", stdin)
    # keystrokes arrive as raw bytes through os.read in a real *tty session
    monkeypatch.setattr(star_tty.os, "read", lambda fd, n: next(keys))

    cluster = _TtyCluster(["h1", "h2"])
    star_tty.radssh_tty(cluster, None, "*tty")

    # "s" skips the first host before any session opens; "x" aborts the rest
    assert cluster.connections["h1"].opened == 0
    assert cluster.connections["h2"].opened == 0
    out = capsys.readouterr().out
    assert "Starting TTY session for [h1]" in out


def test_tty_session_closes_when_interrupted(monkeypatch):
    # setcbreak keeps ISIG on, so Ctrl-C raises KeyboardInterrupt - which
    # no except-Exception in the session try catches. session.close() must
    # still run, or the channel leaks until the transport drops.
    _patch_terminal(monkeypatch)
    star_tty.settings["prompt_delay"] = "0"

    def boom(chan, encoding):
        raise KeyboardInterrupt

    monkeypatch.setattr(star_tty, "posix_shell", boom)
    cluster = _TtyCluster(["h1"])
    with pytest.raises(KeyboardInterrupt):
        star_tty.radssh_tty(cluster, None, "*tty")
    assert cluster.connections["h1"].session.closed


def test_tty_skips_a_failed_connection_entry(monkeypatch, capsys):
    # A failed connect parks an Exception in connections; calling
    # .is_authenticated() on it raised AttributeError into the exception
    # printer instead of the clean skip the isinstance guard gives now.
    _patch_terminal(monkeypatch)
    star_tty.settings["prompt_delay"] = "0"
    cluster = _TtyCluster([])
    cluster.connections["bad"] = OSError("failed connect")
    star_tty.radssh_tty(cluster, None, "*tty", "bad")
    out = capsys.readouterr().out
    assert "(not connected)" in out
    assert "Exception occurred" not in out


def test_tty_names_the_back_end_for_a_live_session_without_sftp(monkeypatch, capsys):
    # Purpose: a live mitogen session is connected - "(not connected)"
    # named the wrong condition, the same one *propagate and the path
    # completer used to get wrong.
    _patch_terminal(monkeypatch)
    star_tty.settings["prompt_delay"] = "0"
    cluster = _TtyCluster([])
    cluster.connections["mito.test"] = _LiveSession()

    star_tty.radssh_tty(cluster, None, "*tty", "mito.test")

    out = capsys.readouterr().out
    assert "needs a paramiko session" in out
    assert "(not connected)" not in out


def test_tty_never_enters_raw_mode_before_cbreak(monkeypatch):
    # setraw cleared ISIG and setcbreak works on the current mode: ISIG
    # stayed off, so Ctrl-C during the skip-prompt wait delivered \x03 as
    # a keystroke instead of SIGINT - contradicting the restore comment.
    _patch_terminal(monkeypatch)
    raw_calls = []
    monkeypatch.setattr(star_tty.tty, "setraw", lambda fd: raw_calls.append(fd))
    star_tty.settings["prompt_delay"] = "0"
    monkeypatch.setattr(star_tty, "posix_shell", lambda chan, encoding: None)
    cluster = _TtyCluster(["h1"])
    star_tty.radssh_tty(cluster, None, "*tty")
    assert raw_calls == []


def test_rc_drain_never_blocks_on_a_silent_host(monkeypatch):
    # the old unconditional recv(65536) after the rc commands waited
    # forever on a host whose rc output was silent; recv_ready-gated now
    _patch_terminal(monkeypatch)
    monkeypatch.setattr(star_tty.time, "sleep", lambda s: None)
    star_tty.settings["prompt_delay"] = "0"
    star_tty.settings["rc_file"] = "/etc/rc"
    star_tty.settings["rc_commands"] = ["echo hi"]
    monkeypatch.setattr(star_tty, "posix_shell", lambda chan, encoding: None)
    cluster = _TtyCluster(["h1"])
    star_tty.radssh_tty(cluster, None, "*tty")
    assert cluster.connections["h1"].session.recv_calls == 0
