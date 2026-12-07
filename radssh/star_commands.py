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
Star Commands (*command) Support

Command lines beginning with '*', are either intended, in which case
the user is so clever that they can work around anything, or a mistake.
Almost certainly the latter; so the shell basic command line scanning
will divert command lines starting with '*' to an internal handler call
to a method mapped via a dict of star_commands.

This dict can be extended via plugins. This module provides the core
collection of *commands.
"""

import contextlib
import logging
import os
import pprint
import select
import shlex
import socket
import subprocess  # nosec B404
import sys
import threading
import traceback
from typing import Any

from .console import user_input
from .plugins import StarCommand
from .results import safe_host_component
from .ssh import USER_VAR_PATTERN, CommandResult

forwarding_dest = ("127.0.0.1", 80)

# Common parameters to all *commands
#    the RadSSH cluster object
#    Path to the current log directory (or None)
#    Entered command line string (unaltered)
#    Arguments (the command line split() result)


def star_help(cluster: Any = None, logdir: Any = None, cmdline: Any = None, *args: Any) -> None:
    """Help on *commands"""
    if args:
        for cmd in args:
            if cmd[0] != "*":
                cmd = "*" + cmd
            if cmd in commands:
                print("Help for", cmd)
                print(commands[cmd].help_text)
            else:
                print("Unknown command:", cmd)
        return
    for cmd in sorted(commands.keys()):
        func = commands[cmd]
        if not isinstance(func, StarCommand):
            print(f"{cmd} (old-style) - {func.__doc__}")
            continue
        if func.version:
            print(f"{cmd} ({func.version}) - {func.synopsis}")
        else:
            print(f"{cmd} - {func.synopsis}")


def star_enable(cluster: Any, logdir: Any, cmdline: Any, *args: Any) -> None:
    """Enable specific nodes by name, wildcard, network, or IP glob"""
    if args and args[0] != "*":
        cluster.enable(args)
    else:
        cluster.enable()


def star_info(cluster: Any, logdir: Any, cmdline: Any, *args: Any) -> None:
    """Display detailed info for current cluster (connections, etc)"""
    print("*** Cluster Status ***")
    for host, status in cluster.status():
        print(f"{str(host):>14} : {status}")
    if cluster.disabled:
        print("-" * 40)
        print("Disabled Nodes:")
        print(",".join([str(x) for x in cluster.disabled]))
    star_quota(cluster, logdir, "")
    if cluster.output_mode == "ordered":
        print(
            "Cluster output mode: ordered {} placeholders".format(
                "with" if cluster.ordered_placeholder == "on" else "without"
            )
        )
    else:
        print(f"Cluster output mode: {cluster.output_mode}")


def star_status(cluster: Any, logdir: Any, cmdline: Any, *args: Any) -> None:
    """Print result itemization"""
    if not args:
        args = cluster
    if not cluster.last_result:
        print("Cluster status not available / no command has been run")
        return
    missing_results = []
    for x in args:
        job = cluster.last_result.get(cluster.locate(x), None)
        if job:
            res = job.result
            running_time = job.end_time - job.start_time
            if isinstance(res, CommandResult):
                print(
                    f"{x}: {res.status} - Return Code [{res.return_code}] took {running_time:0.4g} seconds"
                )
            else:
                print(f"{x}: *** Error *** [{repr(res)}] took {running_time:0.4g} seconds")
        else:
            missing_results.append(x)
    if missing_results:
        if len(missing_results) < 10:
            print("Missing results from:", ", ".join(missing_results))
        else:
            print(f"Missing results from {len(missing_results):d} hosts")


def star_result(cluster: Any, logdir: Any, cmdline: Any, *args: Any) -> None:
    """Re-print stdout/stderr for last run job(s)"""
    if not cluster.last_result:
        print("No results: no command has been run yet")
        return
    # Check for redirect (> or >>): split(..., 1) tolerates a second ">"
    # in the target, and an empty target is a usage error
    mode = None
    hosts = cmdline
    outfile = ""
    if ">>" in cmdline:
        hosts, outfile = cmdline.split(">>", 1)
        mode = "ab"
    elif ">" in cmdline:
        hosts, outfile = cmdline.split(">", 1)
        mode = "wb"
    result_file = None
    if mode is not None:
        target = outfile.strip()
        if not target:
            print("Usage: *result [host ...] > [file]   (>> appends)")
            return
        try:
            result_file = open(target, mode)  # noqa: SIM115 -- closed in the finally block
        except OSError as e:
            print(f'Cannot write "{target}": {e.strerror or e}')
            return
        args = hosts.split()[1:]
    if not args:
        args = cluster
    encoding = cluster.defaults["character_encoding"]
    try:
        for x in args:
            job = cluster.last_result.get(cluster.locate(x), None)
            if job:
                res = job.result
                running_time = job.end_time - job.start_time
                if isinstance(res, CommandResult):
                    if result_file:
                        result_file.write(
                            (
                                f'<<< {x}: "{res.command}" {res.status} - Return Code [{res.return_code}] took {running_time:0.4g} seconds >>>\n'
                            ).encode()
                        )
                    if res.stdout:
                        cluster.console.q.put(
                            (
                                (x, False),
                                res.stdout.decode(encoding, "replace"),
                            )
                        )
                        if result_file:
                            result_file.write(res.stdout)
                    if res.stderr:
                        cluster.console.q.put(
                            (
                                (x, True),
                                res.stderr.decode(encoding, "replace"),
                            )
                        )
                        if result_file:
                            result_file.write(res.stderr)
                else:
                    cluster.console.q.put(((x, True), repr(res)))
                    if result_file:
                        result_file.write((f"<<< {x}: Failed [{repr(res)}] >>>\n").encode())
                cluster.console.join()
                if result_file:
                    result_file.write(b"\n\n")
    finally:
        if result_file:
            result_file.close()
    if result_file:
        cluster.console.q.put((("*result", False), f'Output saved to file "{outfile.strip()}"'))


def star_get(cluster: Any, logdir: Any, cmdline: Any, *args: Any) -> None:
    """Get a file or files from all enabled hosts"""
    if not logdir:
        print("*get needs a session logdir to save into; set logdir in the config")
        return
    save_res = cluster.last_result
    dest = os.path.join(logdir, "files")
    print(f"Collecting files into {os.path.abspath(dest)}")

    # Per-file collection should not stream to the screen, and file bytes
    # ride the same captured stdout the byte cap counts: a mid-transfer
    # abort leaves return_code unset and the write below never happens, so
    # the cap is suspended for the transfer. The settings context manager
    # restores both values even if a transfer fails
    with cluster.settings(output_mode="off", **{"quota.byte_limit": 0}):
        used: set[str] = set()
        for filename in args:
            print(f"Getting {filename}...")
            namepart = os.path.split(filename)[1]
            if namepart in ("", ".", ".."):
                # "*get /etc/" has no file name to save under: open() of the
                # directory (or its parent) raised mid-collection
                print(f"Skipping {filename}: no file name to save as")
                continue
            # Two source paths with one basename collect as distinct files:
            # a silent overwrite would eat the evidence *get exists to gather
            candidate, n = namepart, 1
            while candidate in used:
                n += 1
                candidate = f"{namepart}.{n}"
            used.add(candidate)
            namepart = candidate
            # Quote at composition: a path next to a shell metacharacter
            # must reach the remote cat() as one argument, never as more command
            res = cluster.run_command("cat " + shlex.quote(filename))
            for host, job in res.items():
                result = job.result
                if job.completed and result.return_code == 0:
                    hostdir = os.path.join(dest, safe_host_component(host))
                    if not os.path.isdir(hostdir):
                        os.makedirs(hostdir)
                    with open(os.path.join(hostdir, namepart), "wb") as f:
                        f.write(result.stdout)
    cluster.last_result = save_res


def star_shell(cluster: Any, logdir: Any, cmdline: Any, *args: Any) -> None:
    """Drop into a local shell - exit subshell to return with session intact"""
    connections = " ".join(str(k) for k in cluster if k not in cluster.disabled)

    # Explicit argument list: nothing is handed to a shell to parse, and the
    # subshell is $SHELL (falling back to bash) rather than /bin/sh's choice.
    # PS1 rides in the environment, which is how the old
    # os.system('PS1="..." bash') reached the prompt. RADSSH_CONNECTIONS is
    # scoped to the child, so it no longer leaks into our own environment.
    subprocess.run(  # nosec B603
        [os.environ.get("SHELL") or "bash"],
        env=dict(os.environ, PS1="(RadSSH subshell) $ ", RADSSH_CONNECTIONS=connections),
    )


def forwarding(channel: Any, origin: Any, server: Any) -> None:
    # Handler is called from the Transport thread itself
    # That means in order to have data from the remote end, we
    # have to return so that the transport thread can manage its
    # own data transfer. Create a new socket for the destination end
    # and do the equivalent of netcat between the sockets in a
    # different thread. Otherwise we deadlock :(
    try:
        s = socket.create_connection(forwarding_dest)
    except Exception as e:
        print("Remote forward failed:", repr(e))
        # Nothing will ever relay on this channel: close it instead of
        # leaving it parked on the transport until the connection drops
        with contextlib.suppress(Exception):
            channel.close()
        return
    bk = threading.Thread(
        target=flow,
        args=(s, channel),
        name=f"RemoteTunnel_{channel.get_name()}",
        # daemon: an open relay parked in select() must not block
        # interpreter shutdown - the socket closing with the process is
        # the teardown
        daemon=True,
    )
    bk.start()


def flow(s1: Any, s2: Any) -> None:
    try:
        while True:
            r, w, x = select.select([s1, s2], [], [], 5.0)
            if s1 in r:
                data = s1.recv(4096)
                if data:
                    # sendall: send() may write fewer bytes than handed to
                    # it, silently truncating the tail of a tunnel segment
                    s2.sendall(data)
                else:
                    break
            if s2 in r:
                data = s2.recv(4096)
                if data:
                    s1.sendall(data)
                else:
                    break
    finally:
        # Both ends close no matter which side raised
        for end in (s1, s2):
            with contextlib.suppress(Exception):
                end.close()


def star_forward(cluster: Any, logdir: Any, cmdline: Any, *args: Any) -> None:
    """Try to setup reverse tunnel back to here"""
    global forwarding_dest

    if len(args) == 1:
        forwarding_dest = (args[0], 80)
    elif len(args) > 1:
        forwarding_dest = (args[0], int(args[1]))
    print("Setting up remote port forwards to", forwarding_dest)

    for host, t in cluster.connections.items():
        # even do this on temporarily disabled servers, in case user
        # invokes *fwd then reenables hosts
        try:
            if host not in cluster.reverse_port:
                listener = t.request_port_forward("127.0.0.1", 0, forwarding)
                if listener:
                    cluster.reverse_port[host] = listener
                else:
                    print(f"Remote host {host} denied port-forward request")
        except Exception as e:
            print(e)


def star_output_mode(cluster: Any, logdir: Any, cmdline: Any, *args: Any) -> None:
    """Select output mode: [stream|ordered|off]"""
    modes = ("stream", "ordered", "off")
    if args[0] not in modes:
        raise ValueError(f"Output mode must be one of: {repr(modes)}")
    cluster.output_mode = args[0]
    print(f"Output mode set to {cluster.output_mode}")


def star_quota(cluster: Any, logdir: Any, cmdline: Any, *args: Any) -> None:
    """Print or set Quota values"""
    if args:
        # Convert every supplied value before applying any of them, so a bad
        # later argument cannot leave the quota half-changed
        try:
            time_limit = float(args[0])
            byte_limit = None if len(args) < 2 else int(args[1])
            line_limit = None if len(args) < 3 else int(args[2])
        except ValueError:
            print("Usage: *quota [time [bytes [lines]]] - all values must be numeric")
            return
        cluster.quota.time_limit = time_limit
        if byte_limit is not None:
            cluster.quota.byte_limit = byte_limit
        if line_limit is not None:
            cluster.quota.line_limit = line_limit
    print("Current Quota Settings:")
    if cluster.quota.time_limit:
        print(f"\tIdle (not Total) Time: {float(cluster.quota.time_limit):g} seconds")
    else:
        print("\tIdle (not Total) Time: Unlimited")
    if cluster.quota.byte_limit:
        print(f"	Output Byte Limit: {int(cluster.quota.byte_limit):d} bytes")
    else:
        print("\tOutput Byte Limit: Unlimited")
    if cluster.quota.line_limit:
        print(f"	Output Line Limit: {int(cluster.quota.line_limit):d} lines")
    else:
        print("\tOutput Line Limit: Unlimited")


def star_vars(cluster: Any, logdir: Any, cmdline: Any, *args: Any) -> None:
    """View or set user-defined session variables"""
    if not args:
        pprint.pprint(cluster.user_vars)
    else:
        var = args[0]
        if not USER_VAR_PATTERN.fullmatch(var):
            # Same class prep_command scans for: a name this rejects is
            # one the expander would never have found anyway - before,
            # %host1% was accepted here, stored, and then sent to the
            # remote host as a literal
            print(
                'User variables must start and end with "%" '
                "(letters, digits, and _ between, e.g. %host1%)"
            )
            return
        if args[0] in cluster.user_vars:
            print(f"{args[0]} is currently set to [{cluster.user_vars[args[0]]}]")
        else:
            print(f"{args[0]} is currently not set")
        cluster.user_vars[args[0]] = user_input(f'Enter new setting for "{args[0]}" : ')


def star_chunk(cluster: Any, logdir: Any, cmdline: Any, *args: Any) -> None:
    """View or set chunkiness of the cluster"""
    if args:
        # Validate BOTH values before writing either: a bad delay must not
        # leave chunk_size already changed, and negatives would feed Chunker
        # an empty leading chunk / time.sleep a ValueError
        try:
            size = int(args[0])
            delay = float(args[1]) if len(args) > 1 else None
        except ValueError:
            print("Usage: *chunk [size [delay_seconds]] (numbers, both >= 0)")
            return
        if size < 0 or (delay is not None and delay < 0):
            print("Chunk size and delay must not be negative")
            return
        cluster.chunk_size = size
        if delay is not None:
            cluster.chunk_delay = delay
    print(
        f"Cluster chunk-factor is {cluster.chunk_size} with a temporal warp of {cluster.chunk_delay}"
    )


def star_retry(cluster: Any, logdir: Any, cmdline: Any, *args: Any) -> None:
    """Reconnect hosts that are down for reasons another attempt can fix"""
    report = cluster.retry()
    if report["attempted"]:
        print(
            f"Retried {report['attempted']} host(s): "
            f"{report['recovered']} recovered, {report['still_down']} still down"
        )
        if report["still_down"]:
            print('Still down - run "*retry" again, or "*info" for per-host detail')
    else:
        print("No hosts eligible for retry")
    if report["blocked"]:
        print(
            f"{report['blocked']} host(s) not retried (credentials or host key): "
            'see "*info", or "*auth" to change credentials'
        )


def star_exit(cluster: Any, logdir: Any, cmdline: Any, *args: Any) -> None:
    """Exit from shell"""
    cluster.close_connections()
    sys.exit(0)


commands = {
    "*?": StarCommand(star_help),
    "*help": StarCommand(star_help),
    "*enable": StarCommand(star_enable),
    "*info": StarCommand(star_info, max_args=0),
    "*status": StarCommand(star_status),
    "*result": StarCommand(star_result),
    "*get": StarCommand(star_get, min_args=1),
    "*sh": StarCommand(star_shell, max_args=0),
    "*output": StarCommand(star_output_mode, min_args=1, max_args=1),
    "*quota": StarCommand(star_quota),
    "*fwd": StarCommand(star_forward, max_args=2),
    "*vars": StarCommand(star_vars, max_args=1),
    "*chunk": StarCommand(star_chunk, max_args=2),
    "*retry": StarCommand(star_retry, max_args=0),
    "*exit": StarCommand(star_exit, max_args=0),
}


def call(cluster: Any, logdir: Any, cmd: Any) -> Any:
    """*command caller"""
    try:
        args = cmd.split()
        fn = commands.get(args[0])
        if fn:
            return fn(cluster, logdir, cmd, *args[1:])
        else:
            StarCommand(star_help)(cluster, logdir, cmd)
            return None
    except Exception as e:
        logger = logging.getLogger("radssh")
        logger.error("Invoking *command failed: %s", repr(e))
        logger.debug(traceback.format_exc())
        print("Invoking *command failed:", repr(e))
