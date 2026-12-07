"""PyInstaller entry point for the horseradssh frozen binary.

All behavior lives in ``radssh.cli``: with no recognized tool word this
starts the shell (the console-script spelling of ``radssh.shell:radssh_
shell_main``), and ``horseradssh <tool> ...`` runs the same module
``python -m radssh.<tool> ...`` would - a frozen binary ships no
interpreter to ``-m`` with.

Build knowledge lives in horseradssh.spec: the plugin trees ship as data
files because radssh/shell.py discovers them by listing
<package_dir>/plugins at runtime, and the tool modules are hidden
imports because static analysis cannot follow runpy's string arguments.
"""

from radssh.cli import main

if __name__ == "__main__":
    main()
