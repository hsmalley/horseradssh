"""Safeguard ordering: forbidden/restricted match the line as typed.

The listener rewrite (`reboot` -> `cd /var && reboot`) must not make
initial_command "cd" and let both lists slide past. These tests drive the
real shell() loop with a scripted stdin
and *cd's listener active, and pin that the bypass is closed, that the
rewrite still reaches dispatch, and that *cd's prefix does not hide sudo
from prepare_sudo (-S + stdin password).
"""

import pytest

import radssh.plugins.star_cd as star_cd_plugin
import radssh.shell
from radssh import config
from radssh.console import RadSSHConsole, monochrome
from radssh.ssh import Cluster


def _run_shell(monkeypatch, lines, *, forbidden="", restricted="", playback=None):
    defaults = config.load_default_settings()
    defaults["commands.forbidden"] = forbidden
    defaults["commands.restricted"] = restricted
    defaults["show_altered_commands"] = "off"
    # curr_dir != "~" is what makes the listener rewrite every line
    monkeypatch.setitem(star_cd_plugin.settings, "curr_dir", "/var")
    monkeypatch.setattr(radssh.shell, "command_listeners", [star_cd_plugin.command_listener])

    scripted = iter(lines)

    def fake_input(prompt=""):
        try:
            return next(scripted)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr("builtins.input", fake_input)
    cluster = Cluster(
        [],
        console=RadSSHConsole(formatter=monochrome),
        defaults={"ssh_config": "", "output_mode": "stream"},
    )
    run_calls = []
    monkeypatch.setattr(
        cluster,
        "run_command",
        lambda cmd, initial_input=None: run_calls.append((cmd, initial_input)) or {},
    )
    radssh.shell.shell(cluster, logdir=None, playbackfile=playback, defaults=defaults)
    return run_calls


def test_restricted_command_still_prompts_after_star_cd_rewrite(monkeypatch, capsys):
    run_calls = _run_shell(monkeypatch, ["reboot", ""], restricted="reboot")
    out = capsys.readouterr().out
    assert 'STOP! "reboot" is listed as a restricted command' in out
    assert run_calls == []  # declined at the prompt: nothing dispatched


def test_forbidden_command_blocks_after_star_cd_rewrite(monkeypatch, capsys):
    run_calls = _run_shell(monkeypatch, ["vi /etc/hosts"], forbidden="vi")
    out = capsys.readouterr().out
    assert "You really don't want to run vi" in out
    assert run_calls == []


def test_sudo_relative_restriction_matches_the_typed_line(monkeypatch, capsys):
    # sudo reboot: the safeguard resolves args[1] ("reboot"), and the *cd
    # prefix must not bury it either
    run_calls = _run_shell(monkeypatch, ["sudo reboot", ""], restricted="reboot")
    out = capsys.readouterr().out
    assert 'STOP! "reboot"' in out
    assert run_calls == []


def test_unrestricted_command_still_dispatches_with_the_rewrite(monkeypatch, capsys):
    # Moving the checks must not stop the listener: dispatch still sees
    # the rewritten line
    run_calls = _run_shell(monkeypatch, ["uptime"])
    capsys.readouterr()
    assert run_calls == [("cd /var && uptime", None)]


def test_playback_lines_are_still_enforced(monkeypatch, capsys):
    # Playback skips the listeners (lines are recorded post-rewrite), but
    # the safeguard still applies to them
    run_calls = _run_shell(monkeypatch, [""], restricted="reboot", playback=iter(["reboot"]))
    out = capsys.readouterr().out
    assert 'STOP! "reboot"' in out
    assert run_calls == []


def test_sudo_options_do_not_hide_the_command(monkeypatch, capsys):
    # The guard resolves the sudo VERB, not args[1]: "sudo -u root
    # reboot" must reach the restricted-command prompt for reboot
    run_calls = _run_shell(monkeypatch, ["sudo -u root reboot", ""], restricted="reboot")
    out = capsys.readouterr().out
    assert 'STOP! "reboot"' in out
    assert run_calls == []


def test_sudo_bare_flags_do_not_eat_the_command(monkeypatch, capsys):
    # -n takes no value: the scan must skip it alone and still find rm
    run_calls = _run_shell(monkeypatch, ["sudo -n rm -rf /", ""], restricted="rm")
    out = capsys.readouterr().out
    assert 'STOP! "rm"' in out
    assert run_calls == []


@pytest.mark.parametrize(
    "line",
    [
        "sudo -iu root reboot",  # clustered flags: -u takes the next argument
        "sudo --user root reboot",  # long spelling, value in the next argument
        "sudo -uroot reboot",  # value glued to the flag
        "sudo -- reboot",  # end-of-options marker
    ],
)
def test_sudo_option_shapes_do_not_hide_the_command(monkeypatch, capsys, line):
    # An option's VALUE is not the command: reading "-iu" as one flag stopped
    # the scan at "root" and skipped the prompt for reboot entirely. If the
    # line does dispatch, prepare_sudo asks for a password - stub it so a
    # regression reads as the run_calls assertion, not a real prompt.
    monkeypatch.setattr(radssh.shell, "user_password", lambda prompt: "")
    run_calls = _run_shell(monkeypatch, [line, ""], restricted="reboot")
    out = capsys.readouterr().out
    assert 'STOP! "reboot"' in out
    assert run_calls == []


def test_sudo_with_a_safe_command_still_runs(monkeypatch, capsys):
    # the scan resolves ls; nothing matches, so the line dispatches - and
    # the *cd prefix must not hide sudo from prepare_sudo: args[0] would
    # be "cd", -S would never be inserted, and the password would never
    # reach stdin (sudo hangs at its prompt with no remote tty)
    monkeypatch.setattr(radssh.shell, "user_password", lambda prompt: "hunter2")
    run_calls = _run_shell(monkeypatch, ["sudo -u root ls"], restricted="reboot")
    capsys.readouterr()
    assert run_calls == [("cd /var && sudo -S -u root ls", "hunter2\n")]


def test_shell_entry_resets_accept_all_keys(monkeypatch):
    # accept-all-keys is process-global: one 'a' at a prompt must not
    # leave every later host key in the process accepted without asking
    import radssh.known_hosts as kh

    monkeypatch.setattr(kh, "unconditional_add", True)
    _run_shell(monkeypatch, [])  # no commands: EOF on the first prompt
    assert kh.unconditional_add is False


def test_forbidden_list_tolerates_spaces_after_commas(monkeypatch, capsys):
    # entries are stripped: "vi, reboot" must still match reboot
    run_calls = _run_shell(monkeypatch, ["reboot", ""], forbidden="vi, reboot")
    out = capsys.readouterr().out
    assert "You really don't want to run reboot" in out
    assert run_calls == []


def test_playback_lines_drop_their_trailing_newline(monkeypatch, capsys):
    # recorded lines carry "\n"; CommandResult.command and session.commands
    # must not
    run_calls = _run_shell(monkeypatch, [""], playback=iter(["uptime\n"]))
    capsys.readouterr()
    assert run_calls == [("uptime", None)]
