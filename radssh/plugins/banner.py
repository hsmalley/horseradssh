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
from radssh.ssh import CommandResult, is_session

if not hasattr(paramiko.Transport, "get_banner"):
    raise RuntimeError("Paramiko >= 1.13 required for get_banner()")


def banner(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    cluster.last_result = {}
    encoding = cluster.defaults["character_encoding"]
    for host, conn in cluster.connections.items():
        if isinstance(conn, paramiko.Transport):
            # get_banner() is the *auth* banner (a pre-auth message some
            # servers send, never OpenSSH); the identification string every
            # server does send lives in remote_version - fall back to it.
            banner_text = conn.get_banner() or conn.remote_version
            if isinstance(banner_text, bytes):
                banner_text = banner_text.decode(encoding, "replace")
            # Empty text (or no banner at all) is a miss, not a host error
            text, on_stderr = (
                (banner_text, False) if banner_text else ("No SSH Banner Received", True)
            )
        elif is_session(conn):
            # A live session on another back end (the Mitogen ssh client) is
            # connected, not failed: it exposes no identification string, so
            # name the condition instead of printing an object repr.
            text, on_stderr = "*banner needs a paramiko session", True
        else:
            text, on_stderr = str(conn), True
        # stdout is the banner; a miss or an unconnected host goes to stderr,
        # where xmlcharrefreplace keeps non-ASCII error text instead of
        # dropping it as "replace" would
        payload = text.encode(encoding, "xmlcharrefreplace" if on_stderr else "replace")
        cluster.console.q.put(((host, on_stderr), text))
        cluster.last_result[host] = JobSummary(
            True,
            0,
            CommandResult(
                command="*banner",
                return_code=0,
                status="*** Complete ***",
                stdout=payload if not on_stderr else b"",
                stderr=payload if on_stderr else b"",
            ),
        )
    if logdir:
        cluster.log_result(logdir)


star_commands = {"*banner": banner}
