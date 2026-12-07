"""Tool dispatch: ``horseradssh <tool>`` behaves as ``python -m radssh.<tool>``.

The console script and the frozen binary share this entry, so a tool word
means the same thing however RadSSH was installed. Dispatch matches the
first command-line word exactly; a host named like a tool (``shell``,
``config``, ...) must therefore not come first - give another host first,
or type the list at the prompt when no arguments are given.

``runpy`` replicates ``python -m``: the module's
``if __name__ == "__main__"`` guard fires, sys.argv slicing matches, and
exit codes pass through. The tool modules are named as strings, which
PyInstaller's static analysis cannot follow - horseradssh.spec lists them
as hidden imports for the frozen build.
"""

import runpy
import sys

TOOLS: dict[str, str] = {
    # Word -> module run as `python -m <module>`. `info` stands for
    # `python -m radssh`, whose module name is not usable as a word.
    "info": "radssh.__main__",
    "shell": "radssh.shell",
    "config": "radssh.config",
    "setup": "radssh.setup",
    "pkcs": "radssh.pkcs",
    "authmgr": "radssh.authmgr",
    "plugins": "radssh.plugins",
}


def main(argv: list[str] | None = None) -> None:
    """Run a tool module for ``horseradssh <tool>``, else the shell.

    ``argv`` is the full command line, program name first; it defaults to
    sys.argv the way an entry point sees it.
    """
    args = list(sys.argv if argv is None else argv)
    tool = TOOLS.get(args[1]) if len(args) > 1 else None
    if tool is None:
        # Shell imported here, not at module level: its chain populates
        # sys.modules with config, pkcs, and authmgr, and runpy would then
        # warn that a tool was "found in sys.modules ... prior to
        # execution" on every `horseradssh config`. Static analysis follows
        # the import at any indent level, so the frozen build still
        # collects it.
        from radssh.shell import radssh_shell_main

        radssh_shell_main()
        return
    sys.argv = [tool, *args[2:]]
    runpy.run_module(tool, run_name="__main__")


if __name__ == "__main__":
    main()
