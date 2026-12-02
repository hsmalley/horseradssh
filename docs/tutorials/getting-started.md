# Get started with RadSSH

This tutorial takes you from a clean install to a live parallel session and a completed command. It assumes you have basic command-line familiarity and have never used RadSSH.

You will build the following:

- A verified-installed RadSSH environment
- A real SSH session against three hosts
- A parallel command run across those hosts
- One in-session meta-command (`*info`)

**Time:** about 15 minutes.

## Prerequisites

- Python 3.10 or 3.11 (the plugin loader imports the `imp` module, which Python 3.12 removed, so RadSSH runs without any `*` commands on 3.12 and later)
- `ssh` access to three hosts you control (see the note below)
- `pip`, plus Paramiko 2.7 through 3.x (Paramiko 4 and 5 removed APIs RadSSH calls)

> **Note:** Pick hosts you can authenticate to with the standard OpenSSH config (`~/.ssh/config`) and known-hosts flow. If you do not have three hosts, you can use `localhost` three times — the connections will be the same destination, but the exercise will still teach the flow.

## Step 1: Install RadSSH

From the source tree, install with pip:

```bash
pip install .
```

Constrain Paramiko where your environment offers Paramiko 4 or newer:

```bash
pip install 'paramiko<4'
```

Verify the installation. Run `python -m radssh` (not `python -m radssh.shell`). You should see a summary of RadSSH and its dependencies (Paramiko, netaddr, cryptography, Python version, environment), followed by capacity checks for concurrent files and threads:

```text
RadSSH Runtime Information Report
Package RadSSH 1.3.0 from (.../radssh/__init__.py)
  Using Paramiko  2.x from ...
  ...
```

If anything reports errors, resolve them before continuing — see the [installation how-to](../how-to/install.md). On Paramiko 4 or 5, `python -m radssh` itself raises `AttributeError` (`__version_info__` was removed); use `python -c "import radssh.plugins; print('plugins import OK')"` as the check there instead.

## Step 2: Confirm host key trust

By default, RadSSH does not trust a host whose key is not already in your `~/.ssh/known_hosts`: it prompts you to accept the key on first contact (the `StrictHostKeyChecking` value from `~/.ssh/config` selects `ask`, `yes`, or `no`; the default is `ask`). Like the OpenSSH client, it relies on that file to establish trust.

- Either run `ssh <host>` once for each host to refresh `~/.ssh/known_hosts`, or
- Configure a different host-key handling mode (see the [host key explanation](../explanation/host-key-verification.md)).

If you do not want to touch `~/.ssh/known_hosts`, RadSSH reads OpenSSH config from `~/.ssh/config`. The supported `StrictHostKeyChecking` and `UserKnownHostsFile` settings there are honored.

## Step 3: Start a session

Run the shell against three hosts:

```bash
python -m radssh.shell huey dewey louie
```

You will be prompted for a password if you do not have keys or a running `ssh-agent`. Once the connections complete, the **RadSSH $** prompt appears. The connection line of `.`, `O`, and `X` characters reports progress:

- **`.`** — connected and authenticated
- **`O`** — connected, but authentication failed
- **`X`** — network connection failed

> **Tip:** If you have a single host (or your cluster is configured to start in `*tty` mode), `auto_tty=on` in the config will launch you straight into the `*tty` plugin instead of the prompt. Note that `auto_tty` is documented but missing from the shipped defaults, so add it to your settings file first — reading it without that entry raises `KeyError` (see [Reference → Configuration settings](../reference/config-settings.md)).

## Step 4: Inspect the cluster

At the prompt, run `*info`. You will see the list of hosts with elapsed connect/auth time, the authenticated username, and the remote IP. Problem hosts appear at the bottom with the specific reason they failed (unknown host, auth failure, timeout).

```text
RadSSH $ *info
*** Cluster Status ***
     dewey : (  0.210s) Authenticated as paul to 10.176.156.25
      huey : (  0.151s) Authenticated as paul to 10.176.156.26
     louie : (  0.313s) Authenticated as paul to 10.173.217.15
```

Use this command often. It is the fastest way to check the state of the cluster.

## Step 5: Run a parallel command

Enter a command at the prompt. The shell runs it on every live (connected, authenticated, enabled) host:

```text
RadSSH $ uptime
[louie] 13:51  up 512 days,  2:07, 0 users, load averages: 2.15 2.10 2.09
[huey]  13:36:22 up 29 days,  1:41,  8 users,  load average: 0.00, 0.00, 0.00
[dewey]  13:36:23 up 29 days,  2:42,  1 user,  load average: 0.00, 0.01, 0.05
```

Each line is prefixed with the host label. The shell skips failed hosts without a message (the `*info` report is the source of truth).

## Step 6: Use a meta-command

Any line starting with `*` is intercepted by RadSSH rather than dispatched to remote hosts. Try:

- `*status` — summary of the most recently run command (return code, execution time, per host)
- `*result` — prints the full output of the most recent command from the buffer
- `*help` — lists every available `*command` (built-in and from loaded plugins)

## Step 7: Exit cleanly

Type `*exit` to exit from the shell. (`exit` alone runs the command `exit` on every host and reports results — it does not exit the RadSSH session.)

```text
RadSSH $ *exit
Shell exiting
```

## What you built

You have a verified RadSSH install, a session connected to multiple hosts, a parallel command, a meta-command, and a clean exit.

## Next steps

- [Install how-to](../how-to/install.md) — for production or virtual-env installation
- [Customize configuration](../how-to/customize-configuration.md) — to set up your own settings
- [Reference → StarCommands](../reference/star-commands.md) — for the full meta-command catalog
- [Explanation → Architecture](../explanation/architecture.md) — for how the pieces fit together
