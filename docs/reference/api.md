# API reference

Signatures from the shipped `radssh` modules. For behavior and design, see [Explanation → Architecture](../explanation/architecture.md).

## `radssh.ssh.Cluster`

Main entry point for programmatic use.

```python
Cluster(hostlist, auth=None, console=None, mux={}, defaults={}, commandline_options={})
```

| Argument | Description |
|----------|-------------|
| `hostlist` | List of `(label, hostname_or_socket)` pairs. Socket may be `None` (connect by hostname). |
| `auth` | An `AuthManager` for authentication. If omitted, RadSSH prompts. |
| `console` | A `RadSSHConsole`. If omitted, a default color console is created. |
| `mux` | Mux configuration dict, populated by `Cluster.multiplex()` (`radssh/ssh.py:652-662`). Each mux value is addressable as `<label>:<index>` in command templates. |
| `defaults` | Optional merged settings dict. |
| `commandline_options` | Optional `--keyword=value` dict. |

### `run_command(template)`

Issues a command on all enabled, live hosts. Returns `{host: JobSummary}`.

### `status()` / `connection_summary()`

Returns per-host connection state.

### `sftp(src, dst=None, attrs=None)`

Transfer a file to all enabled hosts.

### `close_connections()`

Cleanly disconnect and shut down all sessions.

## `radssh.authmgr.AuthManager`

```python
AuthManager(default_user, auth_file='./.radssh_authfile', include_agent=..., include_userkeys=..., default_password=None, try_auth_none=True)
```

> **Note:** `include_agent` and `include_userkeys` are obsolete parameters — configure OpenSSH via `~/.ssh/config` (`IdentitiesOnly`, `IdentityFile`) instead.

### `authenticate(T, sshconfig={})`

Attempt authentication against a Paramiko transport `T`. Returns the authenticated username, or raises an authentication failure.

### `interactive_password()`

Prompt the user for a password. Used as a fallback.

## `radssh.console.RadSSHConsole`

```python
RadSSHConsole(q=None, formatter=colorizer, retain_recent=0)
```

### `message(message, label='CONSOLE')` / `progress(s)` / `replay_recent(label)`

The queue-driven output formatter.

## `radssh.dispatcher.Dispatcher`

```python
Dispatcher(outQ=None, threadpool_size=100, dynamic_expansion=False)
```

### `submit(handler, *args, **kwargs)` / `wait()` / `async_results(timeout=3)` / `terminate()`

Thread-pool dispatch with a queue-based result channel.

## `radssh.streambuffer.StreamBuffer`

```python
StreamBuffer(queue=None, tag=None, delimiter=b'\n', blocksize=1024, presplit=False, encoding='utf-8')
```

Push/pull line-buffered data with bounded buffer semantics.

## `radssh.pkcs.PKCS_OAEP`

```python
PKCS_OAEP(keyfile='~/.ssh/id_rsa', default_passphrase=None)
```

### `encrypt(plaintext)` / `decrypt(ciphertext)`

RSA-OAEP encrypt (public key) and decrypt (private key). Raises `PKCSError` on failure.

## `radssh.known_hosts.KnownHosts`

```python
KnownHosts(filename=None)
```

Pass a path to read and write a known_hosts file. With no argument, the object holds no entries and `check()` reports every key as unknown.

### `add(hostname, key, hash_hostname=False)` / `load(filename)` / `save(filename)` / `check(hostname, key)`

Reads and writes known_hosts files in OpenSSH format, with per-host, hashed-host, and wildcard matching. `HostKeyEntry.from_line` (`radssh/known_hosts.py:386-395`) parses three key types only: `ssh-rsa`, `ssh-dss`, and `ecdsa-sha2-nistp256`. Any other type raises `UnreadableKey`, and `load()` skips the line with the log message `Skipping unloadable key line (<file>:<line>): <type> ...`. See [Explanation → Host key verification](../explanation/host-key-verification.md#known-limitations).
