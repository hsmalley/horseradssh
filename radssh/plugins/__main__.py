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
RadSSH Plugins Manager Module
=============================

Runnable via ```python -m radssh.plugins```

Utility program to install or list available plugins.
"""

import os
import shutil
import sys
import warnings

import radssh
import radssh.plugins


def usage() -> None:
    print("Usage:")
    print("    python -m radssh.plugins list [directory] ...")
    print("    python -m radssh.plugins install [plugin_file|directory] ...")


def install(plugin: str, dest: str) -> None:
    """
    Install a single plugin module
    """
    # discover_plugin warns and returns (None, None, {}) for a module it
    # could not load. The old comment said "Install anyway (may consider
    # blocking)" - copying broken code onto the startup path was never the
    # offer (R19): a module that fails discovery is refused, with why.
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        radssh.plugins.discover_plugin(plugin)
    for warning in caught:
        if issubclass(warning.category, RuntimeWarning):
            print(f"Not installing {plugin}: {warning.message}")
            return
    try:
        shutil.copy(plugin, dest)
        print("Installed plugin:", plugin)
    except Exception as e:
        print("Unable to install:", plugin)
        print(repr(e))


def install_plugins(*args: str) -> None:
    if not args:
        print("Nothing to install")
        return
    # The user's own plugin directory, not site-packages: a uv-managed or
    # system install is not writable in steady state, and code shipped by
    # the package should not mix with code added later (R19)
    install_dir = os.path.expanduser("~/.radssh/plugins")
    os.makedirs(install_dir, mode=0o700, exist_ok=True)
    print("Installing plugins into", install_dir)
    print(f'Add "{install_dir}" to the plugins setting to load them at startup')
    for x in args:
        if os.path.isdir(x):
            for plugin in sorted(os.listdir(x)):
                install(os.path.join(x, plugin), install_dir)
        elif os.path.isfile(x):
            install(os.path.abspath(x), install_dir)
        else:
            print("Skipping:", x, "(is not directory or file)")


def list_plugins(*args: str) -> None:
    # *args is a tuple; the no-argument default lands in a local
    dirs = list(args) or [os.path.dirname(radssh.plugins.__file__)]
    for d in dirs:
        print("Plugins in", d)
        try:
            entries = sorted(os.listdir(d))
        except OSError:
            # a configured plugins dir that was never created: name it
            # and move on instead of raising out of the listing
            print("    (directory not found)")
            continue
        for src in entries:
            if src.endswith(".py") and not src.startswith("__"):
                try:
                    init, lookup, cmds = radssh.plugins.discover_plugin(os.path.join(d, src))
                    print("    ", src)
                    if init:
                        print("        plugin has init() function")
                    if lookup:
                        print("        plugin has lookup() function")
                    if cmds:
                        print(f"        plugin defines {len(cmds):d} *commands")
                        for name, cmd in cmds.items():
                            print(f"            {name} - {cmd.synopsis}")
                except Exception as e:
                    print("    ", src)
                    print(f"         *** Error loading plugin: [{src}] ***")
                    print("        ", repr(e))
                print()


subcommands = {"list": list_plugins, "install": install_plugins}


if __name__ == "__main__":
    print("RadSSH Plugin Manager")
    if len(sys.argv) < 2 or sys.argv[1] not in subcommands:
        usage()
        sys.exit(1)
    subcommands[sys.argv[1]](*sys.argv[2:])
