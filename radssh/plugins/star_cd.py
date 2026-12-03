#
# Copyright (c) 2017, 2018, 2020 LexisNexis Risk Data Management Inc.
#
# This file is part of the RadSSH software package.
#
# RadSSH is free software, released under the Revised BSD License.
# You are permitted to use, modify, and redistribute this software
# according to the Revised BSD License, a copy of which should be
# included with the distribution as file LICENSE.txt
#

import os
import shlex
from typing import Any

settings = {"curr_dir": "~", "paths": ""}


def _shell_word(value: str) -> str:
    """Quote the whitespace-containing tail of a remote-side path.

    Only the portion from the first whitespace on is quoted, so a leading
    ``~/`` or ``$VAR`` stays unquoted and the *remote* shell still expands
    it (quote removal runs after tilde and parameter expansion), while the
    spaces survive word splitting. Paths without whitespace pass through
    unchanged. The value is a remote path, so expanding it locally would
    be wrong whenever the local and remote home directories differ.
    """
    for index, char in enumerate(value):
        if char.isspace():
            return value[:index] + shlex.quote(value[index:])
    return value


def star_cd(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """global chdir (prepends to all cmds)"""
    if not args:
        settings["curr_dir"] = "~"
    else:
        # The shell splits the line on whitespace, so a path with spaces
        # arrives as several arguments; rejoin them instead of dropping all
        # but the first
        target = " ".join(args)
        if os.path.isabs(target) or target.startswith("~"):
            settings["curr_dir"] = target
        else:
            settings["curr_dir"] = os.path.join(settings["curr_dir"], target)
    cluster.user_vars["%curr_dir%"] = settings["curr_dir"]


def command_listener(cmd: str) -> str | None:
    if not cmd or cmd[0] == "*":
        return None
    new_cmd = cmd
    if settings["paths"]:
        new_cmd = "PATH=$PATH:{}; {}".format(_shell_word(settings["paths"]), new_cmd)
    if settings["curr_dir"] != "~":
        # &&, not ;: when cd fails (missing directory, permission denied)
        # the command must NOT run in $HOME - output from the wrong
        # directory looks plausible and misleads
        new_cmd = "cd {} && {}".format(_shell_word(settings["curr_dir"]), new_cmd)
    if new_cmd != cmd:
        return new_cmd
    return None


star_commands = {"*cd": star_cd}
