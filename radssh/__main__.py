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
RadSSH Main Module
==================

Rather than defaulting to running a RadSSH Shell session, this main module
just reports on version information on RadSSH itself, and the strict dependent
modules. This information list should be included in any bug reports.

It also runs a few basic limit checks to determine the maximum concurrent
threads and open file handles for the runtime environment. These two limits
factor into the maximum number of simultaneous connections that RadSSH
can manage.
"""

import os
import platform
import sys
import threading
import time
from typing import Any, cast

import cryptography
import paramiko

import radssh

# cryptography (a Paramiko dependency since Paramiko 2) provides the
# backend reported below; paramiko.__version_info__ is gone in Paramiko
# 4+ and no longer consulted anywhere.


def start_thread(event: threading.Event) -> threading.Thread:
    """
    Start a thread that waits on a given event, then terminates.
    Used for determining how many threads can be successfully
    started before Python or OS reaches an upper limit.
    """

    def dummy_thread(event: threading.Event) -> None:
        """
        Simply wait on event to keep thread active.
        """
        event.wait()

    t = threading.Thread(target=dummy_thread, args=(event,))
    t.start()
    return t


def linux_distribution_info() -> tuple[str, ...] | None:
    """Best-effort (name, version, id) tuple from the optional distro module.

    Returns None when distro is not installed, when it no longer provides
    linux_distribution() (deprecated since distro 1.8 and scheduled for
    removal), or when the lookup itself fails - the diagnostic command must
    not crash over a cosmetic detail.
    """
    try:
        import distro
    except ImportError:
        return None
    getter = getattr(distro, "linux_distribution", None)
    if getter is None:
        return None
    try:
        return cast(tuple[str, ...] | None, getter())
    except Exception:
        return None


if __name__ == "__main__":
    print("RadSSH Runtime Information Report")
    print(f"Package RadSSH {radssh.version} from ({radssh.__file__})")
    # Dependent modules - Print version and location
    print("  Using Paramiko ", paramiko.__version__, "from", paramiko.__file__)
    print("  Using", cryptography.__name__, cryptography.__version__, "from", cryptography.__file__)
    print()

    # Runtime environment info
    print(f"Python {platform.python_version()} ({platform.python_implementation()})")
    print("Running on", platform.system(), platform.release(), f"[{platform.node()}]")
    if platform.system() == "Linux":
        # Use distro if available for details, otherwise fallback to platform.platform
        distro_info = linux_distribution_info()
        if distro_info and distro_info[0]:
            detail = "/".join(fld for fld in distro_info[1:] if fld)
            print(f"  {distro_info[0]} ({detail})")
        else:
            print(f"  {platform.platform()}")
    print("Encoding for stdout:", sys.stdout.encoding)

    # Test runtime limits of open files and threads
    print("\nChecking runtime limits...")
    # Bare annotation: the list holds file handles first, then threads
    lim: list[Any] = []
    t0 = time.time()
    try:
        for _x in range(10000):
            # The point of this loop is to hold the handles open until the
            # finally block closes them — a context manager measures nothing
            lim.append(open(os.devnull))  # noqa: SIM115
    except Exception as e:
        print(f"  System is able to open a maximum of {len(lim):d} concurrent files")
        print(f"    Attempting to open file #{len(lim) + 1:d} reported ({repr(e)})")
    else:
        print(f"  System is able to open at least {len(lim):d} concurrent files")
    finally:
        t1 = time.time()
        print("  File check completed in %f seconds\n" % (t1 - t0))
        while lim:
            lim.pop().close()
    t0 = time.time()
    kill_threads = threading.Event()
    try:
        for _x in range(10000):
            lim.append(start_thread(kill_threads))
    except Exception as e:
        print(f"  System is able to run {len(lim):d} concurrent threads")
        print(f"    Attempting to start thread #{len(lim) + 1:d} reported ({repr(e)})")
    else:
        print(f"  System is able to run at least {len(lim):d} concurrent threads")
    finally:
        t1 = time.time()
        print("  Thread check completed in %f seconds\n" % (t1 - t0))
        kill_threads.set()
        while lim:
            lim.pop().join()
    print("End of runtime check")
