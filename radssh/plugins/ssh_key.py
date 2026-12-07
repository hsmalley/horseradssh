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
import shlex
import socket
from typing import Any

from radssh.authmgr import _importKey
from radssh.console import user_input


def push_key(cluster: Any, logdir: str | None, cmd: str, *args: str) -> None:
    """Use RadSSH facility to push out a public key into ~/.ssh/authorized_keys"""
    if not args:
        # prompt for key file
        keyfile = user_input("Enter location of PRIVATE key [~/.ssh/id_rsa]: ")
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

    # Ensure the directory first: ~/.ssh may not exist on a fresh host and
    # BOTH the grep and the append fail without it (mkdir -p + chmod 700 is
    # also what OpenSSH StrictModes expects). The grep matches an
    # options-prefixed entry ("from=... ssh-rsa AAAA...") as well, so a key
    # installed with options is not appended twice.
    key_id = f"{k.get_name()} {k.get_base64()}"
    # shlex.quote: the comment embeds the local user and hostname, and a
    # quote, $, or backtick in either would be evaluated by the REMOTE shell
    # inside the command's double quotes
    comment = shlex.quote(f"{getpass.getuser()}@{socket.gethostname()}")
    cluster.run_command(
        f"mkdir -p .ssh && chmod 700 .ssh && "
        f'(grep -q -e "^{key_id}" -e " {key_id}" .ssh/authorized_keys '
        f' || echo "{key_id}" {comment} >> .ssh/authorized_keys)'
    )


star_commands = {"*pushkey": push_key}
