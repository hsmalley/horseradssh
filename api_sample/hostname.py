"""
NetTest Module
==============

Use RadSSH API to connect to several hosts, run 'hostname',
and report on any issues via syslog and stdout.

The basics involve building a list of hosts to connect to, and
an AuthManager to handle the user login (either by password or
by SSH key). These are used to build a RadSSH Cluster object
that can be used to inspect the status of the connections, run
arbitrary command line(s), and programmatic access to the command
results (in addition to streaming stdout/stderr to the console).

This can be used as a template for developing customized scripts
that leverage RadSSH, if the general purpose radssh.shell module
is too interactive.
"""

import os
import socket
import sys
import syslog

from radssh.authmgr import AuthManager
from radssh.console import RadSSHConsole
from radssh.ssh import Cluster

if len(sys.argv) < 2:
    print(f"Usage: {sys.argv[0]} [--password=<password> ] host1 [...]")
    sys.exit(1)

# Setup stuff that the shell module would
# Password precedence: RADSSH_PASSWORD (kept out of `ps` and shell history),
# then the --password= argv convenience (visible in `ps`, shell history, and
# CI logs - avoid it), else prompt without echo
password = os.environ.get("RADSSH_PASSWORD", "")
socket.setdefaulttimeout(10)

hosts = sys.argv[1:]

if hosts[0].startswith("--password="):
    # Convenience only: argv leaks to `ps`, shell history, and CI logs
    password = hosts[0][11:]
    hosts = hosts[1:]

if not password:
    from radssh.console import user_password

    password = user_password("Login password: ")

# Create an AuthManager to do login with password only
login = AuthManager("root", default_password=password)

# Create a Console for streaming the results of running command output
# This can be suppressed via the console.quiet() call
console = RadSSHConsole()

# Create a list of tuples for the connections
# Leave the 2nd element as None to let RadSSH do the socket connections
connections = [(x, None) for x in hosts]

print("\nConnecting...")
C = Cluster(connections, login, console=console)
for host, status in C.status():
    print(f"{str(host):>14} : {status}")

# Cluster connections and authentications established
# Use the run_command to execute just about any command line
print("\nRunning a command")
C.run_command("hostname")

# All hosts have finished (or were skipped)
# We can access the cluster last_result to post-process the results

print("\nCommand post-processing")
# results() normalizes each job into a HostResult: status is "ok",
# "failed", or "unreachable", and detail holds exec_command's completion
# marker — the only truth-teller on a force_tty host, whose return code
# is always 0
for host, record in C.results().items():
    if record.ok:
        print(record.stdout.decode("utf-8", "replace"))
    else:
        detail = record.error or record.detail or f"return code {record.return_code}"
        print(f"{host}: {record.status} - {detail}")
        syslog.syslog(syslog.LOG_ERR, f"{host} - {record.status}: {detail}")
