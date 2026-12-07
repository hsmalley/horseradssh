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

"""IP Lookup Plugin"""

import ipaddress
from collections.abc import Iterable, Iterator

from radssh.ipmatch import glob_addresses, parse_address, parse_network

# A network bigger than this is refused instead of expanded. The /16 boundary
# itself (65,536 hosts) still expands - tests/test_ipmatch.py pins that -
# while past it, 10.0.0.0/8 would build 16M connection tuples before the
# first connect attempt, hanging the shell on a fat-fingered CIDR (far past
# a sane session; max_threads defaults to 120).
MAX_NETWORK_HOSTS = 1 << 16

# Lookup function for plugins
# Return an iterator if we accept responsibility, or None to pass


def lookup(
    name: str,
) -> Iterator[tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, str, None]] | None:
    """Handle address, CIDR network, and fourth-octet glob notation"""
    try:
        return __generator([parse_address(name)])
    except ValueError:
        pass

    try:
        network = parse_network(name)
    except ValueError:
        network = None
    if network is not None:
        if network.num_addresses > MAX_NETWORK_HOSTS:
            print(
                f"Refusing {name}: {network.num_addresses} addresses exceeds the "
                f"{MAX_NETWORK_HOSTS} limit; use a smaller range or list the hosts"
            )
            # None lets the remaining lookup plugins have a turn (a hostname,
            # for example) instead of committing to the expansion
            return None
        return __generator(network)

    try:
        # materialize eagerly: rejection must raise here, not on iteration
        return __generator(list(glob_addresses(name)))
    except ValueError:
        pass

    return None


def __generator(
    x: Iterable[ipaddress.IPv4Address | ipaddress.IPv6Address],
) -> Iterator[tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, str, None]]:
    """Pass back 3-tuple (label, host, socket) - socket is None to defer actual connection til later"""
    for item in x:
        yield (item, str(item), None)
