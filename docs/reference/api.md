# API reference

Signatures from the shipped `radssh` modules. For behavior and design, see [Explanation → Architecture](../explanation/architecture.md).

## `radssh.ssh.CommandResult`

Container for one command's outcome; `run_command` jobs return it as `job.result`. Fields set by the dispatcher: `command`, `return_code`, `stdout`, `stderr`, `status` (`radssh/ssh.py:96-103`).

## `radssh.ssh.Cluster`

Main entry point for programmatic use.

```python
Cluster(hostlist, auth=None, console=None, mux={}, defaults={}, commandline_options={})
```

| Argument              | Description                                                                                                                                                                     |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `hostlist`            | List of `(label, hostname_or_socket)` pairs. Socket may be `None` (connect by hostname).                                                                                        |
| `auth`                | An `AuthManager` for authentication. If omitted, RadSSH prompts.                                                                                                                |
| `console`             | A `RadSSHConsole`. If omitted, RadSSH creates a default color console.                                                                                                          |
| `mux`                 | Multiplexing (`mux`) configuration dict, populated by `Cluster.multiplex()` (`radssh/ssh.py:652-662`). Each mux value is addressable as `<label>:<index>` in command templates. |
| `defaults`            | Optional merged settings dict.                                                                                                                                                  |
| `commandline_options` | Optional `--keyword=value` dict.                                                                                                                                                |

### `run_command(template)`

Issues a command on all enabled, live hosts. Returns `{host: JobSummary}`.

### `update_connections()`

Pull completed transport creations into the connections dict (`radssh/ssh.py:497`).

### `reauth(user)`

Reconnect and reauthenticate to hosts in the cluster that are not already established (`radssh/ssh.py:559`).

### `prep_command(cmd, target)`

Preprocess the command line for one target host: expands `%host%`, `%ip%`, and other `%var%` constructs (`radssh/ssh.py:710`).

### `log_result(logdir=None, command_header=True, encoding='UTF-8')`

Save `last_result` content to a log directory, one file per host (`radssh/ssh.py:823`).

### `enable(enable_list=None)`

Enable exactly the hosts matching the name/wildcard/network/IP-glob patterns; all other connections move to the disabled set. With no argument, enable every host (`radssh/ssh.py:664`).

### `locate(s)`

Look up a cluster entry by connection key (keys may be an IP address object, not a string); returns the key or `None` (`radssh/ssh.py:936`).

### `multiplex(mux_command='echo /mnt/gluster-brick*')`

Run `mux_command` across the cluster and build a new `Cluster` from hosts that succeeded, with each host's output as its mux data (`radssh/ssh.py:652`).

### `status()` / `connection_summary()`

Returns per-host connection state.

### `sftp(src, dst=None, attrs=None)`

Transfer a file to all enabled hosts.

### `close_connections()`

Cleanly disconnect and shut down all sessions.

## `radssh.authmgr.AuthManager`

```python
AuthManager(
    default_user,
    auth_file="./.radssh_authfile",
    include_agent=...,
    include_userkeys=...,
    default_password=None,
    try_auth_none=True,
)
```

> **Note:** The API default `auth_file='./.radssh_authfile'` differs from the shell's `authfile` setting, which defaults to `~/.radssh_auth`. `include_agent` and `include_userkeys` are obsolete parameters — configure OpenSSH via `~/.ssh/config` (`IdentitiesOnly`, `IdentityFile`) instead.

### `authenticate(T, sshconfig={})`

Attempt authentication against a Paramiko transport `T`. Returns the authenticated username, or raises an authentication failure.

### `interactive_password()`

Prompts for a password (fallback when key/agent auth fails).

## `radssh.console.RadSSHConsole`

```python
RadSSHConsole(q=None, formatter=colorizer, retain_recent=0)
```

### `message(message, label='CONSOLE')` / `progress(s)` / `replay_recent(label)` / `status(message)`

The queue-driven output formatter. `status(message)` sets the console (titlebar) status message.

### `radssh.console.user_input(prompt)`

Module-level helper: prompt for a line of input with console access serialized by a mutex (`radssh/console.py:32`).

## `radssh.dispatcher.Dispatcher`

```python
Dispatcher(outQ=None, threadpool_size=100, dynamic_expansion=False)
```

### `submit(handler, *args, **kwargs)` / `wait()` / `async_results(timeout=3)` / `terminate()`

Thread-pool dispatch with a queue-based result channel. `async_results(timeout=3)` polls for results in seconds and raises `UnfinishedJobs` if the queue stalls.

### `radssh.dispatcher.JobSummary`

Per-job record returned as `{host: JobSummary}`: fields `job_id`, `result` (the `CommandResult`), `completed` (bool), `start_time`, `end_time` (epoch seconds), `thread_name` (`radssh/dispatcher.py:31-45`).

### `radssh.dispatcher.UnfinishedJobs`

Exception raised by `async_results()` when the result queue stalls; carries `remaining` and `total` as its constructor args and the message `Waiting on <remaining> of <total> results` (`radssh/dispatcher.py:22-26`).

## `radssh.streambuffer.StreamBuffer`

```python
StreamBuffer(
    queue=None, tag=None, delimiter=b"\n", blocksize=1024, presplit=False, encoding="utf-8"
)
```

Push/pull line-buffered data with bounded buffer semantics.

## `radssh.pkcs.PKCS_OAEP`

```python
PKCS_OAEP(keyfile="~/.ssh/id_rsa", default_passphrase=None)
```

### `encrypt(plaintext)` / `decrypt(ciphertext)`

RSA-OAEP encrypt (public key) and decrypt (private key). Raises `PKCSError` on failure.

### `encrypt_binary(blob)` / `decrypt_binary(blob)`

Same operations on raw bytes, returning binary ciphertext/plaintext instead of Base64 strings (`radssh/pkcs.py:153,164`). Raises `PKCSError` on failure.

## `radssh.known_hosts.KnownHosts`

```python
KnownHosts(filename=None)
```

Pass a path to read and write a known_hosts file. With no argument, the object holds no entries and `check()` reports every key as unknown.

### `add(hostname, key, hash_hostname=False)` / `load(filename)` / `save(filename=None)` / `check(hostname, key)` / `matching_keys(hostname, port=22)`

Reads and writes known_hosts files in OpenSSH format, with per-host, hashed-host, and wildcard matching. `save()` writes to `filename` (or the file the object loaded) and preserves original lines. `matching_keys()` yields every `HostKeyEntry` matching a hostname, honoring negation entries; non-default ports use the `[host]:port` form. `HostKeyEntry.from_line` (`radssh/known_hosts.py:386-395`) parses three key types only: `ssh-rsa`, `ssh-dss`, and `ecdsa-sha2-nistp256`. Any other type raises `UnreadableKey`, and `load()` skips the line with the log message `Skipping unloadable key line (<file>:<line>): <type> ...`. See [Explanation → Host key verification](../explanation/host-key-verification.md#known-limitations).
