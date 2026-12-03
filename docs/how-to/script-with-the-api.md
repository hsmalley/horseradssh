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

1. Create the cluster (`Cluster([(label, hostname_or_socket), ...])`). Construction blocks until every connection attempt has been made: the constructor submits the hosts and drains `update_connections()`, so `cluster.status()` is meaningful as soon as `Cluster(...)` returns.
2. `cluster.run_command(cmd)` issues a command in parallel and returns a dict `{host: JobSummary}`.
3. `cluster.status()` or `cluster.connection_summary()` reports cluster state.
4. `cluster.log_result(logdir)` writes session logs to disk.
5. `cluster.close_connections()` cleans up. Call this when you are done.

## Optional components

### Console

Pass a `RadSSHConsole` instance to the constructor to control output formatting and color:

```python
from radssh.console import RadSSHConsole, monochrome

cluster = Cluster(hosts, console=RadSSHConsole(formatter=monochrome))
```

By default the console colorizes when the terminal can render ANSI escapes and falls back to plain text otherwise. For every class, method, and signature in this guide, see [Reference → API](../reference/api.md).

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

`run_command` does not raise on connection failures. `JobSummary.completed` and `JobSummary.result.return_code` tell you the per-host outcome. Any host that fails to connect is skipped for that command. For a normalized record per host — `status` in `ok`/`failed`/`unreachable`, with output, timings, and error text as fields — use `cluster.results()`; see the API reference.

## Session logs

```python
cluster.log_result(logdir="session_20260101_120000")
```

Writes per-host stdout/stderr and a consolidated `out.log`/`err.log` in the logdir.
