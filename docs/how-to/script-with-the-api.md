# Script with the API

Use this guide to drive RadSSH from Python.

## Minimal example

```python
from radssh.ssh import Cluster

cluster = Cluster(
    [("huey", None), ("dewey", None), ("louie", None)],
)
try:
    result = cluster.run_command("uptime")
    for host, job in result.items():
        if job.completed and job.result.return_code == 0:
            print(host, "ok")
finally:
    cluster.close_connections()
```

The `Cluster` object is the main entry point. It owns:

- SSH connections (one per host)
- A thread pool to dispatch commands
- Console output formatting
- Logging (session `logdir`)

## Lifecycle

1. Create the cluster (`Cluster([(label, hostname_or_socket), ...])`).
2. `cluster.update_connections()` establishes connections, authenticates, and reports failures.
3. `cluster.run_command(cmd)` issues a command in parallel and returns a dict `{host: JobSummary}`.
4. `cluster.status()` or `cluster.connection_summary()` reports cluster state.
5. `cluster.log_result(logdir)` writes session logs to disk.
6. `cluster.close_connections()` cleans up. Call this when you are done.

## Optional components

### Console

Pass a `RadSSHConsole` instance to the constructor to control output formatting and color:

```python
from radssh.console import RadSSHConsole, monochrome

cluster = Cluster(hosts, console=RadSSHConsole(formatter=monochrome))
```

Defaults to a color-coded console. For every class, method, and signature in this guide, see [Reference → API](../reference/api.md).

### AuthManager

Pass an `AuthManager` for custom credentials. If you omit it, RadSSH prompts for a password.

```python
from radssh.authmgr import AuthManager

auth = AuthManager(default_user="root", auth_file="~/.radssh_auth")
cluster = Cluster(hosts, auth=auth)
```

### Quota and output mode

`*quota` (inside the shell) and constructor `defaults` let you limit runaway commands:

- `quota.time` — seconds of silence before aborting
- `quota.lines` — line cap
- `quota.bytes` — byte cap

## Error handling

`run_command` does not raise on connection failures. `JobSummary.completed` and `JobSummary.result.return_code` tell you the per-host outcome. Any host that fails to connect is skipped for that command.

## Session logs

```python
cluster.log_result(logdir="session_20260101_120000")
```

Writes per-host stdout/stderr and a consolidated `out.log`/`err.log` in the logdir.
