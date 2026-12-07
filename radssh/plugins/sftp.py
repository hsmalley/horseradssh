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
SFTP plugin for RadSSH
======================

Various useful operations based on being able to use existing transports
within the cluster to create sftp sessions, allowing remote file get/put
structured in an easy to use fashion.

*sftp /path/to/local/file [/remote/file/system/path/to/file]
    Push out a local file, via sftp, to remote nodes. If remote filesystem
    path is not specified, the same local path and filename is used. Paths
    can be specified as either relative or absolute.

*push [--keep] /path/to/local/script [arg]...    (*run is the original name)
    Push out a local executable into /tmp on remote nodes and invoke it with
    the supplied command line arguments. Prints a per-host
    ok/failed/unreachable report (HostResult) with the script's sha256,
    logs output to the session log directory, and removes the remote script
    unless --keep is given. Arguments are shlex-quoted, so spaces and shell
    metacharacters reach the script literally instead of being split or
    evaluated by the remote shell.

*propagate host:/path/to/file
    Similar to *sftp, but master copy of the file resides on remote host,
    not locally. File is retrieved into a temporary file, then the existing
    cluster.sftp() call is used to put the file. File attributes for file
    permissions and user/group ownership is attempted to be preserved.
"""

import dataclasses
import hashlib
import os
import shlex
import stat
import tempfile
import uuid
from collections.abc import Sequence
from typing import Any

import paramiko

from radssh import ssh
from radssh.plugins import StarCommand
from radssh.results import HostResult

# Add a settings dict so user can override plugin runtime parameters
# sh, not bash: busybox/Alpine hosts (common servers) ship no bash, and a
# missing interpreter surfaces as exit 127 on every host. Override with
# plugin.sftp.script_exec in a settings file to restore bashisms. The %s
# receives the fully shlex-quoted command line, so the placeholder itself
# must stay unquoted.
# Bandit B108: /tmp is the documented default (plugin.sftp.temp_dir) and
# every push lands under a random per-invocation suffix, never a fixed name.
settings = {"temp_dir": "/tmp", "script_exec": "sh -c %s"}  # nosec B108


def _remote_command(dstfile: str, extra_args: Sequence[str]) -> str:
    """Assemble the remote command line for a pushed script.

    Each argument is quoted with shlex.join, then the whole line is quoted
    as one token for the script_exec wrapper — so the remote shell runs the
    script with the arguments verbatim: spaces stay one argument, and
    ``$(...)``, backticks, and quotes are delivered, never evaluated.
    """
    cmdline = shlex.join([dstfile, *extra_args])
    if settings["script_exec"]:
        return settings["script_exec"] % shlex.quote(cmdline)
    return cmdline


def sftp(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """SFTP put a local file on cluster nodes"""
    src = args[0]
    dst = args[1] if len(args) > 1 else src
    cluster.sftp(src, dst)


def script_file_runner(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """Push a local script to every enabled host and run it

    Usage: *push [--keep] /local/script [args...]
    Prints a per-host ok/failed/unreachable report with the script's sha256,
    logs output to the session log directory, and removes the remote script
    unless --keep is given. --keep is recognized only before the script path;
    everything after it goes to the script verbatim.
    """
    keep = args[0] == "--keep"
    if keep:
        args = args[1:]
    if not args:
        print(f"Usage: {cmd.split()[0]} [--keep] /local/script [args...]")
        return
    srcfile = args[0]
    try:
        st = os.stat(srcfile)
    except OSError as e:
        print(f"{srcfile}: {e.strerror or e}")
        return
    if not (st.st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)):
        print(f"Script file {srcfile} not executable")
        return
    targets = [k for k in cluster if k not in cluster.disabled]
    if not targets:
        print("No enabled hosts to push to")
        return

    with open(srcfile, "rb") as f:
        script_hash = hashlib.sha256(f.read()).hexdigest()
    # Unpredictable destination: /tmp is shared on multi-user hosts, and a
    # name derived only from the local basename lets anyone there pre-plant a
    # file (or symlink) at the exact path this push will use. The suffix
    # cannot be guessed before the push runs, so the put creates the file.
    dstfile = os.path.join(
        settings["temp_dir"],
        f"{os.path.basename(srcfile)}.{uuid.uuid4().hex[:12]}",
    )
    put_result = cluster.sftp(srcfile, dstfile)
    # No trailing space when the script takes no arguments: this string
    # becomes HostResult.command in the report
    remote_cmd = _remote_command(dstfile, args[1:])
    # Execute only where the put landed. Running unconditionally would run a
    # stale - or pre-planted - file on any host whose transfer failed, with
    # the failure visible only in the report printed after the fact.
    failed_put = {
        host for host in targets if host not in put_result or not put_result[host].completed
    }
    saved_disabled = set(cluster.disabled)
    cluster.disabled.update(failed_put)
    try:
        run_result = cluster.run_command(remote_cmd)
    finally:
        cluster.disabled = saved_disabled

    # One record per targeted host. sftp() silently skips hosts whose
    # transport is unusable (absent from put_result): those are
    # unreachable. A failed put outranks whatever the exec reported — a
    # stale copy at the same path must not mask a script that never
    # arrived — so the record is forced to failed with the put error.
    records: dict[Any, HostResult] = {}
    for host in targets:
        put_job = put_result.get(host)
        if put_job is None:
            records[host] = HostResult.unreachable(host, command=remote_cmd)
            continue
        base = (
            HostResult.from_job(host, run_result[host])
            if host in run_result
            else HostResult.unreachable(host, command=remote_cmd)
        )
        if put_job.completed:
            records[host] = base
        else:
            records[host] = dataclasses.replace(base, status="failed", error=repr(put_job.result))

    print(f"Pushed {srcfile} (sha256:{script_hash[:12]}, {st.st_size:d} bytes) -> {dstfile}")
    counts = {"ok": 0, "failed": 0, "unreachable": 0}
    for host, record in records.items():
        counts[record.status] += 1
        rc = f" [{record.return_code}]" if record.return_code is not None else ""
        elapsed = (
            f" {record.end_time - record.start_time:.3f}s"
            if record.start_time is not None and record.end_time is not None
            else ""
        )
        detail = f" - {record.error}" if record.error else ""
        print(f"{host}: {record.status}{rc}{elapsed}{detail}")
    print(
        f"{len(records)} hosts: {counts['ok']} ok, {counts['failed']} failed, "
        f"{counts['unreachable']} unreachable"
    )

    if not keep:
        # The rm fan-out would overwrite last_result and hide the script's
        # output from *result and log_result; push's run is the operation
        # users mean. output_mode off keeps ordered mode from printing an
        # [No Output] placeholder per host for the silent rm.
        saved = cluster.last_result
        with cluster.settings(output_mode="off"):
            cluster.run_command("rm -f " + shlex.quote(dstfile))
        cluster.last_result = saved
    if logdir:
        cluster.log_result(logdir)


def propagate_file(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """Use SFTP to replicate a file on one remote node to all other nodes"""
    if len(args) != 1:
        print("Usage: *propagate host:/path/to/file")
        return
    # A label can carry user@host:port, so split on the colon that introduces
    # the path rather than the first colon in the string: splitting blindly
    # turned "root@10.0.0.5:2200:/etc/h" into host "root@10.0.0.5", which is
    # never in the cluster. A relative path has no ":/" and falls back to the
    # first colon, which is right for a bare hostname.
    spec = args[0]
    if (cut := spec.find(":/")) >= 0:
        host, path = spec[:cut], spec[cut + 1 :]
    elif ":" in spec:
        host, path = spec.split(":", 1)
    else:
        print("Usage: *propagate host:/path/to/file")
        return
    source_host = cluster.locate(host)
    if not source_host:
        print(f"Host [{host}] does not appear to be part of current cluster")
        return
    # Get a temp filename (and fd, but close that immediately, we just want the name)
    fd, tempname = tempfile.mkstemp()
    os.close(fd)
    try:
        print(f"Fetching master copy of {path} from [{source_host}]")
        # Here, we don't care if the source node is enabled or not, grab the file content regardless
        t = cluster.connections[source_host]
        one_shot = False
        if not (isinstance(t, paramiko.Transport) and t.is_authenticated()):
            if ssh.is_session(t) and not isinstance(t, paramiko.Transport):
                # Live session without SFTP (the mitogen back end): the
                # source fetch dials paramiko once, the same per-host
                # fallback cluster.sftp takes for its targets
                spec = cluster.host_specs.get(source_host)
                t = ssh.connection_worker(
                    source_host, spec, cluster.auth, cluster.get_ssh_config(source_host, spec)
                )
                one_shot = True
            else:
                # A failed connect parks an Exception here: refuse by name
                # instead of raising AttributeError out of open_sftp_client()
                print(
                    f"Host [{source_host}] has no authenticated connection - nothing to propagate"
                )
                return
        s = None
        try:
            s = t.open_sftp_client()
            s.get(path, tempname)
            attrs = s.stat(path)
        finally:
            if s is not None:
                s.close()
            if one_shot:
                ssh.close_connection(t)
        # Now use cluster.sftp directly to push out the file, including the saved attrs
        print("Pushing master copy to remote hosts...")
        cluster.sftp(tempname, path, attrs)
    finally:
        # the fetched master copy is temporary on every path
        os.remove(tempname)


def custom_completer(completer: Any, buffer: str, lead_in: str, text: str, state: int) -> Any:
    words = buffer.split()
    # Shift to local path completion only for the 1st parameter (2nd arg),
    # or the 2nd parameter when a leading --keep shifts everything over.
    # split() drops the trailing space, so "after_space" separates
    # "still on arg 1" from "arg 1 done, arg 2 next"
    first_arg_is_flag = len(words) > 1 and words[1] == "--keep"
    after_space = buffer.endswith((" ", "\t"))
    if first_arg_is_flag:
        on_first_arg = (len(words) == 2 and after_space) or (len(words) == 3 and not after_space)
    else:
        on_first_arg = len(words) == 1 or (len(words) == 2 and not after_space)
    if on_first_arg:
        return completer.complete_local_path(lead_in, text, state)
    return completer.complete_remote_path(lead_in, text, state)


star_commands = {
    "*sftp": StarCommand(sftp, min_args=1, tab_completion=custom_completer),
    # *push is the primary name; *run keeps working
    "*push": StarCommand(script_file_runner, min_args=1, tab_completion=custom_completer),
    "*run": StarCommand(script_file_runner, min_args=1, tab_completion=custom_completer),
    "*propagate": propagate_file,
}
