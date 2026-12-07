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

"""Finding and matching output content, or job return_code"""

from typing import Any


def _pattern_from(cmdline: str) -> tuple[str, str]:
    """(command name, argument text) from the typed line.

    Derived from the line, not fixed offsets: offsets would encode each
    command's name length and silently shift the pattern for a renamed or
    aliased handler.
    """
    head, sep, rest = cmdline.partition(" ")
    return head, rest if sep else ""


def star_grep(cluster: Any, logdir: str | None, cmdline: str, *args: str) -> None:
    """Scan (not real grep) for string matches in stdout"""
    if not cluster.last_result:
        print("No results: no command has been run yet")
        return
    # Get from cmdline, not args as it might have significant space
    pattern = _pattern_from(cmdline)[1].encode(cluster.defaults["character_encoding"])
    for host in cluster:
        job = cluster.last_result.get(host)
        # A failed job's result is the exception, not a CommandResult
        if job and job.completed:
            res = job.result
            # splitlines, not split(b"\n"): stdout keeps its trailing
            # newline now, and split() would invent a phantom empty final
            # line (numbered, and matchable by a bare pattern)
            for line_number, line in enumerate(res.stdout.splitlines(), 1):
                if pattern in line:
                    print(
                        f"{host} [{int(line_number):d}]: {line.rstrip().decode(cluster.defaults['character_encoding'], 'replace')}"
                    )
            # Do a second pass through stderr, so matching lines can be tagged
            for line_number, line in enumerate(res.stderr.splitlines(), 1):
                if pattern in line:
                    print(
                        f"{host} [{int(line_number):d}/stderr]: {line.rstrip().decode(cluster.defaults['character_encoding'], 'replace')}"
                    )


def star_match(cluster: Any, logdir: str | None, cmdline: str, *args: str) -> None:
    """Combine *grep with *enable for hits (*match) or misses (*nomatch)"""
    if not cluster.last_result:
        # Must stop here, not fall through to enable([]): with no results the
        # enable list would stay empty and disable every host in the cluster
        print("No results: no command has been run yet")
        return

    name, pattern_text = _pattern_from(cmdline)
    if name == "*nomatch":
        pattern = pattern_text.encode(cluster.defaults["character_encoding"])

        def include_host(pattern: bytes, buffer: bytes) -> bool:
            return pattern not in buffer
    else:
        pattern = pattern_text.encode(cluster.defaults["character_encoding"])

        def include_host(pattern: bytes, buffer: bytes) -> bool:
            return pattern in buffer

    enable_list = []
    for host in cluster:
        job = cluster.last_result.get(host)
        if job and job.completed:
            res = job.result
            if include_host(pattern, res.stdout + res.stderr):
                enable_list.append(str(host))
    if enable_list or name == "*nomatch":
        # *nomatch selects the complement: an empty complement means every
        # host matched, and enabling none of them is the state the caller
        # asked for. Only a zero-hit *match is guarded - that is the typo
        # case *err's guard covers, where enable([]) would silently disable
        # every host in the cluster.
        print("Enabling:", enable_list, f"( {len(enable_list):d} hosts)")
        cluster.enable(enable_list)
    else:
        print("No hosts matched. No change to *enable was made")


def star_error(cluster: Any, logdir: str | None, cmdline: str, *args: str) -> None:
    """Do a *enable for hosts with specific error code(s), or any non-zero if no list specified"""

    enable_hosts = []
    try:
        specific_codes = [int(x) for x in args]
    except ValueError:
        # a non-numeric argument gets the usage hint below, not a bare
        # ValueError surfacing as "Invoking *command failed"
        print("Usage: *err [return code ...] (no arguments: every non-zero host)")
        return
    for host in cluster:
        try:
            job = cluster.last_result[host]
            if job.completed:
                # A result without a return_code is not CommandResult-shaped
                # (a plugin parked something else); count it as suspect
                # instead of raising AttributeError at the star dispatcher
                rc = getattr(job.result, "return_code", None)
                if not specific_codes and rc != 0:
                    # Match any non-zero return code
                    enable_hosts.append(str(host))
                elif rc in specific_codes:
                    # or if an explicit list was specified, check against that
                    enable_hosts.append(str(host))
        except TypeError, KeyError:
            pass
    if enable_hosts:
        print("Enabling:", enable_hosts, f"( {len(enable_hosts):d} hosts)")
        cluster.enable(enable_hosts)
    else:
        print("No hosts had matching error codes. No change to *enable was made")


def star_noerror(cluster: Any, logdir: str | None, cmdline: str, *args: str) -> None:
    """Do a *enable for only the hosts with success return codes from last command"""
    star_error(cluster, logdir, "*error 0", "0")


star_commands = {
    "*grep": star_grep,
    "*match": star_match,
    "*nomatch": star_match,
    "*err": star_error,
    "*noerr": star_noerror,
}
