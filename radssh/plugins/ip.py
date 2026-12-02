#
# Copyright (c) 2014, 2016, 2018, 2020 LexisNexis Risk Data Management Inc.
#
# This file is part of the RadSSH software package.
#
# RadSSH is free software, released under the Revised BSD License.
# You are permitted to use, modify, and redsitribute this software
# according to the Revised BSD License, a copy of which should be
# included with the distribution as file LICENSE.txt
#

"""IP Lookup Plugin"""

from radssh.ipmatch import glob_addresses, parse_address, parse_network

# Lookup function for plugins
# Return an iterator if we accept responsibility, or None to pass


def lookup(name):
    """Handle address, CIDR network, and fourth-octet glob notation"""
    try:
        return __generator([parse_address(name)])
    except ValueError:
        pass

    try:
        return __generator(parse_network(name))
    except ValueError:
        pass

    try:
        # materialize eagerly: rejection must raise here, not on iteration
        return __generator(list(glob_addresses(name)))
    except ValueError:
        pass

    return None


def __generator(x):
    """Pass back 3-tuple (label, host, socket) - socket is None to defer actual connection til later"""
    for item in x:
        yield (item, str(item), None)
