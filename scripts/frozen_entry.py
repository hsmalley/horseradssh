"""PyInstaller entry point for the horseradssh frozen binary.

Thin shim only: the console script declared in pyproject.toml resolves to
radssh.shell:radssh_shell_main, and PyInstaller needs a script file to start
from. Plugin sources ship as data files (see the build command in the
README or CI) because radssh/shell.py discovers them by listing
<package_dir>/plugins at runtime.
"""

from radssh.shell import radssh_shell_main

if __name__ == "__main__":
    radssh_shell_main()
