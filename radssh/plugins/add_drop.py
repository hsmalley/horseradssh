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

"""Add/Drop plugin for RadSSH - Add or drop connection from the cluster list"""
# Give user the ability to add or drop connections from the working
# set of cluster connections.

from collections.abc import Iterable
from typing import Any

import radssh.ssh as ssh


def star_add(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """Add node connections to the cluster working set"""
    new_hosts = []
    for host in args:
        if not cluster.locate(host):
            new_hosts.append((host, None))
        else:
            print(f"Host {host} already connected")
    if new_hosts:
        # Share the live console and the transport back end: a throwaway
        # console would leak a blocked output thread per *add call, and a
        # throwaway back end would start a second Mitogen broker (and arm
        # its exit hooks again) whose sessions the parent's close never
        # counts down.
        new_cluster = ssh.Cluster(
            new_hosts,
            auth=cluster.auth,
            console=cluster.console,
            defaults=cluster.defaults,
            backend=cluster.backend,
        )
        for k, v in new_cluster.connections.items():
            cluster.connections[k] = v
            # .get, as status() reads it: a connect abandoned by Ctrl-C
            # parks in connections with no timing recorded, and a [k] read
            # died mid-merge with a KeyError over half-added hosts
            cluster.connect_timings[k] = new_cluster.connect_timings.get(k, -1)
            # *retry/*auth redial through host_specs: a merged host that
            # kept only its label would fall back to dialing the bare name,
            # losing the user@host:port addressing it was added with
            cluster.host_specs[k] = new_cluster.host_specs[k]
        # The transports now belong to the caller's cluster; shut down the
        # throwaway thread pool that connected them
        new_cluster.dispatcher.terminate()

        print("Added to cluster:")
        for host, status in new_cluster.status():
            print(f"{str(host):>14} : {status}")


def star_drop(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """Drop node connections from the cluster - If hosts not listed, use the currently disabled hosts"""
    hosts: Iterable[str]
    if args:
        hosts = args
    else:
        # If user didn't specify, implied drop of unauthenticated or disabled connections
        implied = {
            k
            for k, v in cluster.connections.items()
            if not ssh.is_session(v) or not v.is_authenticated()
        }
        implied.update(cluster.disabled)
        hosts = implied
        print(f"Dropping {len(implied):d} disabled/unauthenticated connections")

    for host in hosts:
        host_key = cluster.locate(host)
        if host_key:
            print(f"Disconnecting from {host_key!r}")
            try:
                t = cluster.connections[host_key]
                cluster.disabled.discard(host_key)
                if hasattr(t, "close"):
                    t.close()
            except Exception as e:
                print(repr(e))
            cluster.connections.pop(host_key)
            # Leave nothing behind that still addresses the dropped host:
            # *retry/*auth read host_specs, *info reads connect_timings,
            # %port%/%tunnel% read reverse_port, %mux% reads mux
            cluster.host_specs.pop(host_key, None)
            cluster.connect_timings.pop(host_key, None)
            cluster.reverse_port.pop(host_key, None)
            cluster.mux.pop(host_key, None)
        else:
            print(f"Host {host} not connected")


star_commands = {"*add": star_add, "*drop": star_drop}
