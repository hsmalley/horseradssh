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

"""Breakdown of unique lines (or words) from last command output"""

from collections.abc import Iterable, Iterator
from typing import Any

from radssh.results import normal_completion


class Histogram:
    def __init__(self) -> None:
        self.d: dict[Any, int] = {}

    def add(self, x: Iterable[Any]) -> None:
        if not isinstance(x, list):
            x = list(x)
        for y in x:
            self.d[y] = self.d.get(y, 0) + 1

    def __iter__(self) -> Iterator[tuple[int, Any]]:
        values = [(v, k) for k, v in self.d.items()]
        yield from sorted(values, reverse=True)


def lines(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """Print line content and count of repeated lines from last command output"""
    if not cluster.last_result:
        print("No results: no command has been run yet")
        return
    h = Histogram()
    for host in cluster.connections:
        job = cluster.last_result.get(host)
        # A failed job's result is the exception, not a CommandResult;
        # an aborted force_tty run has rc 0 but partial output — only a
        # normal completion contributes to the histogram
        if job and job.completed and normal_completion(job.result):
            res = job.result
            # splitlines, not split(b"\n"): stdout keeps its trailing newline,
            # so split() invented a phantom empty final histogram row
            h.add(res.stdout.splitlines())
    for count, line in h:
        print(f"{int(count):6d} - {line.decode(cluster.defaults['character_encoding'], 'replace')}")


def words(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """Print line content and count of repeated words from last command output"""
    if not cluster.last_result:
        print("No results: no command has been run yet")
        return
    h = Histogram()
    for host in cluster.connections:
        job = cluster.last_result.get(host)
        if job and job.completed and normal_completion(job.result):
            res = job.result
            for line in res.stdout.splitlines():
                h.add(line.split())
    for count, line in h:
        print(f"{int(count):6d} - {line.decode(cluster.defaults['character_encoding'], 'replace')}")


star_commands = {"*lines": lines, "*words": words}

if __name__ == "__main__":
    h = Histogram()
    h.add(["a", "b", "a", "c", "a", "a", "A", "boogie", "woogie"])
    print(list(h))
