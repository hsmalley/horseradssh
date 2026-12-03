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
banner.py
=========

Print each host's SSH banner: the auth banner when the server sends one
(paramiko's get_banner(), added in 1.13), otherwise the identification string
every server sends at connect (remote_version) - the one the docs promise.
"""

from typing import Any

import paramiko

from radssh.dispatcher import JobSummary
from radssh.ssh import CommandResult

if not hasattr(paramiko.Transport, "get_banner"):
    raise RuntimeError("Paramiko >= 1.13 required for get_banner()")


def banner(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    cluster.last_result = {}
    encoding = cluster.defaults["character_encoding"]
    for host, conn in cluster.connections.items():
        if isinstance(conn, paramiko.Transport):
            # get_banner() is the *auth* banner (a pre-auth message some
            # servers send); OpenSSH never sends one, so it returns None and
            # every host reported "No SSH Banner Received". The identification
            # string each server does send lives in remote_version - that is
            # the banner the docs promise, so fall back to it.
            banner_text = conn.get_banner() or conn.remote_version
            if isinstance(banner_text, bytes):
                banner_text = banner_text.decode(encoding, "replace")
            if banner_text:
                cluster.console.q.put(((host, False), banner_text))
                result = CommandResult(
                    command="*banner",
                    return_code=0,
                    status="*** Complete ***",
                    stdout=banner_text.encode(encoding, "replace"),
                    stderr=b"",
                )
            else:
                cluster.console.q.put(((host, True), "No SSH Banner Received"))
                result = CommandResult(
                    command="*banner",
                    return_code=0,
                    status="*** Complete ***",
                    stdout=b"",
                    stderr=b"No SSH Banner Received",
                )
        else:
            cluster.console.q.put(((host, True), str(conn)))
            result = CommandResult(
                command="*banner",
                return_code=0,
                status="*** Complete ***",
                stdout=b"",
                stderr=str(conn).encode(
                    cluster.defaults["character_encoding"], "xmlcharrefreplace"
                ),
            )
        cluster.last_result[host] = JobSummary(True, 0, result)
    if logdir:
        cluster.log_result(logdir)


star_commands = {"*banner": banner}
