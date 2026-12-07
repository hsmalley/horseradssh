"""Tests for radssh.setup's curses editor (the TUI face of the module).

The loop reads one key per pass and redraws, so the harness is a scripted
screen: output recorded per line (plus a flat write log for text that gets
overwritten before the next key), keys and getstr answers replayed from
lists, and a snapshot taken before every key so a test can assert what the
operator actually saw at each step. Everything curses needs from a real
terminal is stubbed; the drawing, movement, edit, choose, save, and quit
behavior under test is plain Python.
"""

import curses

import pytest

import radssh.setup as setup


class _Screen:
    """Scripted curses window."""

    def __init__(self, keys=(), answers=(), size=(60, 140)):
        self.keys = list(keys)
        self.answers = list(answers)
        self.size = size
        self.cells = {}  # y -> {x: (text, attr)}
        self.writes = []  # every addnstr, in order (transient lines live here)
        self.snapshots = []  # cells as they were just before each key
        self.cursor = (0, 0)
        self.keypads = []  # keypad() arguments, as the source set them

    # --- recording surface -------------------------------------------------
    def getmaxyx(self):
        return self.size

    def addnstr(self, y, x, text, n, attr=0):
        self.cells.setdefault(y, {})[x] = (text[:n], attr)
        self.writes.append((y, x, text[:n], attr))

    def move(self, y, x):
        self.cursor = (y, x)

    def clrtoeol(self):
        y = self.cursor[0]
        x = self.cursor[1]
        self.cells.setdefault(y, {}).pop(x, None)

    def erase(self):
        self.cells = {}

    def refresh(self):
        pass

    def keypad(self, enable):
        self.keypads.append(enable)

    # --- input -------------------------------------------------------------
    def getch(self):
        self.snapshots.append({y: dict(v) for y, v in self.cells.items()})
        if not self.keys:
            raise AssertionError("screen read more keys than the script has")
        return self.keys.pop(0)

    def getstr(self, y, x, n):
        if not self.answers:
            raise AssertionError("editor asked for input the script does not have")
        return self.answers.pop(0)

    # --- assertions helpers ------------------------------------------------
    def line(self, snapshot, y, x=0):
        return snapshot.get(y, {}).get(x, ("", 0))[0]

    def attr(self, snapshot, y, x=0):
        return snapshot.get(y, {}).get(x, ("", 0))[1]


@pytest.fixture(autouse=True)
def terminalless_curses(monkeypatch):
    """The three curses calls that need an initialized terminal; curs_set
    records its argument so the editor's hide-the-cursor contract shows."""
    curs_set_calls = []
    monkeypatch.setattr(setup.curses, "curs_set", lambda n: curs_set_calls.append(n))
    monkeypatch.setattr(setup.curses, "echo", lambda: None)
    monkeypatch.setattr(setup.curses, "noecho", lambda: None)
    return curs_set_calls


def _state(tmp_path, overrides=None, system=None, defaults=None):
    return setup._TuiState(
        path=tmp_path / "user.settings",
        overrides=dict(overrides or {}),
        system=dict(system or {}),
        defaults=dict(defaults or {}),
    )


def _rows(state):
    return setup.build_rows(state.overrides, state.system, state.defaults)


def _index_of(rows, key):
    return next(i for i, row in enumerate(rows) if row.key == key)


def test_tui_draws_the_header_the_rows_and_the_footer(tmp_path, terminalless_curses):
    # the first schema row carries a user override, so its marker is '*'
    first_key = _rows(_state(tmp_path))[0].key
    state = _state(tmp_path, overrides={first_key: "v"})
    rows = _rows(state)
    screen = _Screen(keys=[ord("q")])
    setup._tui(screen, state)
    (shot,) = screen.snapshots
    assert screen.line(shot, 0) == f" RadSSH settings - {state.path} "
    assert screen.attr(shot, 0) == curses.A_REVERSE
    banner = screen.line(shot, 1)
    assert "arrows/j/k move" in banner and "* your file" in banner
    # cursor row 0: marker, key padded to the half-width column, value shown
    shown = rows[0].value or ("(unset)" if rows[0].source == "unset" else "(empty)")
    assert screen.line(shot, 2) == f" * {rows[0].key:<32} {shown}"
    assert screen.attr(shot, 2) == curses.A_REVERSE
    h = screen.size[0]
    assert screen.line(shot, h - 3) == f" {rows[0].spec.help}"
    assert screen.line(shot, h - 2) == " value in force: user file   default: (unset)"
    # clean state: no status line, no unsaved-changes nag
    assert screen.line(shot, h - 1) == ""
    # the cursor is hidden while the editor draws, keypad mode on
    assert terminalless_curses == [0]
    assert screen.keypads == [True]


def test_tui_marks_a_system_sourced_row_and_warns_about_editing_it(tmp_path):
    key = next(iter(setup.config.settings_schema))
    state = _state(tmp_path, system={key: "sv"})
    screen = _Screen(keys=[ord("q")])
    setup._tui(screen, state)
    shot = screen.snapshots[0]
    assert screen.line(shot, 2).startswith(f" % {key} ")
    assert "value in force: system file" in screen.line(shot, screen.size[0] - 2)
    assert f"editing writes an override past {setup.config.system_settings_file}" in screen.line(
        shot, screen.size[0] - 2
    )


def test_tui_moves_and_clamps_the_cursor(tmp_path):
    state = _state(tmp_path)
    rows = _rows(state)
    last = len(rows) - 1
    screen = _Screen(
        keys=[
            ord("j"),
            curses.KEY_DOWN,
            curses.KEY_UP,
            ord("k"),
            curses.KEY_HOME,
            curses.KEY_UP,  # clamped at the top
            curses.KEY_END,
            curses.KEY_DOWN,  # clamped at the bottom
            curses.KEY_NPAGE,
            curses.KEY_PPAGE,
            ord("q"),
        ]
    )
    setup._tui(screen, state)
    shots = screen.snapshots
    h = screen.size[0]
    view = h - 4

    def cursor_at(i):
        # the cursor row is the A_REVERSE row inside the rows region
        return [pos for pos in range(view) if screen.attr(shots[i], 2 + pos) == curses.A_REVERSE]

    assert cursor_at(0) == [0]
    assert cursor_at(1) == [1]  # j
    assert cursor_at(2) == [2]  # KEY_DOWN
    assert cursor_at(3) == [1]  # KEY_UP
    assert cursor_at(4) == [0]  # k
    assert cursor_at(5) == [0]
    assert cursor_at(6) == [0]  # KEY_UP at the top stays put
    assert cursor_at(7) == [last]  # KEY_END
    assert cursor_at(8) == [last]  # KEY_DOWN at the bottom stays put
    assert cursor_at(9) == [last]  # page down cannot pass the last row either
    assert cursor_at(10) == [0]  # page up back to the top


def test_edit_validates_then_stores_the_value(tmp_path):
    state = _state(tmp_path)
    rows = _rows(state)
    key = "max_threads"
    state.cursor = _index_of(rows, key)
    screen = _Screen(keys=[10, ord("q"), ord("q")], answers=[b"abc", b"7"])
    setup._tui(screen, state)
    assert state.overrides == {"max_threads": "7"}
    # the complaint was drawn above the prompt before the retry - row,
    # column, and bold attribute included
    complaint = f" editing {key}: max_threads must be a whole number, not 'abc'"
    h = screen.size[0]
    assert [e for e in screen.writes if e[2].startswith(f" editing {key}:")] == [
        (h - 2, 0, complaint, curses.A_BOLD)
    ]
    # footer after the store: _store's confirmation, then the armed quit
    assert screen.line(screen.snapshots[1], h - 1) == "max_threads = 7"
    assert "Unsaved changes: press q again to discard" in screen.line(screen.snapshots[2], h - 1)
    assert not (tmp_path / "user.settings").exists(), "nothing saves without 's'"


def test_edit_cancels_on_empty_input(tmp_path):
    state = _state(tmp_path, overrides={"max_threads": "7"})
    rows = _rows(state)
    state.cursor = _index_of(rows, "max_threads")
    screen = _Screen(keys=[10, ord("q")], answers=[b""])
    setup._tui(screen, state)
    assert state.overrides == {"max_threads": "7"}, "cancel must not touch the override"
    assert screen.line(screen.snapshots[1], screen.size[0] - 1) == "Edit cancelled"


def test_pick_moves_through_the_options_and_stores_the_choice(tmp_path):
    state = _state(tmp_path)
    rows = _rows(state)
    bool_row = next(row for row in rows if row.spec.kind == "bool")
    options = setup.options_for(bool_row)
    state.cursor = _index_of(rows, bool_row.key)
    screen = _Screen(keys=[10, curses.KEY_RIGHT, 10, ord("q"), ord("q")])
    setup._tui(screen, state)
    h = screen.size[0]
    assert screen.line(screen.snapshots[1], h - 1) == (
        f" {bool_row.key} = [{options[0]}]   left/right choose, Enter accept, Esc cancel"
    )
    assert screen.line(screen.snapshots[2], h - 1) == (
        f" {bool_row.key} = [{options[1]}]   left/right choose, Enter accept, Esc cancel"
    )
    assert state.overrides == {bool_row.key: options[1]}


def test_pick_escape_cancels_without_storing(tmp_path):
    state = _state(tmp_path)
    rows = _rows(state)
    bool_row = next(row for row in rows if row.spec.kind == "bool")
    state.cursor = _index_of(rows, bool_row.key)
    screen = _Screen(keys=[10, 27, ord("q")])
    setup._tui(screen, state)
    assert state.overrides == {}
    assert screen.line(screen.snapshots[2], screen.size[0] - 1) == "Selection cancelled"


def test_pick_opens_on_the_value_in_force(tmp_path):
    # An option already set in the defaults starts selected, not at the top
    # of the list: picking from the wrong index stores the wrong value
    state = _state(tmp_path)
    rows = _rows(state)
    bool_row = next(row for row in rows if row.spec.kind == "bool")
    options = setup.options_for(bool_row)
    state.defaults = {bool_row.key: options[-1]}
    state.cursor = _index_of(rows, bool_row.key)
    screen = _Screen(keys=[10, 27, ord("q")])
    setup._tui(screen, state)
    h = screen.size[0]
    assert f"{bool_row.key} = [{options[-1]}]" in screen.line(screen.snapshots[1], h - 1)


def test_tui_draws_at_the_smallest_supported_size(tmp_path):
    # 8x40 is the documented floor: h < 8 or w < 40 refuses, equality draws
    state = _state(tmp_path)
    screen = _Screen(keys=[ord("q")], size=(8, 40))
    setup._tui(screen, state)
    assert screen.line(screen.snapshots[0], 0).startswith(" RadSSH settings - ")


def test_r_removes_an_override_then_says_there_is_none(tmp_path):
    state = _state(tmp_path, overrides={"max_threads": "7"})
    rows = _rows(state)
    state.cursor = _index_of(rows, "max_threads")
    screen = _Screen(keys=[ord("r"), ord("r"), ord("q"), ord("q")])
    setup._tui(screen, state)
    h = screen.size[0]
    assert state.overrides == {}, "r must drop the override, not just the display"
    assert screen.line(screen.snapshots[1], h - 1) == " max_threads override removed"
    assert screen.line(screen.snapshots[2], h - 1) == " max_threads has no override to remove"
    # dropping an override is itself an unsaved edit: quitting still arms
    assert "Unsaved changes: press q again to discard" in screen.line(screen.snapshots[3], h - 1)


def test_tui_clamps_an_out_of_range_cursor_and_scrolls_to_it(tmp_path):
    # A cursor past the end clamps to the last row, the viewport scrolls to
    # show it, and scrolling back up follows the cursor out again
    state = _state(tmp_path)
    state.cursor = 999
    rows = _rows(state)
    last = len(rows) - 1
    screen = _Screen(keys=[curses.KEY_UP] * 9 + [ord("q")], size=(12, 140))
    setup._tui(screen, state)
    assert (state.cursor, state.top) == (last - 9, last - 9)
    shot = screen.snapshots[-1]
    assert rows[state.top].key in screen.line(shot, 2)
    assert screen.attr(shot, 2) == curses.A_REVERSE


def test_pick_left_wraps_to_the_last_option(tmp_path):
    state = _state(tmp_path)
    rows = _rows(state)
    bool_row = next(row for row in rows if row.spec.kind == "bool")
    options = setup.options_for(bool_row)
    state.cursor = _index_of(rows, bool_row.key)
    screen = _Screen(keys=[10, curses.KEY_LEFT, 10, ord("q"), ord("q")])
    setup._tui(screen, state)
    h = screen.size[0]
    assert f"{bool_row.key} = [{options[-1]}]" in screen.line(screen.snapshots[2], h - 1)
    assert state.overrides == {bool_row.key: options[-1]}


def test_pick_custom_value_falls_through_to_typing(tmp_path):
    # The sentinel option hands the row to the line editor, so a plugin's
    # module.function formatter can be typed instead of guessed
    state = _state(tmp_path)
    rows = _rows(state)
    console_row = next(row for row in rows if row.key == "shell.console")
    options = setup.options_for(console_row)
    state.cursor = _index_of(rows, "shell.console")
    screen = _Screen(
        keys=[10] + [curses.KEY_RIGHT] * (len(options) - 1) + [10, ord("q"), ord("q")],
        answers=[b"plugin.mycolor"],
    )
    setup._tui(screen, state)
    assert options[-1] == setup._CUSTOM_VALUE
    assert state.overrides == {"shell.console": "plugin.mycolor"}
    assert any(
        t == " editing shell.console (empty input cancels)" for (_y, _x, t, _a) in screen.writes
    )


def test_s_saves_the_file_and_the_status_names_it(tmp_path):
    state = _state(tmp_path)
    state.overrides["max_threads"] = "7"  # dirty, as an edit would leave it
    screen = _Screen(keys=[ord("s"), ord("q")])
    setup._tui(screen, state)
    target = tmp_path / "user.settings"
    assert target.read_text() == setup.render({"max_threads": "7"})
    # before the save: the unsaved-changes nag in the footer
    assert "unsaved changes - s saves, q quits" in screen.line(
        screen.snapshots[0], screen.size[0] - 1
    )
    assert screen.line(screen.snapshots[1], screen.size[0] - 1) == (
        f" Wrote 1 setting(s) to {target}"
    )
    assert not state.dirty


def test_q_quit_needs_confirming_while_unsaved(tmp_path):
    state = _state(tmp_path)
    state.overrides["max_threads"] = "7"
    screen = _Screen(keys=[ord("q"), ord("q")])
    setup._tui(screen, state)
    h = screen.size[0]
    assert "Unsaved changes: press q again to discard, or s to save" in screen.line(
        screen.snapshots[1], h - 1
    )
    assert state.overrides == {"max_threads": "7"}, "quitting this way discards nothing on disk"
    assert not (tmp_path / "user.settings").exists()


def test_run_tui_drives_the_editor_through_the_wrapper(tmp_path, monkeypatch):
    screen = _Screen(keys=[ord("q")])

    def wrapper(fn, state):
        # the editor is handed the file it will save, as given
        assert state.path == tmp_path / "user.settings"
        return fn(screen, state)

    monkeypatch.setattr(setup.curses, "wrapper", wrapper)
    assert setup.run_tui(tmp_path / "user.settings", {}, {}, {}) == 0


def test_run_tui_reports_a_terminal_that_is_too_small(tmp_path, monkeypatch, capsys):
    screen = _Screen(keys=[], size=(6, 30))

    def wrapper(fn, state):
        return fn(screen, state)

    monkeypatch.setattr(setup.curses, "wrapper", wrapper)
    assert setup.run_tui(tmp_path / "user.settings", {}, {}, {}) == 2
    assert capsys.readouterr().err == (
        "python -m radssh.setup: cannot open the editor: terminal too small (need at least 40x8)\n"
    )


def test_run_tui_exits_quietly_on_ctrl_c(tmp_path, monkeypatch):
    def wrapper(fn, state):
        raise KeyboardInterrupt

    monkeypatch.setattr(setup.curses, "wrapper", wrapper)
    assert setup.run_tui(tmp_path / "user.settings", {}, {}, {}) == 130


def test_main_with_no_flags_opens_the_editor(tmp_path, monkeypatch):
    # No mode flag and two ttys: main hands the file, the loaded overrides,
    # and the defaults straight to the editor
    class _Tty:
        encoding = "utf-8"

        def isatty(self):
            return True

    monkeypatch.setattr(setup.sys, "stdin", _Tty())
    monkeypatch.setattr(setup.sys, "stdout", _Tty())
    monkeypatch.setattr(setup, "user_config_path", lambda: tmp_path / "user.settings")
    monkeypatch.setattr(setup, "read_overrides", lambda path: {"loglevel": "DEBUG"})
    calls = []
    monkeypatch.setattr(setup, "run_tui", lambda *a: calls.append(a) or 0)
    assert setup.main([]) == 0
    path, overrides, system, defaults = calls[0]
    assert path == tmp_path / "user.settings"
    assert overrides == {"loglevel": "DEBUG"}
    assert defaults["max_threads"]  # the schema defaults came along
