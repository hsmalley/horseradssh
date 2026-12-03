# Architecture

RadSSH is a layered Python package built on Paramiko, because the protocol work—transport, authentication, and channels—is Paramiko's job. The layers move from SSH transport up to the interactive shell.

## Layer diagram

```text
┌──────────────────────────────────────────────┐
│ radssh.shell.py                              │  interactive prompt, history, command listeners
├──────────────────────────────────────────────┤
│ radssh.ssh.Cluster                           │  orchestrates connections, dispatch, logging
├──────────────────────────────────────────────┤
│ radssh.authmgr.AuthManager (+ radssh.pkcs)   │  authentication: keys, agent, passwords, AuthFile
│ radssh.known_hosts.KnownHosts                │  host key trust (OpenSSH-compatible)
├──────────────────────────────────────────────┤
│ radssh.dispatcher.Dispatcher                 │  thread pool, queue-based results
├──────────────────────────────────────────────┤
│ radssh.streambuffer.StreamBuffer             │  line-buffered output per host
├──────────────────────────────────────────────┤
│ radssh.console.RadSSHConsole                 │  color-coded, single-console output formatter
└──────────────────────────────────────────────┘
        ▲ Paramiko (SSH transport)
```

## Core concepts

### Cluster

The `Cluster` is the main object. It owns:

- One SSH transport per host (or a connection to a jumpbox for tunneling)
- A thread pool for dispatching commands in parallel
- Console output via a single background thread
- Session logging to a `logdir`

### Dispatcher

The thread pool. Submits jobs with a queue, collects results, and exposes `async_results` for the shell to poll.

### StreamBuffer

Line-buffering per host. Pushed output is parsed into lines, buffered, and handed to the console for formatting.

### Console

Queue-driven formatter. Each host gets a color tag. Output can be `stream`, `ordered`, or `off`. For the classes behind each layer, see [Reference → API](../reference/api.md).

### AuthManager

Authentication is a separate concern from the connection. `AuthManager` enumerates candidate credentials (keys, agent, passwords, AuthFile) and tries them in order. A failure on one host doesn't affect the others.

### KnownHosts

Host key verification is OpenSSH-compatible: `~/.ssh/known_hosts` is consulted with StrictHostKeyChecking semantics from `~/.ssh/config`.

## Session lifecycle

1. Shell starts: loads settings (defaults, system file, user file, command line), then loads plugins.
2. `Cluster` is created: it reads `~/.ssh/config`, submits one connection job per host, and drains `update_connections()`—connection, authentication, host key verification.
3. The interactive loop reads commands and submits one dispatch per host.
4. Output flows to the console in real time (or per-host when ordered).
5. On exit, `close_connections()` disconnects, and the session logs are written.

## Plugin model

Plugins load at shell startup. Each is a Python module with optional `init`, `lookup`, `command_listener`, or `star_commands`. See [Explanation → Plugin architecture](plugin-architecture.md). The design rationale for each layer is in [Design principles](design-principles.md).
