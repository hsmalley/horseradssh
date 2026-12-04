#
# Copyright (c) 2014, 2016, 2018, 2020 LexisNexis Risk Data Management Inc.
#
# This file is part of the RadSSH software package.
#
# RadSSH is free software, released under the Revised BSD License.
# You are permitted to use, modify, and redistribute this software
# according to the Revised BSD License, a copy of which should be
# included with the distribution as file LICENSE.txt
#

"""Command line module to create and edit the RadSSH user settings file.

Two faces, one model:

 - No options: a curses editor over the settings schema, showing every
   key, your current override (or the value in force without one), and
   what the key means. Saves a minimal keyword=value file.
 - Scripted flags (--list/--get/--set/--unset/--check/--dump): the same
   reads and writes without a terminal, for scripts and for checking
   a file a session will read.

The file it edits holds only overrides - anything unset keeps its
built-in default, and the system file /etc/radssh_config still applies
underneath. Every save backs the previous file up beside it first and
writes 0600: the file names plugin directories that load as code.
"""

import argparse
import curses
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import config

# Comment block written atop every file this module produces.
_HEADER = """\
# RadSSH user settings - keyword=value lines; # starts a comment.
# Only your overrides live here; anything unset keeps its built-in default.
# Write/edit it with python -m radssh.setup; the annotated template is
# python -m radssh.config; every setting is described in
# docs/reference/config-settings.md.
"""

_SOURCE_LABELS = {
    "user": "user file",
    "system": "system file",
    "default": "default",
    "unset": "unset",
}

# Formatter functions the shipped formatters plugin provides for
# shell.console (docs/reference/config-settings.md), offered so the
# 256-color modes are pickable instead of typed blind. The last option
# is a sentinel: it opens free-text entry for a custom plugin formatter.
_FORMATTER_OPTIONS = ("formatters.ansi256", "formatters.ansi256_rj", "formatters.ip_colorizer")
_CUSTOM_VALUE = "(type a value)"


@dataclass(frozen=True)
class Row:
    """One editable line: the key, the value in force, where it came from,
    and its schema entry (None for a key only the file knows)."""

    key: str
    value: str
    source: str  # "user" | "system" | "default" | "unset"
    spec: config.SettingSpec | None


def user_config_path() -> Path | None:
    """Resolved user settings path, or None when an administrator
    disabled user settings with a blank user.settings."""
    target = config.load_settings().get("user.settings", "")
    if not target:
        return None
    return Path(os.path.expanduser(target))


def read_overrides(path: Path) -> dict[str, str]:
    """The user file as a dict: comments vanish, invalid lines warn and
    drop (load_settings_file's contract), keys the schema doesn't know
    are kept verbatim - they may belong to a plugin."""
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        return config.load_settings_file(f)


def read_system_settings() -> dict[str, str]:
    """Settings from the system file, for provenance display only."""
    system = Path(config.system_settings_file)
    if not system.exists():
        return {}
    try:
        with open(system, encoding="utf-8") as f:
            return config.load_settings_file(f)
    except OSError:
        return {}


def build_rows(
    overrides: dict[str, str], system: dict[str, str], defaults: dict[str, str]
) -> list[Row]:
    """Editor rows: schema keys in template order, then any extra keys
    the file carries. Precedence matches the shell - your file beats the
    system file, which beats the built-in default."""
    rows: list[Row] = []
    for key, spec in config.settings_schema.items():
        if key in overrides:
            rows.append(Row(key, overrides[key], "user", spec))
        elif key in system:
            rows.append(Row(key, system[key], "system", spec))
        elif key in defaults:
            rows.append(Row(key, defaults[key], "default", spec))
        else:
            rows.append(Row(key, "", "unset", spec))
    for key, value in overrides.items():
        if key not in config.settings_schema:
            rows.append(Row(key, value, "user", None))
    return rows


def options_for(row: Row) -> list[str]:
    """Pickable values for a constrained key; [] means free-text entry.

    bool settings offer on/off, choice settings their closed list, and
    shell.console additionally the formatters plugin's functions plus a
    sentinel that falls through to typing - the dotted module.function
    form stays open for custom plugin formatters.
    """
    spec = row.spec
    if spec is None:
        return []
    if spec.kind == "bool":
        return ["on", "off"]
    if spec.kind == "choice":
        options = list(spec.choices)
        if row.key == "shell.console":
            options.extend(_FORMATTER_OPTIONS)
            options.append(_CUSTOM_VALUE)
        return options
    return []


def render(overrides: dict[str, str]) -> str:
    """The file contents: header, then only the overrides, sorted, so a
    saved file diffs cleanly against a future release's defaults."""
    lines = [_HEADER]
    lines.extend(f"{key}={overrides[key]}" for key in sorted(overrides))
    return "\n".join(lines) + "\n"


def save(path: Path, overrides: dict[str, str]) -> Path | None:
    """Write the minimal file; return the backup path when one was made.

    The previous file is copied to <name>.bak first (replacing any older
    .bak), so a mistake here costs one save, not the file. Mode 0600:
    the file names plugin directories that load as code, and unlike the
    auth file it carries no permission check of its own.
    """
    backup: Path | None = None
    if path.exists():
        backup = path.with_name(path.name + ".bak")
        shutil.copy2(path, backup)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = render(overrides)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    path.chmod(0o600)
    return backup


def _save_message(path: Path, overrides: dict[str, str], backup: Path | None) -> str:
    message = f"Wrote {len(overrides)} setting(s) to {path}"
    if backup:
        message += f" (previous file: {backup})"
    return message


def _apply(path: Path, overrides: dict[str, str], sets: list[str], unsets: list[str]) -> int:
    """--set/--unset: validate everything first, then one backup and one
    write - a rejected key must leave the file untouched."""
    updates: dict[str, str] = {}
    errors: list[str] = []
    for assignment in sets:
        key, separator, value = assignment.partition("=")
        key = key.strip()
        if not separator or not key:
            errors.append(f"--set expects KEY=VALUE, got {assignment!r}")
            continue
        problem = config.validate_setting(key, value)
        if problem:
            errors.append(problem)
            continue
        updates[key] = value
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        print("Nothing was written.", file=sys.stderr)
        return 2
    working = dict(overrides)
    for key in (item.strip() for item in unsets):
        if key in working:
            del working[key]
        else:
            print(f"--unset {key}: not set in {path} (no change)")
    working.update(updates)
    backup = save(path, working)
    print(_save_message(path, working, backup))
    return 0


def _list(overrides: dict[str, str], system: dict[str, str], defaults: dict[str, str]) -> int:
    rows = build_rows(overrides, system, defaults)
    key_width = max(len(row.key) for row in rows)
    for row in rows:
        value = row.value or ("(unset)" if row.source == "unset" else "(empty)")
        print(f"{row.key:<{key_width}}  {value}  [{_SOURCE_LABELS[row.source]}]")
    return 0


def _get(
    key: str, overrides: dict[str, str], system: dict[str, str], defaults: dict[str, str]
) -> int:
    rows = {row.key: row for row in build_rows(overrides, system, defaults)}
    row = rows.get(key)
    if row is None:
        if key.startswith("plugin."):
            # A plugin namespace the editor knows nothing about: unset here
            print("")
            return 0
        print(f"error: {config.validate_setting(key, '')}", file=sys.stderr)
        return 1
    print(row.value)
    return 0


def _check(path: Path, overrides: dict[str, str]) -> int:
    """Validate the file. Invalid values and obsolete keys fail (the
    session would silently ignore your intent); a key RadSSH doesn't
    know is only a note - plugins read plugin.* keys themselves, and a
    warning matches what the shell already does at startup."""
    if not path.exists():
        print(f"no user settings file at {path} (nothing to check)")
        return 0
    failures = 0
    for key, value in overrides.items():
        problem = config.validate_setting(key, value)
        if problem is None:
            continue
        if key not in config.settings_schema and key not in config.obsoleted:
            print(f"note: {problem} - kept in the file, but not a RadSSH setting")
        else:
            print(f"error: {problem}")
            failures += 1
    if failures:
        print(f"{failures} problem(s) in {path}")
        return 1
    print(f"OK: {path} ({len(overrides)} setting(s))")
    return 0


@dataclass
class _TuiState:
    """Mutable editor state handed to the curses loop; every decision
    it makes is a plain dict operation on overrides."""

    path: Path
    overrides: dict[str, str]
    system: dict[str, str]
    defaults: dict[str, str]
    snapshot: dict[str, str] = field(init=False)
    cursor: int = 0
    top: int = 0
    status: str = ""
    quit_armed: bool = False

    def __post_init__(self) -> None:
        self.snapshot = dict(self.overrides)

    @property
    def dirty(self) -> bool:
        return self.overrides != self.snapshot


def _store(state: _TuiState, row: Row, value: str) -> None:
    """Record an accepted value with minimal-file discipline: a value
    equal to what would be in force anyway (system file or default)
    drops any override instead of storing a redundant line."""
    base = state.system.get(row.key, state.defaults.get(row.key, ""))
    if value == base:
        state.overrides.pop(row.key, None)
        state.status = f"{row.key} = {value} (no override needed)"
    else:
        state.overrides[row.key] = value
        state.status = f"{row.key} = {value}"


def _edit(stdscr: curses.window, row: Row, state: _TuiState) -> None:
    """Line-edit one value on the bottom two rows. The context and any
    validation complaint sit on the row above the input, so an error is
    still visible when the prompt reappears. Empty input cancels; an
    empty value is still reachable through --set key=."""
    h, w = stdscr.getmaxyx()
    problem = ""
    while True:
        info = (
            f" editing {row.key}: {problem}"
            if problem
            else f" editing {row.key} (empty input cancels)"
        )
        stdscr.addnstr(h - 2, 0, info, w - 1, curses.A_BOLD)
        stdscr.move(h - 1, 0)
        stdscr.clrtoeol()
        stdscr.addnstr(h - 1, 0, " >", w - 1)
        curses.echo()
        curses.curs_set(1)
        try:
            data = stdscr.getstr(h - 1, 3, min(512, w - 4))
        finally:
            curses.noecho()
            curses.curs_set(0)
        value = data.decode("utf-8", errors="replace")
        if not value:
            state.status = "Edit cancelled"
            return
        if row.spec is not None:
            complaint = config.validate_setting(row.key, value)
            if complaint:
                problem = complaint
                continue
        _store(state, row, value)
        return


def _pick(stdscr: curses.window, row: Row, state: _TuiState) -> None:
    """Option chooser for on/off and choice keys: the full list is shown
    across the two lines above the prompt while left/right move the
    selection, so a value like formatters.ansi256 is found, not guessed."""
    h, w = stdscr.getmaxyx()
    options = options_for(row)
    index = options.index(row.value) if row.value in options else 0
    width = max(1, w - 1)
    while True:
        listing = "options: " + "  ".join(options)
        segments = [listing[i : i + width] for i in range(0, len(listing), width)] or [""]
        if len(segments) > 2:  # only two lines are free above the prompt
            segments = segments[:2]
            segments[1] = segments[1][:-1] + "..."
        for offset in range(2):
            stdscr.move(h - 3 + offset, 0)
            stdscr.clrtoeol()
            if offset < len(segments):
                stdscr.addnstr(h - 3 + offset, 0, segments[offset], w - 1, curses.A_DIM)
        stdscr.move(h - 1, 0)
        stdscr.clrtoeol()
        stdscr.addnstr(
            h - 1,
            0,
            f" {row.key} = [{options[index]}]   left/right choose, Enter accept, Esc cancel",
            w - 1,
            curses.A_BOLD,
        )
        stdscr.refresh()
        key = stdscr.getch()
        if key == 27:
            state.status = "Selection cancelled"
            return
        if key in (curses.KEY_LEFT, ord("h")):
            index = (index - 1) % len(options)
        elif key in (curses.KEY_RIGHT, ord("l"), 9):  # right/l/Tab
            index = (index + 1) % len(options)
        elif key in (10, 13, curses.KEY_ENTER):
            chosen = options[index]
            if chosen == _CUSTOM_VALUE:
                _edit(stdscr, row, state)
                return
            _store(state, row, chosen)
            return


def _tui(stdscr: curses.window, state: _TuiState) -> None:
    """The curses loop: draw, read one key, mutate state, repeat. Rows are
    rebuilt from the dicts on every pass, so nothing can desync between
    the model and the screen."""
    curses.curs_set(0)
    stdscr.keypad(True)
    h, w = stdscr.getmaxyx()
    if h < 8 or w < 40:
        raise curses.error("terminal too small (need at least 40x8)")
    view = h - 4  # rows region between the two header lines and three footer lines

    def draw(rows: list[Row]) -> None:
        if state.cursor >= len(rows):
            state.cursor = max(0, len(rows) - 1)
        if state.cursor < state.top:
            state.top = state.cursor
        if state.cursor >= state.top + view:
            state.top = state.cursor - view + 1
        stdscr.erase()
        stdscr.addnstr(0, 0, f" RadSSH settings - {state.path} ", w - 1, curses.A_REVERSE)
        stdscr.addnstr(
            1,
            0,
            " arrows/j/k move  enter edit/choose  r reset  s save  q quit"
            "     * your file   % system file   ( ) default",
            w - 1,
        )
        for position, index in enumerate(range(state.top, min(len(rows), state.top + view))):
            row = rows[index]
            marker = {"user": "*", "system": "%", "default": " ", "unset": " "}[row.source]
            shown = row.value or ("(unset)" if row.source == "unset" else "(empty)")
            key_width = min(32, max(16, w // 2))
            label = f" {marker} {row.key:<{key_width}} {shown}"
            attribute = curses.A_REVERSE if index == state.cursor else curses.A_NORMAL
            stdscr.addnstr(2 + position, 0, label, w - 1, attribute)
        row = rows[state.cursor]
        help_text = row.spec.help if row.spec else "not a RadSSH setting - kept as-is in your file"
        default = state.defaults.get(row.key)
        meta = f"value in force: {_SOURCE_LABELS[row.source]}   default: {default or '(unset)'}"
        if row.source == "system":
            meta += f"   (editing writes an override past {config.system_settings_file})"
        stdscr.addnstr(h - 3, 0, f" {help_text}", w - 1, curses.A_DIM)
        stdscr.addnstr(h - 2, 0, f" {meta}", w - 1, curses.A_DIM)
        bottom = state.status or (
            " unsaved changes - s saves, q quits (press q twice to discard)" if state.dirty else ""
        )
        stdscr.addnstr(h - 1, 0, bottom, w - 1)
        stdscr.refresh()

    while True:
        rows = build_rows(state.overrides, state.system, state.defaults)
        draw(rows)
        key = stdscr.getch()
        state.status = ""
        if key == ord("q"):
            # Only q quits. ESC is deliberately not bound here: a terminal
            # whose arrow keys decode as bare ESC would otherwise be one
            # arrow press away from exiting the editor.
            if state.dirty and not state.quit_armed:
                state.quit_armed = True
                state.status = " Unsaved changes: press q again to discard, or s to save"
                continue
            return
        state.quit_armed = False
        if key in (curses.KEY_UP, ord("k")):
            state.cursor = max(0, state.cursor - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            state.cursor = min(len(rows) - 1, state.cursor + 1)
        elif key == curses.KEY_PPAGE:
            state.cursor = max(0, state.cursor - view)
        elif key == curses.KEY_NPAGE:
            state.cursor = min(len(rows) - 1, state.cursor + view)
        elif key == curses.KEY_HOME:
            state.cursor = 0
        elif key == curses.KEY_END:
            state.cursor = len(rows) - 1
        elif key in (10, 13, curses.KEY_ENTER):
            row = rows[state.cursor]
            if options_for(row):
                _pick(stdscr, row, state)
            else:
                _edit(stdscr, row, state)
        elif key == ord("r"):
            row = rows[state.cursor]
            if row.key in state.overrides:
                del state.overrides[row.key]
                state.status = f" {row.key} override removed"
            else:
                state.status = f" {row.key} has no override to remove"
        elif key == ord("s"):
            backup = save(state.path, state.overrides)
            state.snapshot = dict(state.overrides)
            state.status = " " + _save_message(state.path, state.overrides, backup)


def run_tui(
    path: Path, overrides: dict[str, str], system: dict[str, str], defaults: dict[str, str]
) -> int:
    """Enter the curses editor; a terminal too small to draw it is a
    usage error, not a traceback."""
    state = _TuiState(path=path, overrides=overrides, system=system, defaults=defaults)
    try:
        curses.wrapper(_tui, state)
    except curses.error as exc:
        print(f"python -m radssh.setup: cannot open the editor: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        # Ctrl-C aborts without saving - the terminal is already restored
        # by curses.wrapper's finally; exit quietly like an editor would
        return 130
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m radssh.setup",
        description=(
            "Create and edit the RadSSH user settings file. With no options, "
            "opens an interactive editor on the terminal."
        ),
        epilog=(
            "The file stores only your overrides; unset keys keep their "
            "built-in default. Annotated template: python -m radssh.config."
        ),
    )
    parser.add_argument(
        "--list", action="store_true", help="list every setting, its value, and its source"
    )
    parser.add_argument("--get", metavar="KEY", help="print the value in force for one setting")
    parser.add_argument(
        "--set",
        metavar="KEY=VALUE",
        action="append",
        default=[],
        help="set an override (repeatable)",
    )
    parser.add_argument(
        "--unset",
        metavar="KEY",
        help="remove one override (repeatable)",
        action="append",
        default=[],
    )
    parser.add_argument(
        "--check", action="store_true", help="validate the user settings file and exit"
    )
    parser.add_argument(
        "--dump", action="store_true", help="print the file as this tool would write it"
    )
    args = parser.parse_args(argv)

    reading = [args.list, args.get is not None, args.check, args.dump]
    writing = bool(args.set or args.unset)
    if sum(bool(mode) for mode in reading) + int(writing) > 1:
        print(
            "error: choose one of --list, --get, --check, --dump, or "
            "--set/--unset in any combination",
            file=sys.stderr,
        )
        return 2

    path = user_config_path()
    if path is None:
        print(
            "error: user settings are disabled (user.settings is blank in "
            f"{config.system_settings_file})",
            file=sys.stderr,
        )
        return 2
    overrides = read_overrides(path)
    defaults = config.load_default_settings()
    system = read_system_settings()

    if writing:
        return _apply(path, overrides, args.set, args.unset)
    if args.list:
        return _list(overrides, system, defaults)
    if args.get is not None:
        return _get(args.get, overrides, system, defaults)
    if args.check:
        return _check(path, overrides)
    if args.dump:
        print(render(overrides), end="")
        return 0
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print(
            "python -m radssh.setup: the editor needs a terminal; use "
            "--list, --get KEY, --set KEY=VALUE, --unset KEY, --check, or "
            "--dump instead",
            file=sys.stderr,
        )
        return 2
    return run_tui(path, overrides, system, defaults)


if __name__ == "__main__":
    sys.exit(main())
