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
"""Jumpbox support - allow connections to be made through paramiko connections via tunneling"""

import getpass
from collections.abc import Iterable, Iterator
from typing import Any

import paramiko

import radssh.ssh as ssh
import radssh.star_commands as star
from radssh.authmgr import AuthManager

init_data: dict[str, Any] = {}


class JumpData:
    cluster: ssh.Cluster


jb = JumpData()


def init(**kwargs: Any) -> None:
    init_data.update(kwargs)
    jb.cluster = ssh.Cluster([], kwargs["auth"], console=None, defaults=kwargs["defaults"])


def do_jumpbox_connections(via: str, dest: Iterable[str]) -> Iterator[tuple[str, str, Any]]:
    k = jb.cluster.locate(via)
    if not k:
        print("Jumpbox", via, "not found")
        return
    jump = jb.cluster.connections.get(k)
    if not isinstance(jump, paramiko.Transport):
        print("Jumpbox", via, "has no usable connection")
        return
    if not jump.is_authenticated():
        print("Jumpbox", via, "does not have authenticated connection")
        print("Skipping connections through jumpbox to:", dest)
        return
    for y in dest:
        try:
            s = jump.open_channel("direct-tcpip", (y, 22), ("", 0))
            yield (("--".join([via, y]), y, s))
        except Exception as e:
            print(f"Unable to connect to {y} via jumpbox {via}")
            print(repr(e))


def add_jumpbox(host: str) -> None:
    existing = jb.cluster.locate(host)
    if existing:
        current = jb.cluster.connections.get(existing)
        if (
            isinstance(current, paramiko.Transport)
            and current.is_active()
            and current.is_authenticated()
        ):
            return
        # A dropped/dead entry blocked every retry: the old locate()-truthy
        # return trusted a dead transport forever (round-2 M11). Release
        # what remains and redial below.
        if isinstance(current, paramiko.Transport):
            current.close()
        jb.cluster.connections.pop(existing, None)
    print("Connecting to jumpbox:", host)
    # t stays None when connection_worker raises; the finally block must not
    # reference an unbound name (that masked the real error with an
    # UnboundLocalError) and must not record a failure as a live connection,
    # so the next jump: lookup can retry
    t = None
    try:
        # ~/.ssh/config applies to the jump too: without it the jump dialed
        # the bare label on port 22, ignoring User/Port/HostName/
        # StrictHostKeyChecking the stanza defined
        sshconfig = jb.cluster.get_ssh_config(host)
        t = ssh.connection_worker(host, None, init_data["auth"], sshconfig)
        retries = 3
        while not t.is_authenticated() and retries > 0:
            # Try interactive password authentication
            print(f"Failed to authenticate to Jumpbox ({host})")
            jb_user = input(f"Enter username for [{host}]: ")
            jb_passwd = getpass.getpass(f"Enter password for {jb_user}@{host}: ")
            # The typed password is the credential this loop exists for.
            # include_agent/include_userkeys used to claim this reauth
            # withheld keys — AuthManager deprecated them because ssh_config
            # owns that policy now (IdentitiesOnly/IdentityFile are honored
            # in authenticate()), and passing them only warned and did
            # nothing.
            reauth = AuthManager(jb_user, auth_file=None, default_password=jb_passwd)
            previous = t
            t = ssh.connection_worker(host, None, reauth, sshconfig)
            # Every failed attempt's transport used to pile up unreleased
            previous.close()
            retries -= 1

    except Exception as e:
        print(host, repr(e))
    finally:
        if t is not None:
            jb.cluster.connections[host] = t


def lookup(name: str) -> Iterator[tuple[str, str, Any]] | None:
    if not name.startswith("jump:"):
        return None
    hops = name[5:].rsplit("/", 1)
    if len(hops) != 2:
        # rsplit without a "/" yields one element: hops[1] raised IndexError
        # instead of naming what the route is missing
        print(f"Jumpbox route {name!r} needs a target: jump:<bastion>/<host>[,<host> ...]")
        return None
    add_jumpbox(hops[0])
    return do_jumpbox_connections(hops[0], hops[1].split(","))


def jump_info(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    print(jb)
    print(jb.cluster)
    star.star_info(jb.cluster, logdir, cmd, *args)


star_commands = {"*jump": jump_info}
