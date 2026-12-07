# How to script with the API

This guide shows you how to drive RadSSH from Python.

## Minimal example

```python
from radssh.ssh import Cluster

cluster = Cluster(
    [("huey", None), ("dewey", None), ("louie", None)],
)
try:
    cluster.run_command("uptime")
    # results() normalizes the raw jobs into one record per host:
    # status is "ok", "failed", or "unreachable"
    for host, record in cluster.results().items():
        print(host, record.status, record.return_code, record.detail)
finally:
    cluster.close_connections()
```

`api_sample/hostname.py` in the repository is a fuller template. It reports connection status and per-host results, logs failures to syslog, and reads the password from `RADSSH_PASSWORD` or a no-echo prompt.

The `Cluster` object is the main entry point. It owns:

- SSH connections (one per host)
- A thread pool to dispatch commands
- Console output formatting
- Logging (session `logdir`)

## Lifecycle

1. Create the cluster (`Cluster([(label, hostname_or_socket), ...])`). Construction blocks until every connection has been tried: the constructor submits the hosts and drains `update_connections()`, so `cluster.status()` is meaningful as soon as `Cluster(...)` returns.
2. `cluster.run_command(cmd)` issues a command in parallel and returns a dict `{host: JobSummary}`.
3. `cluster.status()` or `cluster.connection_summary()` reports cluster state.
4. `cluster.log_result(logdir)` writes session logs to disk.
5. `cluster.close_connections()` cleans up. Call this when you are done. Skipping it leaves the cluster's daemon output threads writing to stdout while the interpreter shuts down, which can crash Python at exit. `Cluster` is also a context manager, so `with Cluster(...) as cluster:` closes on the way out.

## Optional components

### Console

Pass a `RadSSHConsole` instance to the constructor to control output formatting and color:

```python
from radssh.console import RadSSHConsole, monochrome

cluster = Cluster(hosts, console=RadSSHConsole(formatter=monochrome))
```

By default the console colorizes when the terminal can render American National Standards Institute (ANSI) escapes and falls back to plain text otherwise. For every class, method, and signature in this guide, see [Reference → API](../reference/api.md).

### AuthManager

Pass an `AuthManager` for custom credentials. If you omit it, `Cluster` builds one from environment defaults, and you're prompted for a password only if authentication needs one.

```python
from radssh.authmgr import AuthManager

auth = AuthManager(default_user="root", auth_file="~/.radssh_auth")
cluster = Cluster(hosts, auth=auth)
```

### Quota and output mode

`*quota` (inside the shell) and constructor `defaults` let you limit runaway commands:

- `quota.time`—seconds of silence before aborting
- `quota.lines`—line cap
- `quota.bytes`—byte cap

## Error handling

`run_command` doesn't raise on connection failures; it returns `{host: JobSummary}`. Read outcomes through `cluster.results()`: each `HostResult` carries `status` (`ok` / `failed` / `unreachable`), `return_code`, `detail` (exec_command's completion marker), output as bytes, timings, and `error` text when the job itself raised. The status fails closed—a `force_tty` host always reports return code 0, so `detail` is what tells you how the run ended. The raw `JobSummary.completed` and `job.result.return_code` fields are there when you need the wire types, but `return_code == 0` alone isn't a success test. See [Reference → API](../reference/api.md) for the derivation rules.

## Run without a terminal

Scripted runs (cron, CI, systemd) have no terminal to answer prompts, and this API has two prompts: the host-key confirmation and the interactive password prompt. Prepare for both before you start:

- **Host keys:** a first connection to a new host needs confirmation. Either connect once from a terminal to accept the key, or pre-populate known_hosts and set `stricthostkeychecking` in `ssh_config`. `yes` refuses unknown keys instead of prompting. `no` accepts new keys without asking (weigh that trust trade-off deliberately). The default `ask` prompts. When stdin isn't a terminal and a prompt would fire, the job fails with an error that names the host, the key fingerprint, and this recipe.
- **Passwords:** set `batchmode` to `yes` in `ssh_config` to disable interactive password prompts, and supply credentials ahead of time: an entry in the auth file, `AuthManager.add_password()`, or your key material.

With both prepared, `run_command` never blocks waiting for input: every outcome comes back through `cluster.results()` as the error-handling section describes.

## Session logs

```python
cluster.log_result(logdir="session_20260101_120000")
```

Writes per-host stdout/stderr and a combined `out.log`/`err.log` in the logdir.
