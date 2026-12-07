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

"""
Basic support for local shell aliases to be usable on remote clusters.
Really crude support for shorthand !$ and !! expansion
"""

import contextlib
import os
import readline
import shutil
import subprocess  # nosec B404
from typing import Any


def gather_history() -> list[str]:
    """Pull history lines as a list"""
    result = []
    for n in range(1, 1 + readline.get_current_history_length()):
        line = readline.get_history_item(n)
        # get_history_item returns None for an invalid index; a None in the
        # list would reach command_listener's new_cmd.split() and crash the
        # shell, so it is never appended
        if line is not None:
            result.append(line)
    return result


def star_history(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """Print recent RadSSH command line history"""
    hist = gather_history()
    for n, line in enumerate(hist, 1):
        print(f"{int(n):5d} - {line}")


last_command = ""
aliases: dict[str, str] = {}

# Sourcing a shell rc file at every startup spawns an interactive shell
# and rewrites the first word of commands sent to the fleet, so it is an
# opt-in: the shell fills this from plugin.alias.source=on.
settings: dict[str, str] = {"source": "off"}


def init(**kwargs: Any) -> None:
    """Use subprocess to get shell to source a likely alias defining file.

    Gated on plugin.alias.source=on - off by default, so a plain shell
    never runs someone's rc files or silently rewrites typed commands.
    """
    if settings.get("source") != "on":
        return
    # zsh first when it has an rc: a zsh user's bash files (from a shared
    # dotfile repo) rarely hold the aliases they actually use
    candidates = []
    if os.path.exists(os.path.expanduser("~/.zshrc")) and shutil.which("zsh"):
        candidates.append(["zsh", "-ic", "source ~/.zshrc; alias| sed -e 's/^alias //'"])
    if os.path.exists(os.path.expanduser("~/.bash_profile")):
        candidates.append(["bash", "-ic", "source ~/.bash_profile; alias| sed -e 's/^alias //'"])
    if os.path.exists(os.path.expanduser("~/.bashrc")):
        candidates.append(["bash", "-ic", "source ~/.bashrc; alias| sed -e 's/^alias //'"])
    if os.path.exists(os.path.expanduser("~/.profile")):
        candidates.append(["sh", "-ic", ". ~/.profile; alias| sed -e 's/^alias //'"])
    if not candidates:
        return
    cmd = candidates[0]
    # run() drains stdout while the child writes. The previous
    # Popen(...).wait() then read pattern deadlocked as soon as the
    # alias list plus anything .bashrc printed filled the pipe buffer
    # (64 KiB): the child blocks writing, the parent blocks waiting.
    # timeout: an rc file that prompts or hangs must not stall shell
    # startup forever either.
    # stderr: whatever .bashrc printed to stderr (a broken prompt, a
    # missing command) landed unprefixed in the middle of the shell
    # session - the rc file's business, not the session's output.
    try:
        result = subprocess.run(  # nosec B603
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15
        )
    except (subprocess.TimeoutExpired, OSError) as e:
        print(f"Skipping alias source ({cmd[0]} rc): {e}")
        return
    for line in result.stdout.splitlines():
        decoded = line.decode(errors="replace")
        name, sep, value = decoded.partition("=")
        name = name.strip()
        if not sep or not name or " " in name:
            # Not an alias line: a .bashrc that prints to stdout, or an
            # unprefixed name only if sed ever failed
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        aliases[name] = value.replace("'\\''", "'")


def command_listener(cmd: str) -> str | None:
    """Handle alias replacement, along with crude !! and !$"""
    global last_command
    new_cmd = cmd
    words = cmd.split()
    if not words:
        return None
    # Detection matches the substitution below: replace() rewrites every
    # occurrence anywhere in the line (bash-like), so the tests must not be
    # word-based - "x!!" expands too, and the two must agree (F-037)
    if "!!" in cmd:
        new_cmd = new_cmd.replace("!!", last_command)
    if "!$" in cmd:
        # !$ with an empty last command has no last word; leave it literal
        with contextlib.suppress(IndexError):
            new_cmd = new_cmd.replace("!$", last_command.split()[-1])
    if len(words) == 1 and words[0][0] == "!":
        # History substitution !nnn
        try:
            n = int(words[0][1:])
            if n >= 1:
                # 1-based, as in bash: !0 and negative indexes are usage
                # errors, not negative indexing into the history
                new_cmd = gather_history()[n - 1]
        except ValueError, IndexError:
            # !nnn with a non-numeric or out-of-range entry: leave as typed
            pass

    # Save last_command prior to alias substitution so that alias
    # substitution result is not saved into last_command. The head comes
    # from the *current* line, so an alias still applies after !! or !nnn
    # expanded to a different first word.
    last_command = new_cmd
    current = new_cmd.split()
    if current and current[0] in aliases:
        new_cmd = new_cmd.replace(current[0], aliases[current[0]], 1)
    if new_cmd != cmd:
        return new_cmd
    return None


def print_aliases(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """Print loaded shell alias definitions"""
    if aliases:
        print("Aliases loaded:")
        for name, value in aliases.items():
            print(f"    {name} = '{value}'")
    else:
        print("No local aliases loaded (opt in with plugin.alias.source=on in your settings file)")


star_commands = {"*alias": print_aliases, "*history": star_history}
