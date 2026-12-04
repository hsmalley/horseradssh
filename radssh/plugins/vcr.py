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

"""Plugin to provide VCR-like capabilities for command lines"""

import ast
import atexit
import os
import pprint
import re
from typing import Any

vcr: Recorder | None = None
shell: Any = None


def init(**kwargs: Any) -> None:
    # VCR needs access to the parent shell for playback
    global shell
    try:
        shell = kwargs["shell"]
    except KeyError:
        raise RuntimeError("VCR: Unable to initialize", "RadSSH shell not accessible") from None


class Recorder:
    def __init__(self, filename: str, vars: dict[str, Any] | None = None) -> None:
        if vars is None:
            vars = {}
        self.active = True
        self.data: list[str] = []
        self.filename = filename
        self.vars = vars

    def pause(self) -> None:
        self.active = not self.active

    def feed(self, x: str) -> None:
        if self.active:
            self.data.append(x)

    def save(self) -> int:
        """Append buffered lines to the tape; returns the lines written.

        Each line gets a trailing newline (the old join glued a later
        recording onto the unterminated last line of an earlier one), and
        the buffer empties on success so a second save - record() followed
        by the atexit eject - cannot duplicate entries.
        """
        written = len(self.data)
        if self.data:
            with open(self.filename, "a", encoding="utf-8") as f:
                f.write("".join(f"{entry}\n" for entry in self.data))
            self.data.clear()
        if self.vars:
            # user_vars fills from input() at % prompts - a %PASSWORD%
            # landed here verbatim. Redact secret-looking NAMES in
            # the file; the live dict keeps its real values for the session
            saved = {
                k: "<redacted>" if re.search(r"pass|secret|token|key|cred", str(k), re.I) else v
                for k, v in self.vars.items()
            }
            with open(self.filename + ".vars", "w", encoding="utf-8") as f:
                f.write(pprint.pformat(saved))
        return written


def command_listener(cmd: str) -> None:
    global vcr
    if vcr:
        args = cmd.split()
        if args and args[0] not in star_commands:
            vcr.feed(cmd)


def eject() -> None:
    """Register this as an atexit function to save off vcr session when shell terminates"""
    global vcr
    if vcr:
        print("Auto-saving VCR contents")
        vcr.save()


atexit.register(eject)


def record(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """Begin recording of session commands for later playback"""
    global vcr
    if not args:
        if vcr:
            print("Stop Recording")
            written = vcr.save()
            print(f"Finished recording saved to {vcr.filename} ({written:d} lines)")
            vcr = None
        else:
            print('Use "*record <filename>" to begin recording')
        return
    if os.path.sep in args[0]:
        filename = args[0]
    elif logdir:
        filename = os.path.join(logdir, args[0])
    else:
        print(
            "*record needs a session logdir; set logdir in the config "
            "or use a path with a directory separator"
        )
        return
    if vcr:
        # Save off old recording session
        written = vcr.save()
        print(f"Saved existing recording to {vcr.filename} ({written:d} lines)")
    vcr = Recorder(filename, cluster.user_vars)
    print(f"Started new recording to {filename}")
    print(
        f"Note: session variables are saved to {filename}.vars with secret-looking names redacted"
    )


def pause(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """Temporary suspend/resume toggle for VCR-like recording"""
    global vcr
    if not vcr:
        print("VCR not running. Did you put in a tape?")
        return
    vcr.pause()
    if vcr.active:
        print("VCR unpaused")
    else:
        print(f"VCR paused ({len(vcr.data):d} lines in buffer)")


def playback(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """Playback scripted commands from *record save file, or other script file"""
    if len(args) != 1:
        print('Try "*playback <filename>"')
        return
    filename = args[0]
    if os.path.exists(filename + ".vars"):
        print("Loading saved variables...")
        try:
            with open(filename + ".vars", encoding="utf-8") as var_file:
                cluster.user_vars.update(ast.literal_eval(var_file.read()))
        except Exception as e:
            print(f"Failed to load variables from [{filename}]" + ".vars")
            print(f"{e!r}")
    with open(filename, encoding="utf-8") as f:
        shell(cluster, logdir, f, cluster.defaults)
    print(f"*** Playback of {filename} complete ***")


star_commands = {"*record": record, "*pause": pause, "*playback": playback}
