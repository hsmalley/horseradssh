# How to connect through a jump host

This guide gets you to hosts that only a jump host (bastion) can reach: traffic flows workstation → jump host → target.

RadSSH has two routes. Pick the one that fits where you define your topology:

- **`ssh_config` `ProxyCommand`**—defined once per host in `~/.ssh/config`, honored on every connect.
- **`jump:` host spec**—an in-session route that dials targets through an already-authenticated jump host connection, with no stanza per target.

## Route 1: An `ssh_config` ProxyCommand

Add the target to `~/.ssh/config` with a `ProxyCommand` tunnel:

```text
Host web1.example.com
    HostName web1.example.com
    ProxyCommand ssh -W %h:%p jumpbox.example.com
```

RadSSH passes the stanza's `ProxyCommand` straight to Paramiko, so `horseradssh web1.example.com` works like a direct connection.

`ProxyJump` is deliberately refused—RadSSH names the stanza and stops instead of silently dialing direct. Translate it to the equivalent `ProxyCommand ssh -W %h:%p <jump>` line, which behaves identically.

## Route 2: The `jump` host spec

Type `jump:<jump host>/<target>` wherever RadSSH reads the initial host list—the command line or the destination prompt:

```bash
horseradssh jump:jumpbox.example.com/finaldestination.example.com
```

One jump host, several targets, comma-separated:

```bash
horseradssh jump:jumpbox.example.com/web1,web2,web3
```

What happens, in order:

1. The jump host connects like any other host: host key check, then authentication.
2. For each target, RadSSH opens a `direct-tcpip` channel through that authenticated connection and dials the target through the channel.
3. The pair labels the session entry (`jumpbox.example.com--web1`), so `*info`, `*status`, and `*enable` work on it like any other host.

Know these limits before you rely on the spec:

- **One jump host per spec.** The spec splits at the last `/`. A path like `jump:a/b/c` reads `a/b` as the jump host name and fails to find it—it doesn't chain hops.
- **Both hops use port 22**, and the jump host's sshd must allow TCP forwarding (`AllowTcpForwarding yes`, the OpenSSH default).
- **The spec resolves only in the initial host list.** `*add` takes literal host names and doesn't run the lookup plugins.
- `*jump` prints the jump host's own connection status while the session runs.

## The API equivalent

Two entry points cover the same ground from Python:

```python
from radssh.plugins import jumpbox

# resolves "jump:<jump host>/<target>[,<target>...]" into
# (label, target, channel) triples over the authenticated jump host
routes = jumpbox.lookup("jump:bastion.example.com/web1,web2")

# or build a whole tunneled cluster through one jump label
cluster = base.tunnel_connections(["web1", "web2"], jumpbox="bastion.example.com")
if cluster is None:
    raise SystemExit("jump host is not connected")
```

`tunnel_connections` returns `Cluster | None`: it returns `None` when the jump host has no live transport, so check the result before you use it.

Targets may carry a port (`web1:2200`); a bare IPv6 literal uses the default port.

Both expect the jump host connection to exist first—connect it like any other host before opening routes through it.
