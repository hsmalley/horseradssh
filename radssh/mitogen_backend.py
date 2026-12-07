#
# Copyright (c) 2014, 2016, 2018, 2020 LexisNexis Risk Data Management Inc.
#
# This file is part of the RadSSH software package.
#
# RadSSH is free software, released under the Revised BSD License. You are
# permitted to use, modify, and/or redistribute this software according to
# the terms contained in the file LICENSE.txt
#

"""The optional Mitogen transport back end.

Paramiko (radssh.ssh.ParamikoBackend) stays the default and the floor for
everything. This back end is the per-session opt-in for workloads past the
measured crossover (see docs/explanation/migration-and-roadmap.md), scoped
to exec + streaming: file transfer dials paramiko per host, *tunnel's
own channels and force_tty shells stay paramiko's, and Mitogen's own
sudo/via/kubectl connection methods are unused.

Opt in with `transport_backend=mitogen` (config) or
`Cluster(backend=MitogenBackend())` (API). It needs the optional dependency
(`pip install 'horseradssh[mitogen]'`) and a python3 on each target.

What differs from the paramiko path, in one place:

- Sessions: one persistent python3 interpreter per target, reached through
  one ssh client per target. That is what the back end buys (commands skip
  the handshake) and costs (~6 PID, ~18.4 MB per host on the spike).
  `uses_persistent_session()` is always False here - there is no force_tty
  shell to withhold input from, and initial_input goes to the command's
  stdin directly.
- Host keys: ssh does the verification against known_hosts, mapped from
  StrictHostKeyChecking by host_key_mode(). Mitogen reports one sentence
  for an unrecognized and a mismatching key, so RadSSH's refusal names both
  instead of guessing which happened.
- Authentication: keys (ssh_config IdentityFile, authfile `keyfile|path`)
  and ssh-agent only. There is no password path; a server that asks for one
  fails with a message that says so rather than an opaque auth error.
- Stdin: initial_input is written as the command starts, then stdin closes.
  There is no interactive stdin on this back end.
- Keepalives: ssh's ServerAliveInterval is fixed at connect from the
  `keepalive` setting (0 keeps Mitogen's 15 second default, because the
  broker needs liveness detection). RadSSH's in-command KeepAlive ping is
  paramiko's transport mechanism and does not run here.
- Exit: whatever ends the process stops the broker - normal exit,
  exception, Ctrl-C, SIGTERM, SIGHUP - so the broker's ssh children die
  through its reaper rather than by luck: the spike's SIGTERM'd runs left
  79 orphaned python3 processes on the targets. A SIGKILL cannot be
  handled; cleanup then rides on the orphaned children noticing their
  dead master.
"""

import atexit
import contextlib
import logging
import os
import queue
import signal
import threading
from collections.abc import Sequence
from typing import Any

import mitogen.core
import mitogen.master
import mitogen.ssh
import paramiko

from . import mitogen_target, ssh
from .authmgr import AuthManager
from .known_hosts import HostKeyError
from .streambuffer import StreamBuffer

LOG = logging.getLogger("radssh.mitogen")

# Seconds to wait for the target to acknowledge a command it was asked to
# start. Normally arrives in milliseconds; the bound only keeps a wedged
# target from parking a dispatcher thread forever.
REPLY_TIMEOUT = 10.0

# Mitogen appends ssh_args after its own -o options and omits BatchMode
# whenever it opens a pty for host-key acceptance. A caller's BatchMode=yes
# then becomes the only BatchMode on the command line and kills the
# acceptance prompt before ssh can ask it - it turned RadSSH's accept into a
# refusal twice on the spike. A caller's own known_hosts paths would become
# the files the posture is checked against, and a caller's
# StrictHostKeyChecking is dropped with a warning rather than left to
# precedence (ssh keeps the FIRST value it sees for a keyword, so mitogen's
# own would win anyway). Caller-supplied ssh_args are filtered through this
# set; the options RadSSH sets for a host are built by ssh_options() and
# never pass through the filter.
FORBIDDEN_SSH_OPTIONS = frozenset(
    {
        "batchmode",
        "stricthostkeychecking",
        "userknownhostsfile",
        "globalknownhostsfile",
        "checkhostip",
        "hostkeyalias",
    }
)


def harden_ssh_args(args: Sequence[str]) -> tuple[str, ...]:
    """Drop the -o options that would rewrite RadSSH's host-key posture.

    Accepts both spellings ssh allows (-o Key=Value and -oKey=Value) and
    keeps every other token untouched. The dropped names are logged, so a
    caller who expected an option to apply sees why it did not.
    """
    argv = list(args)
    kept: list[str] = []
    dropped: list[str] = []
    index = 0
    while index < len(argv):
        # arg, not "token": bandit reads a variable named token compared
        # against a literal as a hardcoded credential (B105)
        arg = argv[index]
        consumed = 1
        option = None
        if arg == "-o" and index + 1 < len(argv):
            option = argv[index + 1]
            consumed = 2
        elif arg.startswith("-o") and len(arg) > 2:
            option = arg[2:]
        name = option.partition("=")[0].lower() if option is not None else None
        if name in FORBIDDEN_SSH_OPTIONS:
            dropped.append(str(name))
        else:
            kept.extend(argv[index : index + consumed])
        index += consumed
    if dropped:
        LOG.warning(
            "Ignoring ssh_args option(s) %s - they would override this back end's host-key mode",
            ", ".join(dropped),
        )
    return tuple(kept)


def host_key_mode(sshconfig: dict[str, Any]) -> str:
    """Mitogen's check_host_keys for this host's StrictHostKeyChecking.

    Mitogen/ssh know only ignore, accept, and enforce, and Mitogen answers
    an acceptance prompt itself over a pty. The mapping follows what RadSSH's
    own verification (known_hosts.verify_transport_key) does with the same
    setting, so the posture carries over:

    - yes, ask (the default): enforce. RadSSH refuses a new key when stdin
      is not a terminal, and this back end has no terminal: fail closed
      with the same refusal rather than accept a key nobody confirmed.
    - accept-new, no, off: accept. ssh records a new key and still refuses a
      changed one - RadSSH's weakest mode refuses a conflicting key too.
      These modes need a pty, which Mitogen opens for them.

    "ignore" is never selected: it points ssh's checking at /dev/null and
    would accept a changed key, which no RadSSH mode does.
    """
    strict = str(sshconfig.get("stricthostkeychecking", "ask")).strip().lower()
    if strict in ("accept-new", "no", "off"):
        return "accept"
    return "enforce"


def _option_args(sshconfig: dict[str, Any], pairs: Sequence[tuple[str, str]]) -> list[str]:
    """-o options for the ssh_config keys RadSSH resolved, in the given order.

    A list value (several known_hosts paths) becomes the space-separated
    string ssh takes.
    """
    args: list[str] = []
    for key, option in pairs:
        value = sshconfig.get(key)
        if not value:
            continue
        if isinstance(value, (list, tuple)):
            value = " ".join(str(entry) for entry in value)
        args += ["-o", f"{option}={value}"]
    return args


def _connect_timeout_args(sshconfig: dict[str, Any]) -> list[str]:
    """-o ConnectTimeout, normalized the way connection_worker does it."""
    raw = sshconfig.get("connecttimeout")
    if not raw:
        return []
    try:
        # OpenSSH reads ConnectTimeout 0 as "no timeout"; a 0 here means the
        # same, so it becomes an omitted option rather than ConnectTimeout=0
        seconds = float(raw) or None
    except (TypeError, ValueError) as error:
        LOG.error('Invalid ConnectTimeout value "%s" ignored: %s', raw, error)
        return []
    if seconds is None:
        return []
    return ["-o", f"ConnectTimeout={int(seconds)}"]


def _proxy_args(sshconfig: dict[str, Any]) -> list[str]:
    """ProxyCommand as ssh sees it; ProxyJump refuses, as it does for paramiko."""
    jump = sshconfig.get("proxyjump")
    if jump:
        # connection_worker's exact refusal: a ProxyJump stanza must not
        # silently become a direct connection on either back end
        raise ValueError(
            f"ProxyJump is not supported (configured: {jump}); "
            f"use the equivalent ProxyCommand ssh -W %h:%p {jump}"
        )
    proxy = sshconfig.get("proxycommand")
    if proxy:
        LOG.info('Connecting via ProxyCommand "%s"', proxy)
        return ["-o", f"ProxyCommand={proxy}"]
    return []


def identity_files(sshconfig: dict[str, Any], auth: AuthManager) -> list[str]:
    """Private key paths ssh should be offered, in RadSSH's order.

    ssh_config IdentityFile entries first (what paramiko's authenticate
    tries first), then the authfile `keyfile|path` entries whose path
    AuthManager keeps for a deferred load - but only when IdentitiesOnly
    is off, matching paramiko's own gate on loaded authfile keys. Missing
    files are skipped, as paramiko skips them, and an authfile key that is
    also an IdentityFile reaches ssh as one -i, not two.
    """
    paths = [str(entry) for entry in (sshconfig.get("identityfile") or [])]
    if str(sshconfig.get("identitiesonly", "no")).lower() != "yes":
        paths += [str(entry) for entry in auth.deferred_keys]
    usable = []
    for path in dict.fromkeys(paths):
        expanded = os.path.expanduser(path)
        if os.path.exists(expanded):
            usable.append(expanded)
    return usable


def ssh_options(
    hostname: str,
    port: int,
    username: str,
    sshconfig: dict[str, Any],
    keys: Sequence[str],
    extra_ssh_args: Sequence[str],
    python_path: str,
    keepalive: int,
    *,
    ssh_config: str = "",
) -> dict[str, Any]:
    """Build the kwargs router.ssh() takes for one host.

    Pure function: the ssh_args order matters. Mitogen puts its own -o
    options first, and ssh keeps the FIRST value it sees for a keyword - so
    anything here can only add what mitogen does not set. RadSSH's posture
    therefore rides on mitogen's own check_host_keys argument, never on a
    late -o, and the caller-supplied tokens arrive already hardened
    (harden_ssh_args).

    -F points ssh at the file RadSSH resolved itself (or /dev/null when the
    setting is empty), so the spawned client reads one source of
    configuration: the same one the paramiko path parsed. Left alone, ssh
    would also read ~/.ssh/config, whose Host blocks and IdentityFile
    entries nobody resolved here.
    """
    mode = host_key_mode(sshconfig)
    args = ["-F", ssh_config or "/dev/null"]
    args += _option_args(
        sshconfig,
        (
            ("userknownhostsfile", "UserKnownHostsFile"),
            ("globalknownhostsfile", "GlobalKnownHostsFile"),
        ),
    )
    if mode == "accept":
        # Mitogen implements accept as StrictHostKeyChecking ask plus a pty
        # it answers itself. The ssh_config this -F points at commonly
        # carries BatchMode yes - the scripted pairing with
        # StrictHostKeyChecking no - and BatchMode kills that prompt before
        # ssh can ask it: every accept-mode host then refuses with "Host key
        # verification failed" (criterion 4's defect arriving through -F
        # instead of ssh_args). Command line beats the file, so BatchMode
        # comes back off; mitogen's connect timeout bounds a prompt it
        # cannot answer (a passphrase-protected key with no agent).
        args += ["-o", "BatchMode=no"]
    for key in keys:
        args += ["-i", key]
    args += _proxy_args(sshconfig)
    args += _connect_timeout_args(sshconfig)
    # The algorithm restrictions connection_worker applies to the transport
    args += _option_args(
        sshconfig,
        (("ciphers", "Ciphers"), ("kexalgorithms", "KexAlgorithms"), ("macs", "MACs")),
    )
    args += list(extra_ssh_args)
    # Always on: the broker needs liveness detection even where RadSSH's
    # keepalive setting is 0 (paramiko's transport keepalive is its own
    # mechanism and is off at 0). 0 keeps Mitogen's own 15 second default.
    interval = int(keepalive) or 15
    return {
        "hostname": hostname,
        "port": port,
        "username": username,
        # None means "let ssh use its own defaults": no -i, no IdentitiesOnly
        "identity_file": keys[0] if keys else None,
        "identities_only": str(sshconfig.get("identitiesonly", "no")).lower() == "yes",
        "check_host_keys": mode,
        "python_path": python_path,
        "keepalive_enabled": True,
        "keepalive_interval": interval,
        "keepalive_count": 3,
        "ssh_args": tuple(args),
    }


def translate_connect_error(
    error: BaseException, host: str, sshconfig: dict[str, Any]
) -> BaseException:
    """Map a Mitogen failure onto the exception class RadSSH already classifies.

    Downstream stays honest without new branches: HostKeyError is never
    retried, AuthenticationException is reported as a credential problem, and
    connection-level failures keep the transient classes retryable. The
    messages are RadSSH's - named for the host, with the fix — because what
    Mitogen hands back ("SSH authentication is incorrect", one sentence for
    both host-key failures) names neither.
    """
    if isinstance(error, mitogen.ssh.HostKeyError):
        strict = str(sshconfig.get("stricthostkeychecking", "ask")).strip().lower()
        detail = (
            "ssh reported an unrecognized or mismatching host key. "
            "This back end has no terminal to accept a new key on with "
            "StrictHostKeyChecking=ask, so the connection was refused: record the "
            "key in known_hosts first, set StrictHostKeyChecking=accept-new, or "
            "run this session on the paramiko back end."
            if strict == "ask"
            else f"ssh reported an unrecognized or mismatching key "
            f"(StrictHostKeyChecking={strict}); correct or record the known_hosts "
            "entry for this host. ssh: "
            f"{error}"
        )
        message = f"Host key verification failed for {host}: {detail}"
        LOG.error("Host key verification failed for %s: %s", host, message)
        return HostKeyError(message)
    if isinstance(error, mitogen.ssh.PasswordError):
        if "password was requested" in str(error).lower():
            message = (
                f"SSH password was requested for {host}, and this back end has no "
                "password authentication: use a key or ssh-agent, or run this "
                "session on the paramiko back end."
            )
        else:
            # Mitogen reports this one class for every auth failure
            message = f"SSH authentication failed for {host}: {error}"
        LOG.error("SSH handshake with %s failed: %r", host, message)
        # paramiko's classes are untyped; the annotation keeps this return
        # from counting as Any
        mapped: BaseException = paramiko.AuthenticationException(message)
        return mapped
    if isinstance(error, mitogen.core.TimeoutError):
        # Mitogen's timeout is not the builtin, so is_retryable() would have
        # filed a timed-out handshake as a permanent failure
        return TimeoutError(f"SSH connection to {host} timed out: {error}")
    if isinstance(error, mitogen.core.StreamError):
        # End of file, reset, refused: the transient classes, in RadSSH's
        # words and with the host named
        mapped = paramiko.SSHException(f"SSH connection to {host} failed: {error}")
        return mapped
    return error


def run_command(
    session: MitogenSession,
    host: str,
    cmd: str,
    quota: ssh.Quota,
    streamQ: queue.Queue[Any] | None,
    encoding: str,
    initial_input: str | None,
    abort: threading.Event,
) -> ssh.CommandResult:
    """Run one command on a Mitogen session, streaming as it runs.

    Mirrors ssh.exec_command's contract: output arrives on streamQ as it is
    produced, quota.time bounds silence (not runtime), quota.bytes and
    quota.lines bound the capture, abort stops the command, and the status
    strings are the paramiko path's own so every consumer reads the same
    vocabulary.

    Unlike the paramiko path, a cut is a real cut: the remote process group
    is signalled, instead of relying on the channel close to reach it. That
    only works because the target's call returns as soon as the process
    exists - a context runs one call at a time, so a call that waited for
    the command would block the terminate it is about to need.
    """
    if not session.is_authenticated():
        return ssh.CommandResult(
            command=cmd, return_code=None, status="*** Skipped ***", stdout=b"", stderr=b""
        )
    stdout = StreamBuffer(streamQ, (str(host), False), blocksize=2048, encoding=encoding)
    stderr = StreamBuffer(streamQ, (str(host), True), blocksize=2048, encoding=encoding)
    stdin = initial_input.encode(encoding, "replace") if initial_input else None
    quiet_increment = 0.4
    quiet_time = 0.0
    completion = "*** Complete ***"
    return_code: int | None = None
    code: int | None = None
    failure: str | None = None
    pid: int | None = None
    receiver: Any = None
    try:
        receiver, reply = start_call(session, cmd, stdin)
        # The reply is the pid: the target acknowledges as soon as the
        # process exists, so a start that failed is known before any output
        # could arrive - and the pid is known before the first chunk, so a
        # cut always has something to signal
        pid, failure = read_start(reply)
        while failure is None:
            try:
                chunk = receiver.get(timeout=quiet_increment)
            except mitogen.core.ChannelError:
                # The target closed its sender: the command finished
                break
            except mitogen.core.TimeoutError:
                # Empty push flushes what is queued, as the paramiko path's
                # recv timeout does; the idle clock only advances here
                stdout.push("")
                quiet_time += quiet_increment
            else:
                stream, data = chunk.unpickle()
                quiet_time = 0.0
                if stream == b"rc":
                    code = int(data)
                elif stream == b"error":
                    failure = data.decode("utf-8", "replace")
                else:
                    (stderr if stream == b"stderr" else stdout).push(data)
            if failure is not None:
                break
            if quota.time_exceeded(quiet_time):
                completion = f"*** Time Limit ({quota.time_limit:g}) Reached ***"
                break
            if quota.bytes_exceeded(len(stdout) + len(stderr)):
                completion = f"*** Byte Limit ({int(quota.byte_limit):d}) Reached ***"
                break
            if quota.lines_exceeded(stdout.line_count + stderr.line_count):
                completion = f"*** Line Limit ({int(quota.line_limit):d}) Reached ***"
                break
            if abort.is_set():
                completion = "*** <Ctrl-C> Abort ***"
                break
    except Exception as error:
        # The context died mid-command, or a chunk would not unpickle: keep
        # what was captured under a status that names what broke
        failure = f"{type(error).__name__}: {error}"
        LOG.warning("exec_command aborted for %s: %s", host, failure)
    if failure is None and completion == "*** Complete ***" and code is None:
        # The stream ended without a status: the worker died between its last
        # chunk and the rc, which is a failure the caller must not read as a
        # silent success
        failure = "the target closed the stream without a status"
    if pid is not None and (failure is not None or completion != "*** Complete ***"):
        # A cut or a failure must not leave the command running on the target
        terminate(session, pid)
    if failure is not None:
        completion = f"*** Failed: {failure} ***"
    # A cut or a failure reports no return code, so consumers that trust rc
    # alone never read one as success - as on the paramiko path
    return_code = code if completion == "*** Complete ***" else None
    if receiver is not None:
        receiver.close()
    stdout.close()
    stderr.close()
    # After the closes: a final flush can discard too, and the report must
    # count what the user never saw, exactly as the paramiko path does
    note = ssh.report_discards(host, stdout, stderr, streamQ)
    if note:
        completion = f"{completion}{note}"
    return ssh.CommandResult(
        command=cmd,
        return_code=return_code,
        status=completion,
        stdout=stdout.buffer,
        stderr=stderr.buffer,
    )


def start_call(session: MitogenSession, cmd: str, stdin: bytes | None) -> tuple[Any, Any]:
    """Open the streaming channel and dispatch the target-side call.

    The receiver names its respondent (the target context), so a target that
    dies mid-command delivers a dead message instead of an endless silence.
    """
    receiver = mitogen.core.Receiver(session.router, respondent=session.context)
    reply = session.context.call_async(
        mitogen_target.start_command, cmd, receiver.to_sender(), stdin
    )
    return receiver, reply


def terminate(session: MitogenSession, pid: int) -> None:
    """Signal the command's process group; best effort, never raises."""
    try:
        session.context.call_no_reply(mitogen_target.terminate_group, int(pid))
    except Exception as error:
        LOG.debug("could not terminate pid %d on %s: %s", pid, session.label, error)


def read_start(reply: Any) -> tuple[int | None, str | None]:
    """The pid the target acknowledged, or why the command never started."""
    try:
        return int(reply.get(timeout=REPLY_TIMEOUT).unpickle()), None
    except mitogen.core.TimeoutError:
        # No pid to signal, so the command's fate is unknown rather than
        # "failed but still running"
        return None, "the target did not acknowledge the command"
    except Exception as error:
        return None, f"{type(error).__name__}: {error}"


def _terminate(signum: int, _frame: Any) -> None:
    """SIGTERM/SIGHUP as an exit, so interpreter shutdown runs the hooks.

    The default action for either signal ends the process without atexit,
    leaving the broker's ssh children to outlive it by luck. 128+N is the
    shell's death-by-signal convention.
    """
    raise SystemExit(128 + signum)


class MitogenSession:
    """One target's Mitogen context, on the session surface is_session() reads.

    A Mitogen context only exists once ssh authenticated and the remote
    interpreter booted, so authenticated and connected are the same fact
    here; the disconnect signal (fired by the router when the target or the
    ssh client goes away) ends both.
    """

    def __init__(self, label: str, context: Any, router: Any, username: str, peer: Any) -> None:
        self.label = label
        self.context = context
        self.router = router
        self.username = username
        # What %ssh_version% reports. force_tty never matches it: the
        # seam's apply_force_tty is a no-op here, so no configured id can
        # reach a shell this back end does not have.
        self.remote_version = "Mitogen"
        # peer_address() reads radssh_peer before falling back to getpeername,
        # which a non-paramiko session does not have
        self.radssh_peer = peer
        self.keepalive = 0
        self._connected = True
        self._closed = False
        mitogen.core.listen(context, "disconnect", self._on_disconnect)

    def _on_disconnect(self) -> None:
        self._connected = False

    def is_active(self) -> bool:
        return self._connected

    def is_authenticated(self) -> bool:
        return self._connected and not self._closed

    def set_keepalive(self, interval: int) -> None:
        """Record the session's keepalive setting; ssh's was fixed at connect.

        ssh's ServerAliveInterval cannot be retuned on a running client, and
        update_connections() asks every session for the cluster's value after
        connect, so the requested interval is stored rather than applied.
        """
        self.keepalive = interval

    def get_username(self) -> str:
        return self.username

    def close(self) -> None:
        """Ask the remote interpreter to exit; idempotent."""
        if self._closed:
            return
        self._closed = True
        self._connected = False
        try:
            self.context.shutdown()
        except Exception as error:
            LOG.debug("closing %s: %s", self.label, error)


class MitogenBackend:
    """The optional back end: one persistent python3 per target, over ssh.

    Owns the broker and router every session on this back end shares, and
    counts the sessions it created so back-end-wide resources are released
    only once none are live (a derived cluster shares its parent's back end
    and must not tear down the parent's broker when it closes).
    """

    def __init__(
        self,
        python_path: str = "python3",
        ssh_args: Sequence[str] = (),
        keepalive: int = 0,
        ssh_config: str = "",
    ) -> None:
        self.python_path = python_path
        self.ssh_args = harden_ssh_args(ssh_args)
        self.keepalive = keepalive
        # The ssh_config path RadSSH resolved itself; empty means "no config
        # file", which is passed to ssh as -F /dev/null rather than left to
        # ssh's own default of reading ~/.ssh/config
        self.ssh_config = ssh_config
        self._lock = threading.Lock()
        self._router: Any = None
        self._broker: Any = None
        self._live: set[MitogenSession] = set()
        # Whoever creates the broker owes its teardown. atexit covers every
        # interpreter exit; SIGTERM and SIGHUP, whose default action skips
        # atexit, become exits that reach it.
        atexit.register(self._stop_broker)
        for event in (signal.SIGTERM, signal.SIGHUP):
            # A handler someone else installed owns that signal's policy,
            # and only the main thread can install: a worker-thread
            # construction keeps the atexit cover instead.
            with contextlib.suppress(ValueError):
                if signal.getsignal(event) is signal.SIG_DFL:
                    signal.signal(event, _terminate)

    def _router_for(self) -> Any:
        """The shared router, starting the broker on first use."""
        with self._lock:
            if self._router is None:
                self._broker = mitogen.master.Broker()
                self._router = mitogen.master.Router(self._broker)
            return self._router

    def _stop_broker(self) -> None:
        """Shut the broker down if it is running; idempotent.

        Shutdown closes the ssh children, which is what ends their remote
        interpreters: every remaining straggler is reaped by Mitogen's own
        reaper (SIGTERM, then SIGKILL).
        """
        with self._lock:
            broker, self._broker, self._router = self._broker, None, None
        if broker is not None:
            broker.shutdown()
            broker.join()

    def connect(
        self,
        host: str,
        conn: Any,
        auth: AuthManager,
        sshconfig: dict[str, Any] | None = None,
    ) -> Any:
        """Open a Mitogen session for host (or fall back to paramiko)."""
        sshconfig = sshconfig or {}
        if ssh.is_session(conn):
            # A session lent in from another cluster: adopt it, as the
            # paramiko path reuses an established Transport
            return conn
        if not conn:
            # Same rule as connection_worker: an empty spec dials the label
            conn = str(host)
        if not isinstance(conn, str):
            # A socket: tunnel_connections' direct-tcpip channel, which
            # Mitogen has no equivalent for. That host stays on paramiko -
            # the per-host fallback shape the decision record calls for, and
            # exec dispatches on the session it is handed.
            return ssh.connection_worker(host, conn, auth, sshconfig)
        hostname = str(sshconfig.get("hostname", conn))
        port = int(str(sshconfig.get("port", "22")))
        username = str(sshconfig.get("user") or auth.default_user)
        options = ssh_options(
            hostname,
            port,
            username,
            sshconfig,
            identity_files(sshconfig, auth),
            self.ssh_args,
            self.python_path,
            self.keepalive,
            ssh_config=self.ssh_config,
        )
        router = self._router_for()
        try:
            context = router.ssh(**options)
        except BaseException as error:
            raise translate_connect_error(error, host, sshconfig) from error
        session = MitogenSession(host, context, router, username, (hostname, port))
        with self._lock:
            self._live.add(session)
        return session

    def exec_command(
        self,
        host: str,
        session: Any,
        cmd: str,
        quota: ssh.Quota,
        streamQ: queue.Queue[Any] | None,
        encoding: str = "UTF-8",
        initial_input: str | None = None,
        abort_event: threading.Event | None = None,
    ) -> ssh.CommandResult:
        """Run cmd on session; a paramiko session here takes the paramiko path."""
        if not isinstance(session, MitogenSession):
            # Pure forward: the B601 rationale lives at the real channel call
            return ssh.exec_command(  # nosec B601
                host, session, cmd, quota, streamQ, encoding, initial_input, abort_event
            )
        abort = abort_event if abort_event is not None else ssh.user_abort
        return run_command(session, host, cmd, quota, streamQ, encoding, initial_input, abort)

    def uses_persistent_session(self, session: Any) -> bool:
        """Never for a Mitogen session: there is no force_tty shell to feed."""
        if not isinstance(session, MitogenSession):
            return ssh._uses_persistent_session(session)
        return False

    def close(self, session: Any, signoff: str = "") -> None:
        """Close one session; a paramiko session takes paramiko's close."""
        if not isinstance(session, MitogenSession):
            ssh.close_connection(session, signoff)
            return
        session.close()
        with self._lock:
            self._live.discard(session)
            exhausted = not self._live
        if exhausted:
            self._stop_broker()

    def apply_force_tty(
        self, host: str, session: Any, defaults: dict[str, Any], console: Any
    ) -> None:
        """No-op: force_tty shells are paramiko's (the module's scope note)."""
        return None

    def shutdown(self) -> None:
        """Release the broker once no session on this back end is live."""
        with self._lock:
            exhausted = not self._live
        if exhausted:
            self._stop_broker()
