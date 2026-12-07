# API reference

Signatures from the shipped `radssh` modules. For behavior and design, see [Explanation → Architecture](../explanation/architecture.md).

## `radssh.ssh.CommandResult`

Container for one command's outcome; `run_command` jobs return it as `job.result`. Fields set by the dispatcher: `command`, `return_code`, `stdout`, `stderr`, `status`.

## `radssh.ssh.Cluster`

Main entry point for programmatic use.

```python
Cluster(hostlist, auth=None, console=None, mux=None, defaults=None, backend=None)
```

| Argument   | Description                                                                                                                                                                                                                                                                                                                               |
| ---------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `hostlist` | List of `(label, hostname_or_socket)` pairs. Socket may be `None` (connect by hostname).                                                                                                                                                                                                                                                  |
| `auth`     | An `AuthManager` for authentication. If omitted, `Cluster` creates one from environment defaults (`config.default_username()`: `$SSH_USER`, `$USER`, `$USERNAME`, then the OS-reported login) and `./.radssh_authfile`.                                                                                                                   |
| `console`  | A `RadSSHConsole`. If omitted, RadSSH builds a console with default colors.                                                                                                                                                                                                                                                               |
| `mux`      | Multiplexing configuration dict, populated by `Cluster.multiplex()`. Each mux value is addressable as `<label>:<index>` in command templates.                                                                                                                                                                                             |
| `defaults` | Optional settings dict. Any key you omit is filled from the built-in defaults, so a partial dict works; keys you supply win. The dict you pass is copied—RadSSH never writes into it.                                                                                                                                                     |
| `backend`  | A `TransportBackend`. Omit it to use `ParamikoBackend`, the default; pass another to route the session's transport work elsewhere - the protocol in `radssh/ssh.py` documents what a back end provides. Decision record: [Migration and roadmap](../explanation/migration-and-roadmap.md#optional-transport-back-end-decided-2026-12-07). |

> **Concurrency:** Run one `Cluster` execution call at a time. `run_command`, `sftp`, and star commands such as `*get` and `*push` share the cluster's pending-job table; overlapping calls steal each other's results and corrupt the ordered-output bookkeeping. Thread-safe as documented today: `Dispatcher.submit`, `AuthManager.authenticate` and its key/password tables, `known_hosts.load`, and the console queue. `close_connections` ends the cluster—don't race it against new work.

### `run_command(template, initial_input=None)`

Issues a command on all enabled, live hosts. Returns `{host: JobSummary}`. `initial_input`, when given, is written to each command's stdin as the session opens—it feeds prompts such as `sudo -S` on hosts without a tty. it's not sent to hosts on a persistent `force_tty` session (their line discipline would echo it back); those get a console message instead.

### `results()`

Maps `last_result` through `HostResult.from_job`, returning `{host: HostResult}`—empty before the first command runs. Hosts that weren't connected, were disabled, or prepared an empty command during the run are absent, exactly as in `last_result`. Collectors that need completeness iterate their own target list and add `HostResult.unreachable(host)` entries.

### `settings(**overrides)`

Context manager that applies temporary overrides and restores the earlier values on exit—also when the block raises. Names are cluster attributes (`output_mode`, `ordered_placeholder`, `chunk_size`, `chunk_delay`, and others) or dotted paths into them (`quota.time_limit`, passed as `**{"quota.time_limit": 5}` since it's not a valid keyword). An unknown name raises before anything is applied, so a block never runs against a half-applied override.

```python
with cluster.settings(output_mode="off"):
    cluster.run_command("noisy command")
```

### `update_connections()`

Pull completed transport creations into the connections dict.

### `unhealthy_connections(transient_only=False)`

Return the labels whose connection isn't established, or isn't live. `transient_only=True` narrows the set to failures another attempt could fix, so a caller doesn't hammer a host that rejected our credentials or whose host key conflicts—those need a human, not a retry.

### `retry()`

Reconnect the hosts `unhealthy_connections(transient_only=True)` names, using the cluster's existing `AuthManager`, and return counts: `attempted`, `recovered`, `still_down`, and `blocked`. `blocked` holds the unhealthy hosts a retry can't fix; they're reported, not dialed. Credentials and host keys are untouched by design—the API equivalent of the shell's `*retry`.

### `failure_reasons()`

Return `{reason class: count}` for hosts that never came up: `NotAuthenticated`, `ConnectionClosed`, or the exception type name. At fleet size "12 nodes failed to connect" isn't actionable; whether they're end-of-file errors or refusals says whether the fleet is still booting or actually down. The shell prints this as its `Reasons:` connect line.

### `reauth(user)`

Reconnect and reauthenticate to hosts in the cluster that aren't already established.

### `prep_command(cmd, target)`

Preprocess the command line for one target host: expands `%host%`, `%ip%`, and other `%var%` constructs.

### `get_ssh_config(label, connection_spec=None)`

Return the SSH config dict for one host: the `~/.ssh/config` lookup for `label` (or `connection_spec`), with an explicit `user@host:port` overriding the file's `user` and `port`. This is the dict `Cluster` passes to the transport on connect and on reconnect.

### `log_result(logdir=None, command_header=True, encoding='UTF-8')`

Save `last_result` content to a log directory, one file per host.

### `enable(enable_list=None)`

Enable exactly the hosts matching the name/wildcard/network/IP-glob patterns; all other connections move to the disabled set. With no argument, enable every host.

### `locate(s)`

Look up a cluster entry by connection key (keys may be an IP address object, not a string); returns the key or `None`.

### `tunnel_connections(hostlist, jumpbox=None)`

Build a new `Cluster` whose connections run through an already-connected jump host, opening a `direct-tcpip` channel per target. `jumpbox` names the jump host's label; with no argument it uses the cluster's first connection. Returns `None` when that jump host has no live transport, so check the result before you use it. See [How-to → Connect through a jump host](../how-to/connect-through-a-jump-host.md).

### `multiplex(mux_command='echo /mnt/gluster-brick*')`

Run `mux_command` across the cluster and build a new `Cluster` from hosts that succeeded, with each host's output as its mux data.

### `status()` / `connection_summary()`

Returns per-host connection state.

### `sftp(src, dst=None, attrs=None)`

Transfer a file to all enabled hosts.

### `close_connections()`

Cleanly disconnect all sessions, then stop the dispatcher's worker threads. The cluster is finished afterward: `submit()` refuses new work. Call this when you are done.

## `radssh.authmgr.AuthManager`

```python
AuthManager(
    default_user=None,
    auth_file="./.radssh_authfile",
    default_password=None,
    try_auth_none=True,
)
```

> **Note:** The API default `auth_file='./.radssh_authfile'` differs from the shell's `authfile` setting, which defaults to `~/.radssh_auth`. Agent and user-key inclusion are configured via `~/.ssh/config` (`IdentitiesOnly`, `IdentityFile`) instead—the removed `include_agent`/`include_userkeys` parameters never controlled them. The same split applies to `try_auth_none`: the API default is `True`, while the shell's `try_auth_none` setting ships `off`, so a shell session skips the auth-none probe an API `Cluster` sends unless you change one of them.

### `authenticate(T, sshconfig=None)`

Try to authenticate against a Paramiko transport `T`. Returns a truthy value on success—`True` from the auth_none probe, or the credential (key or password) that authenticated—and a falsy value when every offered method fails.

## `radssh.console.RadSSHConsole`

```python
RadSSHConsole(q=None, formatter=None, retain_recent=0)
```

With the default `formatter=None`, the console picks `colorizer` when American National Standards Institute (ANSI) escapes render on stdout (a terminal, `TERM` not `dumb`, `NO_COLOR` unset) and `monochrome` otherwise. If you pass a formatter, the console uses it as given.

### `message(message, label='CONSOLE')` / `progress(s)` / `replay_recent(label)` / `status(message)`

The queue-driven output formatter. `status(message)` sets the console (titlebar) status message.

### `radssh.console.user_input(prompt)`

Module-level helper: prompt for a line of input with console access serialized by a mutex.

## `radssh.dispatcher.Dispatcher`

```python
Dispatcher(outQ=None, threadpool_size=100)
```

### `submit(handler, *args, **kwargs)` / `wait()` / `async_results(timeout=3)` / `terminate()`

Thread-pool dispatch with a queue-based result channel. `async_results(timeout=3)` polls for results in seconds and raises `UnfinishedJobs` if the queue stalls.

### `radssh.dispatcher.JobSummary`

Per-job record returned as `{host: JobSummary}`: fields `job_id`, `result` (the `CommandResult`), `completed` (bool), `start_time`, `end_time` (epoch seconds), `thread_name`.

### `radssh.dispatcher.UnfinishedJobs`

Exception raised by `async_results()` when results stop arriving from the queue; carries `remaining` and `total` as its constructor args and the message `Waiting on <remaining> of <total> results`.

## `radssh.results.HostResult`

Frozen per-host record: the result model for scripts and the [deferred MCP server](../explanation/migration-and-roadmap.md#deferred-work-and-known-gaps). Built from a `(host, JobSummary)` pair with `HostResult.from_job(host, job)`; the wire types are unchanged.

| Field         | Meaning                                                                                                  |
| ------------- | -------------------------------------------------------------------------------------------------------- |
| `host`        | Target label                                                                                             |
| `status`      | `ok`, `failed`, or `unreachable`                                                                         |
| `command`     | Command as prepared for the host; empty for a job that raised before producing one                       |
| `return_code` | Remote exit status, or `None` when none was obtained (job raised, aborted, or never started)             |
| `stdout`      | Captured output as bytes; a `str` result (SFTP transfer note) is encoded                                 |
| `stderr`      | Captured error output as bytes                                                                           |
| `start_time`  | Epoch seconds from the `JobSummary`; `None` on `unreachable()` records                                   |
| `end_time`    | Epoch seconds from the `JobSummary`; `None` on `unreachable()` records                                   |
| `detail`      | `exec_command`'s completion marker as-is (`*** Complete ***`, quota aborts, Ctrl-C, and similar endings) |
| `error`       | Exception text when the job itself raised                                                                |

`ok` is a property: `status == "ok"`.

Derivation rules (`from_job`):

- Job raised → `failed`; `error` holds `repr(exception)`; `return_code` `None`.
- Job completed → `ok` only when `detail` starts with one of `exec_command`'s normal completion markers (`*** Complete ***`, `*** Returned To Prompt ***`, `*** Presumed Complete ***`) **and** `return_code == 0`; otherwise `failed`. The check fails closed: a completion marker added to `exec_command` later maps to `failed` until it's added to `radssh.results.NORMAL_COMPLETIONS`.
- `HostResult.unreachable(host, command="")` builds the record for a target that never ran.

**`force_tty` note:** persistent sessions have no exit status; `exec_command` assumes `return_code = 0`. `ok` on such a host means "went quiet with an assumed 0"—`detail` says how the session ended.

## `radssh.streambuffer.StreamBuffer`

```python
StreamBuffer(
    queue=None, tag=None, delimiter=b"\n", blocksize=1024, presplit=False, encoding="utf-8"
)
```

Push line-buffered data into the queue with bounded-buffer semantics; `close()` flushes the remainder and keeps the raw buffer byte-exact.

## `radssh.pkcs.PKCS_OAEP`

```python
PKCS_OAEP(keyfile="~/.ssh/id_rsa", default_passphrase=None, oaep_hash="sha256")
```

`oaep_hash` is `"sha256"` (the default, what `PKCSOAEP256` AuthFile lines hold) or `"sha1"` (legacy `PKCSOAEP` lines). An unknown value raises `PKCSError` on first use.

### `encrypt(plaintext)` / `decrypt(ciphertext)`

Encrypt and decrypt with RSA-OAEP, the Optimal Asymmetric Encryption Padding (OAEP) scheme over RSA keys: encrypt uses the public key and decrypt the private key. Raises `PKCSError` on failure.

### `encrypt_binary(blob)` / `decrypt_binary(blob)`

Same operations on raw bytes, returning binary ciphertext/plaintext instead of Base64 strings. Raises `PKCSError` on failure.

## `radssh.known_hosts.KnownHosts`

```python
KnownHosts(filename=None)
```

Pass a path to read and write a known_hosts file. With no argument, the object holds no entries and `matching_keys()` yields nothing.

### `add(hostname, key, hash_hostname=False)` / `load(filename)` / `save(filename=None)` / `matching_keys(hostname, port=22)`

Reads and writes known_hosts files in OpenSSH format, with per-host, hashed-host, and wildcard matching. `save()` writes to `filename` (or the file the object loaded) and preserves original lines. `matching_keys()` yields every `HostKeyEntry` matching a hostname, honoring negation entries; non-default ports use the `[host]:port` form. `HostKeyEntry.from_line` parses `ssh-rsa`, `ssh-ed25519`, every `ecdsa-sha2-nistp*` curve, OpenSSH certificate lines (`*-cert-v01@openssh.com`), and `ssh-dss` where the installed Paramiko still ships the Digital Signature Algorithm (DSA) key class. Any other type raises `UnreadableKey`, and `load()` skips the line with the log message `Skipping unloadable key line (<file>:<line>): <line> [<reason>]`. See [Explanation → Host key verification](../explanation/host-key-verification.md#known-limitations).
