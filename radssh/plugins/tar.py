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
RadSSH plugin *tar
Helper to simplify collecting files from remote hosts
by tar'ing (and optionally compressing) them prior to transfer.
Instead of using 'cat', as *get does, the remote command is 'tar'
with options to feed the resulting tar file contents to stdout
where RadSSH can write local files with the stdout buffer content.
"""

import itertools
import os
import shlex
from typing import Any

from radssh.plugins import StarCommand
from radssh.results import normal_completion, safe_host_component

tar_options = {"*tar": "-cv", "*tgz": "-cvz", "*tbz": "-cvj"}

tar_sequence = itertools.count(1)


def tar_command(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """Gather remote files in bulk as tar/tbz/tgz archive"""
    if not logdir:
        print("*tar needs a session logdir to save into; set logdir in the config")
        return
    opts = tar_options.get(cmd.split()[0], "-cv")
    # Quote the operator's arguments (paths with metacharacters become one
    # token); shlex's safe set keeps option flags like --exclude untouched
    remote_command = f"tar {opts} {shlex.join(args)}"
    print(f"Collecting files into {logdir}")
    # Temporarily disable console output, since tar contents are coming via
    # stdout; restore it even if a run or write fails, or the session stays
    # quiet for every later command
    save_quiet = cluster.console.quiet(True)
    try:
        print(remote_command)
        tar_number = next(tar_sequence)
        # Archive bytes ride captured stdout like any command output: the
        # per-host byte cap is suspended for the transfer so a large archive
        # is not cut off mid-stream, and restored with the console quiet state
        with cluster.settings(**{"quota.byte_limit": 0}):
            res = cluster.run_command(remote_command)
        for host, job in res.items():
            result = job.result
            if job.completed and result.return_code == 0 and normal_completion(result):
                outfile = os.path.join(
                    logdir,
                    f"tarfile_{int(tar_number):d}_{safe_host_component(host)}.{cmd.split()[0][1:]}",
                )
                with open(outfile, "wb") as f:
                    f.write(result.stdout)
            else:
                if not job.completed:
                    detail = repr(result)
                elif not normal_completion(result):
                    # force_tty reports rc 0 whatever ended the command:
                    # the marker decides, not the code
                    detail = str(result.status)
                else:
                    detail = f"return code {result.return_code}"
                print(f"{host}: tar archive not saved - {detail}")
    finally:
        cluster.console.quiet(save_quiet)


star_commands = {
    # min_args=1: a bare *tar gets the synopsis, not a pathless "tar -cv "
    # broadcast to every host
    "*tar": StarCommand(tar_command, min_args=1),
    "*tgz": StarCommand(tar_command, min_args=1),
    "*tbz": StarCommand(tar_command, min_args=1),
}
