"""Pins ``horseradssh <tool>`` to ``python -m radssh.<tool>`` (radssh.cli).

Oracles: docs/reference/cli-modules.md names the seven CLI modules
(_Claims_); the config equivalence compares against the module's own
output (_History_: what ``python -m radssh.config`` has always printed).
"""

import sys

import pytest

import radssh.cli
import radssh.config
import radssh.shell


def test_tool_words_cover_the_documented_cli_modules() -> None:
    # Claims: docs/reference/cli-modules.md - seven modules as
    # python -m radssh.<module>; `info` stands for `python -m radssh`.
    assert set(radssh.cli.TOOLS) == {
        "info",
        "shell",
        "config",
        "setup",
        "pkcs",
        "authmgr",
        "plugins",
    }
    assert radssh.cli.TOOLS["info"] == "radssh.__main__"


def test_config_tool_prints_exactly_what_the_module_prints(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # History: `horseradssh config` must equal `python -m radssh.config`.
    # The argv registration also restores sys.argv afterwards - the
    # dispatcher sets it and, as an entry point, never puts it back.
    monkeypatch.setattr(sys, "argv", ["horseradssh"])
    radssh.cli.main(["horseradssh", "config"])
    via_cli = capsys.readouterr().out
    radssh.config.main()
    assert via_cli == capsys.readouterr().out
    assert via_cli.strip(), "config tool printed nothing"


@pytest.mark.parametrize(
    "argv",
    [
        ["horseradssh"],
        ["horseradssh", "web01"],
        ["horseradssh", "--loglevel=INFO"],
    ],
)
def test_unrecognized_first_word_starts_the_shell(
    argv: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Purpose: anything that is not a tool word is the shell's own
    # command line, untouched - a host named web01 is a host.
    calls: list[list[str]] = []
    monkeypatch.setattr(radssh.shell, "radssh_shell_main", lambda: calls.append(sys.argv[:]))
    monkeypatch.setattr(sys, "argv", list(argv))
    radssh.cli.main(argv)
    assert calls == [argv]


def test_main_defaults_to_sys_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    # The entry point is called with no argument and must read sys.argv.
    calls: list[list[str]] = []
    monkeypatch.setattr(radssh.shell, "radssh_shell_main", lambda: calls.append(sys.argv[:]))
    monkeypatch.setattr(sys, "argv", ["horseradssh", "web01"])
    radssh.cli.main()
    assert calls == [["horseradssh", "web01"]]
