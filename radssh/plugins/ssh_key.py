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

"""Update ~/.ssh/authorized_keys file to add (if missing) a public key"""

import getpass
import os
import socket
from typing import Any

from radssh.authmgr import _importKey


def push_key(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """Use RadSSH facility to push out a public key into ~/.ssh/authorized_keys"""
    if not args:
        # prompt for key file
        keyfile = input("Enter location of PRIVATE key [~/.ssh/id_rsa]: ")
        if not keyfile:
            keyfile = "~/.ssh/id_rsa"
    else:
        keyfile = args[0]
    # Use _importKey() to read the private key for RSA or DSA keys (may be
    # passphrase protected). Once loaded, use the get_base64 and get_name()
    # calls to get reliable public key data. Avoids having to validate pubkey
    # data by itself, and ensures that the pubkey that we push out is exactly
    # the counterpart to the private key file that the user specified.
    try:
        k = _importKey(os.path.expanduser(keyfile))
    except OSError as e:
        # _importKey raises for a missing/unreadable file by design (an
        # environment problem); report it like the bad-key return below
        print(f"Cannot use key {keyfile}: {e}")
        return
    if isinstance(k, Exception):
        # _importKey returns the exception rather than raising (the
        # deferred table stores the object); calling k.get_name() on it
        # raised AttributeError instead of reporting the bad key
        print(f"Cannot use key {keyfile}: {k}")
        return

    # Use grep to determine if the key is already in place
    # Only echo (with append) to file if it is not present
    cluster.run_command(
        f'grep -q "^{k.get_name()} {k.get_base64()}" .ssh/authorized_keys || echo "{k.get_name()} {k.get_base64()} {getpass.getuser()}@{socket.gethostname()}" >> .ssh/authorized_keys'
    )


star_commands = {"*pushkey": push_key}
