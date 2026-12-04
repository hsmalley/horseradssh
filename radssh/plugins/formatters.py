#
# Copyright (c) 2018, 2020 LexisNexis Risk Data Management Inc.
#
# This file is part of the RadSSH software package.
#
# RadSSH is free software, released under the Revised BSD License.
# You are permitted to use, modify, and redistribute this software
# according to the Revised BSD License, a copy of which should be
# included with the distribution as file LICENSE.txt
#

"""
Customizable RadSSH Console formatter module:
Allow plugins to provide formatter function(s) to supplement the
basic monochrome and colorizer formatters included as defaults.

This module can be copied and customized, and loaded as a RadSSH
plugin with an arbitrary name, and multiple formatter functions.

To enable custom formatter, set "shell.console=formatters.ansi256"
"""

import re
import shutil
import zlib
from collections.abc import Iterator
from typing import Any

# See: http://misc.flogisoft.com/bash/tip_colors_and_formatting
# Grab a broad range of colors that avoid the muddled dark on dark contrast
palette = list(range(20, 230))


def ansi256(tag: tuple[Any, bool], text: str) -> Iterator[str]:
    """ANSI 256 colorized output with semi-restricted palette"""
    label, hilight = tag
    # crc32, not hash(): str.__hash__ is randomized per process
    # (PYTHONHASHSEED) - the same host must keep its color across sessions
    color = palette[zlib.crc32(str(label).encode()) % len(palette)]
    for line in text.split("\n"):
        if hilight:
            yield f"\033[1;38;5;{int(color)}m[{label}] {line}\033[0m\n"
        else:
            yield f"\033[38;5;{int(color)}m[{label}] {line}\033[0m\n"


def ansi256_rj(tag: tuple[Any, bool], text: str) -> Iterator[str]:
    """ANSI 256 colorized output, with host label right-justified"""
    label, hilight = tag
    # ip.lookup keys clusters by ipaddress objects (no __len__): formatting
    # must not crash console_thread on every line
    label = str(label)
    # shutil, not a raw ioctl: hand-unpacking winsize mis-sized the buffer
    # and raised where nothing caught it, killing console_thread per line
    width = shutil.get_terminal_size((80, 24)).columns

    color = palette[zlib.crc32(str(label).encode()) % len(palette)]
    for line in text.split("\n"):
        wide_line = line.ljust(width - len(label) - 2, " ")
        if hilight:
            yield f"\033[1;38;5;{int(color)}m{wide_line}[{label}]\033[0m\n"
        else:
            yield f"\033[38;5;{int(color)}m{wide_line}[{label}]\033[0m\n"


def ip_hash(hstr0: str) -> int:
    """Improved hashing when dealing with consecutive IP addresses"""
    hstr1 = re.sub("[^0-9]", ".", hstr0)
    hstr2 = hstr1.replace(".", "0")
    hstr = hstr2[-3:]
    hval = int(hstr)
    return hval


def ip_colorizer(tag: tuple[Any, bool], text: str) -> Iterator[str]:
    """Alternative ANSI colorized output - ensure that IP address ranges cycle colors more uniformly"""
    # Copied from standard colorizer, but with a custom hash function
    label, hilight = tag
    color = 1 + ip_hash(str(label)) % 7
    for line in text.split("\n"):
        if hilight:
            yield f"\033[30;4{int(color)}m[{label}]\033[0;1;3{int(color)}m {line}\033[0m\n"
        else:
            yield f"\033[3{int(color)}m[{label}] {line}\033[0m\n"
