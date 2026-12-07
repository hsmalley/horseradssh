#
# Copyright (c) 2014, 2016, 2018, 2020 LexisNexis Risk Data Management Inc.
#
# This file is part of the RadSSH software package.
#
# RadSSH is free software, released under the Revised BSD License.
# You are permitted to use, modify, and redistribute this software
# according to the Revised BSD License, a copy of which should be
# included with the distribution as file LICENSE.txt
#

"""
RadSSH Module
Simplified Paramiko interface for managing clustered SSH interaction
"""

import contextlib
import fnmatch
import getpass
import hashlib
import ipaddress
import logging
import os
import queue
import random
import re
import shlex
import socket
import subprocess  # nosec B404
import threading
import time
import uuid
from collections.abc import Iterable, Iterator, Sequence
from types import TracebackType
from typing import Any, Protocol

import paramiko

from . import config, known_hosts
from .authmgr import AuthManager
from .console import RadSSHConsole, new_console_queue, user_input, user_password
from .dispatcher import Dispatcher, UnfinishedJobs
from .ipmatch import glob_addresses, parse_address, parse_network, peer_address
from .keepalive import KeepAlive, ServerNotResponding
from .results import NORMAL_COMPLETIONS, HostResult, safe_host_component
from .streambuffer import StreamBuffer

# Fallback abort event for direct exec_command callers. Cluster.run_command
# checks its own per-cluster event (Cluster.user_abort), so a Ctrl-C in one
# cluster cannot abort another cluster's in-flight commands in the same
# process (*get, multiplex(), tunnel_connections(), the jumpbox plugin).
user_abort = threading.Event()

# CSI (colors, cursor moves, erasure) and OSC (window titles, BEL- or
# ST-terminated): what force_tty sessions emit into tagged log lines
FILTER_TTY_ATTRS_RE = re.compile(
    rb"\x1b\[[0-9;?]*[@-~]"  # CSI: parameter bytes, then a final byte
    rb"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC: content up to BEL or ST
)

# Map ssh_config LogLevel names to Python logging module levels. The two
# vocabularies overlap but do not line up: sshd's INFO is genuinely
# verbose in OpenSSH terms, so it maps to Python WARNING here. RadSSH's
# own loglevel setting never reaches this table - get_ssh_config()
# resolves it to a Python level (see resolve_loglevel) before injection.
sshconfig_loglevels = {
    # NOTSET (0) would mean "inherit from parent", not "silence": QUIET
    # must sit above CRITICAL to actually suppress the channel
    "QUIET": logging.CRITICAL + 1,
    "FATAL": logging.CRITICAL,
    "CRITICAL": logging.CRITICAL,
    "ERROR": logging.ERROR,
    "WARNING": logging.WARNING,
    "INFO": logging.WARNING,
    "VERBOSE": logging.INFO,
    "DEBUG": logging.DEBUG,
    "DEBUG1": logging.DEBUG,
    "DEBUG2": logging.DEBUG,
    "DEBUG3": logging.DEBUG,
}


def resolve_loglevel(value: Any) -> int | None:
    """Python logging level for a LogLevel value; None when unrecognized.

    Two sources feed this: ssh_config's LogLevel (OpenSSH vocabulary,
    mapped through sshconfig_loglevels) and RadSSH's own loglevel setting,
    which get_ssh_config() pre-resolves to a digit string - OpenSSH's
    LogLevel is never numeric, so digits unambiguously mean "already a
    Python level" and loglevel=INFO means logging.INFO on the channel.
    """
    text = str(value)
    if text.isdigit():
        return int(text)
    return sshconfig_loglevels.get(text.upper())


def is_retryable(exc: BaseException) -> bool:
    """True when another connect attempt could plausibly succeed.

    Only the transient classes: the peer or the network went away mid-handshake
    (EOF, reset, refused, timeout, banner-level SSHException). Credential
    rejections and host key failures are excluded on purpose - retrying those
    hides a real problem while hammering the server, and at fleet scale a retry
    storm is its own outage. A name that does not resolve (socket.gaierror) is
    also excluded: retrying DNS failures mostly just repeats the typo.
    """
    if isinstance(exc, (known_hosts.HostKeyError, paramiko.AuthenticationException)):
        return False
    if isinstance(exc, (ConnectionError, TimeoutError, EOFError)):
        return True
    return isinstance(exc, paramiko.SSHException)


# HostKeyAlgorithms fallback when known_hosts holds no key for the host:
# ed25519 first, then ecdsa. Never ssh-rsa: OpenSSH 8.8 disabled SHA-1 host
# signatures, and a first-ever (TOFU) record should not start from the
# weakest type offered - a legacy host with only RSA keys needs an explicit
# HostKeyAlgorithms setting in ssh_config, same as modern OpenSSH. Never
# ssh-dss either: Paramiko 4+ removed DSSKey, so offering it would request a
# key type we cannot verify.
DEFAULT_HOSTKEY_ALGORITHMS = "ssh-ed25519,ecdsa-sha2-nistp256"

# Upper bound on the close_connections() drain: long enough for a force_tty
# signoff and a transport close at the shell's 30s socket timeout, short
# enough that a job parked on an interactive prompt (API callers who never
# set socket.setdefaulttimeout) cannot hold the session open at shutdown.
CLOSE_DRAIN_TIMEOUT = 30.0

# Session variable names (%name%): one class, shared by *vars validation
# and prep_command's scan so a name one accepts the other substitutes.
# They used to disagree - *vars accepted any %...% while the scan was
# %[a-zA-Z_]+%, so %host1% could be defined yet was sent to the remote
# host literally.
USER_VAR_PATTERN = re.compile(r"%[a-zA-Z0-9_]+%")

# known_hosts records every RSA host key as ssh-rsa, but SHA-1 host
# signatures are disabled in OpenSSH 8.8+ and absent from paramiko's
# defaults - offering only the recorded name leaves no common algorithm
# and negotiation fails. Widen to the SHA-2 variants (same key blob, so
# the entry still verifies); ssh-rsa stays last for pre-7.2 sshd.
RSA_HOSTKEY_ALGORITHMS = ("rsa-sha2-512", "rsa-sha2-256", "ssh-rsa")


def hostkey_algorithms_from(keys: Iterable[Any]) -> list[str]:
    """Host-key algorithms to advertise for known_hosts entries `keys`.

    The entry types in known_hosts order, deduplicated; an ssh-rsa entry
    expands to RSA_HOSTKEY_ALGORITHMS (see there).
    """
    preferred: list[str] = []
    for entry in keys:
        name = entry.key.get_name()
        for candidate in RSA_HOSTKEY_ALGORITHMS if name == "ssh-rsa" else (name,):
            if candidate not in preferred:
                preferred.append(candidate)
    return preferred


# What Cluster.enable()'s pattern matching can resolve to: a parsed network,
# a set of parsed addresses from an IP glob, or neither (name wildcard).
_IpPattern = (
    ipaddress.IPv4Network
    | ipaddress.IPv6Network
    | set[ipaddress.IPv4Address | ipaddress.IPv6Address]
)


def filter_tty_attrs(line: bytes) -> bytes:
    """Strip ANSI CSI/OSC escape sequences (colors, cursor moves, titles)."""
    return FILTER_TTY_ATTRS_RE.sub(b"", line)


def split_host_port(spec: str, default_port: int = 22) -> tuple[str, int]:
    """(host, port) from a tunnel target given as "host" or "host:port".

    Exactly one colon separates host from port: a bare IPv6 literal carries
    several and passes through untouched on the default port (bracketed
    "[::1]:2200" is not supported here).
    """
    if spec.count(":") == 1:
        host, _, port = spec.partition(":")
        if host and port.isdigit():
            return host, int(port)
    return spec, default_port


# Per-host output cap shipped as the default: 4 MiB keeps one chatty host
# from ballooning the session (N hosts times this is the worst case - 4 GiB
# at the assumed 1,000) while sitting above any legitimate single-command
# text output. 0 opts back out to unbounded.
DEFAULT_BYTE_LIMIT = 4 * 1024 * 1024


class Quota:
    """Quota values for auto-termination of in-flight commands"""

    def __init__(self, defaults: dict[str, Any] | None = None) -> None:
        if defaults is None:
            defaults = {}
        # Numeric settings arrive as strings from config files and as real
        # numbers from API callers; a bad value warns and falls back to the
        # default instead of raising before the first connection is tried.
        # quota.time is fractional, matching what *quota sets at runtime.
        self.time_limit = config.parse_float(defaults.get("quota.time", 0), "quota.time")
        # The explicit fallback on the parse keeps a non-numeric value from
        # dropping to unlimited: a typo in the config must not silently
        # disable the memory bound
        self.byte_limit = config.parse_int(
            defaults.get("quota.bytes", DEFAULT_BYTE_LIMIT), "quota.bytes", DEFAULT_BYTE_LIMIT
        )
        self.line_limit = config.parse_int(defaults.get("quota.lines", 0), "quota.lines")

    def time_exceeded(self, idle_time: float) -> bool:
        # idle_time, not elapsed wall time: exec_command passes quiet_time -
        # the seconds since the last output - so quota.time bounds silence,
        # not total runtime
        return bool(self.time_limit and idle_time > self.time_limit)

    def bytes_exceeded(self, bytes: int) -> bool:
        return bool(self.byte_limit and bytes > self.byte_limit)

    def lines_exceeded(self, lines: int) -> bool:
        return bool(self.line_limit and lines > self.line_limit)


class CommandResult:
    """One command's outcome: stdout/stderr are bytes for every consumer."""

    def __init__(
        self,
        command: str,
        return_code: int | None,
        status: str,
        stdout: bytes,
        stderr: bytes,
    ) -> None:
        # Bytes contract enforced at construction (log_result, *grep, *lines,
        # HostResult all read bytes): a producer that formats a str fails
        # here, naming the field, instead of raising TypeError in a consumer
        # three calls later.
        for name, value in (("stdout", stdout), ("stderr", stderr)):
            if not isinstance(value, bytes):
                raise TypeError(f"CommandResult.{name} must be bytes, not {type(value).__name__}")
        self.command = command
        self.return_code = return_code
        self.status = status
        self.stdout = stdout
        self.stderr = stderr

    def __repr__(self) -> str:
        return f'{self.status} "{self.command}" : [{self.return_code}]'


class Chunker:
    """Allow list of host connections to be chunkified into sublists"""

    def __init__(self, grouping: int | None = 10, delay: int = 30) -> None:
        self.data: list[list[Any]] = [[]]
        self.grouping = grouping
        self.delay = delay

    def add(self, *args: Any) -> None:
        for x in args:
            if self.grouping and len(self.data[-1]) >= self.grouping:
                self.data.append([])
            self.data[-1].append(x)

    def __len__(self) -> int:
        return sum([len(x) for x in self.data])

    def __iter__(self) -> Iterator[list[Any]]:
        for x in self.data[:-1]:
            yield x
            if self.delay:
                try:
                    time.sleep(self.delay)
                except KeyboardInterrupt:
                    # Re-raise: swallowing it printed one line per chunk and
                    # kept the batch running, so the caller's two-press
                    # abort never saw the interrupt at all
                    print("<Ctrl-C> in chunk mode delay")
                    raise
        # Yield the last one without adding a delay, since it is the last
        yield self.data[-1]


def run_local_command(
    original_name: str,
    remote_hostname: str,
    port: int | str,
    remote_username: str,
    sshconfig: dict[str, Any],
) -> None:
    """
    Handle preparing command line to run on connecting to remote host. This
    includes doing possible substitutions that are not done by Paramiko's
    ssh_config, as they involve connection specific values that are not known
    at the time of original lookup.

    Runs BEFORE authentication (connection_worker invokes it right after the
    socket is up); OpenSSH runs LocalCommand after the session is established,
    so a LocalCommand assuming an authenticated session behaves differently.
    """
    if sshconfig.get("permitlocalcommand", "no") != "yes":
        return
    cmd = sshconfig.get("localcommand")
    if not cmd:
        return
    if "%" in cmd:
        translations = {
            "%d": os.path.expanduser("~"),
            "%h": remote_hostname,
            "%l": socket.gethostname(),
            "%n": original_name,
            "%p": str(port),
            "%r": sshconfig.get("user", remote_username),
            # getlogin() needs a controlling terminal and raises ENOTTY under
            # cron, systemd, containers, and CI runners - env/pwd lookup
            # covers every context the shell runs in
            "%u": getpass.getuser(),
            "%C": hashlib.sha1(
                (
                    socket.gethostname()
                    + remote_hostname
                    + str(port)
                    + sshconfig.get("user", remote_username)
                ).encode("UTF8"),
                usedforsecurity=False,
            ).hexdigest(),
        }
        for token, subst in translations.items():
            cmd = cmd.replace(token, subst)
    logging.getLogger("radssh").info(
        'Executing LocalCommand "%s" for connection to %s', cmd, original_name
    )
    # Self-inflicted harm if this never returns...
    # Bandit B603: LocalCommand is the operator's own ssh_config value,
    # executed on purpose; split() keeps it off the shell here
    p = subprocess.Popen(shlex.split(cmd))  # nosec B603
    logging.getLogger("radssh").debug(
        'LocalCommand "%s" completed with return code %d', cmd, p.wait()
    )


def limit_transport_algorithms(
    sshconfig: dict[str, Any], transport: Any, setting: str, attribute: str, label: str, noun: str
) -> None:
    """Apply one ssh_config algorithm list (Ciphers, KexAlgorithms, MACs)

    Restricts the transport's preference tuple to the entries Paramiko
    actually supports, logging (at debug) the ones it drops.
    """
    value = sshconfig.get(setting)
    if not value:
        return
    log = logging.getLogger("radssh")
    log.debug("Limit %s to %s", label, value)
    supported = getattr(transport, attribute)
    names = value.split(",")
    preferred = [name for name in names if name in supported]
    for name in names:
        if name not in supported:
            log.debug("Ignoring %s %s (not supported by Paramiko)", noun, name)
    setattr(transport, attribute, tuple(preferred))
    log.debug("Setting Paramiko %s to %s", attribute, getattr(transport, attribute))


def connection_worker(
    host: str, conn: Any, auth: AuthManager, sshconfig: dict[str, Any] | None = None
) -> paramiko.Transport:
    if sshconfig is None:
        sshconfig = {}
    check_host_key = True
    # host is the label of the host, conn is the "real" name/ip to connect
    # to, or an already established socket-like object. If conn is not
    # filled in, use the label as the hostname.
    if not conn:
        # str() the label: an API caller handing over an ipaddress object
        # (the shape ip.lookup produces) fell through to the sock-like
        # branch below, where paramiko dies with "AttributeError: ... has
        # no attribute 'settimeout'" - upstream radssh issue #53 / PR #54
        conn = str(host)
        host = conn
    if isinstance(conn, str):
        hostname = sshconfig.get("hostname", conn)
        port = sshconfig.get("port", "22")
        jump = sshconfig.get("proxyjump")
        if jump:
            # Ignoring it made a ProxyJump stanza a direct connection:
            # no jump host, no warning, and a failure that read as
            # "host unreachable". Refuse with the translation instead.
            raise ValueError(
                f"ProxyJump is not supported (configured: {jump}); "
                f"use the equivalent ProxyCommand ssh -W %h:%p {jump}"
            )
        proxy = sshconfig.get("proxycommand")
        if proxy:
            logging.getLogger("radssh").info(
                'Connecting to %s via ProxyCommand "%s"', hostname, proxy
            )
            s = paramiko.ProxyCommand(proxy)
        else:
            try:
                timeout = sshconfig.get("connecttimeout")
                if timeout:
                    # OpenSSH reads ConnectTimeout 0 as "no timeout"; a socket
                    # timeout of 0.0 is non-blocking and fails every
                    # non-loopback dial, so 0 must normalize to None
                    # (create_connection then waits on the OS default)
                    timeout = float(timeout) or None
            except Exception as e:
                logging.getLogger("radssh").error(
                    'Invalid ConnectTimeout value "%s" ignored: %s', timeout, e
                )
                timeout = None
            s = socket.create_connection((hostname, int(port)), timeout=timeout)
        run_local_command(conn, hostname, port, auth.default_user, sshconfig)
        t = paramiko.Transport(s)
        t.name = host

        limit_transport_algorithms(
            sshconfig, t, "ciphers", "_preferred_ciphers", "Ciphers", "cipher"
        )
        limit_transport_algorithms(
            sshconfig, t, "kexalgorithms", "_preferred_kex", "KexAlgorithms", "KexAlgorithm"
        )
        limit_transport_algorithms(sshconfig, t, "macs", "_preferred_macs", "MACs", "MAC")
    elif isinstance(conn, paramiko.Transport):
        # Reuse of established Transport, don't overwrite name
        # and don't bother doing host key verification
        t = conn
        check_host_key = False
    else:
        # Socket (or sock-like) which is a probably a tunneled connection
        t = paramiko.Transport(conn)
        t.name = host
        # Prefer the ssh_config hostname for host key verification: for a label
        # like "user@host:port" the raw label is not a known_hosts name.
        hostname = sshconfig.get("hostname", host)
        port = sshconfig.get("port", "22")
        # The channel's peer is the jump host's socket: stamp the configured
        # target so peer_address() consumers report this host, not the jump box
        t.radssh_peer = (hostname, int(port))
    t.set_log_channel(f"radssh.paramiko.transport.{host}")
    # Assign the LogLevel to the paramiko.transport logger: a digit string
    # is RadSSH's own loglevel already resolved by get_ssh_config, a name
    # came from ssh_config's LogLevel and keeps its OpenSSH meaning
    loglevel = sshconfig.get("loglevel", logging.INFO)
    level = resolve_loglevel(loglevel)
    if level is None:
        logging.getLogger("radssh").warning("Unknown LogLevel (%s) for %s", loglevel, host)
    else:
        logging.getLogger(t.get_log_channel()).setLevel(level)

    try:
        if check_host_key:
            verify_host = sshconfig.get("hostkeyalias", str(hostname))
            sys_known_hosts = known_hosts.load(
                sshconfig.get("globalknownhostsfile", "/etc/ssh/ssh_known_hosts")
            )
            user_known_hosts = known_hosts.load(
                sshconfig.get("userknownhostsfile", "~/.ssh/known_hosts")
            )
            keys = list(sys_known_hosts.matching_keys(verify_host, int(port)))
            keys.extend(user_known_hosts.matching_keys(verify_host, int(port)))
            if keys:
                # Only request the key types from known_hosts; ssh-rsa
                # entries widen per RSA_HOSTKEY_ALGORITHMS
                t._preferred_keys = hostkey_algorithms_from(keys)
            else:
                # Order per HostKeyAlgorithms, or bump Paramiko precedence of ECDSA
                t._preferred_keys = sshconfig.get(
                    "hostkeyalgorithms", DEFAULT_HOSTKEY_ALGORITHMS
                ).split(",")
            if not t.is_active():
                t.start_client()
            # Do the key verification based on sshconfig settings
            known_hosts.verify_transport_key(t, verify_host, int(port), sshconfig)

    except Exception as e:
        # Deliberately re-raised after close(): the dispatcher records this
        # exception as the job's failure, so *info and the connection summary
        # can say what actually happened instead of reporting an unexplained
        # "dropped" connection.
        t.close()
        logger = logging.getLogger("radssh.connection")
        if isinstance(e, known_hosts.HostKeyError):
            logger.error("Host key verification failed for %s: %s", host, e)
        else:
            logger.error("SSH handshake with %s failed: %r", host, e)
        raise
    # After connection and passing host key verification, now try to authenticate
    try:
        auth.authenticate(t, sshconfig)
    except BaseException:
        # Same contract as the handshake block above: nobody else holds a
        # reference to t yet - close here or the socket + thread leak
        t.close()
        raise
    return t


def prime_persistent_session(s: Any, stdout: StreamBuffer) -> bytes | None:
    """Drain accumulated output, poke the shell, and read its current prompt.

    Returns the prompt string, or None when no prompt could be read (timeout
    or blank response).
    """
    while s.recv_ready():
        # clear out any accumulated data
        s.recv(2048)
        time.sleep(0.4)
    # Send a bunch of newlines in hope to get a bunch of prompt lines
    s.sendall("\n\n\n\n\n")
    time.sleep(0.5)
    # data must exist before recv() runs, so the failure path can report what
    # (if anything) was actually read instead of raising NameError
    data = b""
    try:
        s.settimeout(3.0)
        # Read the queued data as the remote host prompt
        # to check for command completion if we get the prompt again
        data = s.recv(2048)
    except TimeoutError:
        pass
    # recv() yields bytes, so split on b"\n". Timeout and "no usable prompt
    # line" stay separate outcomes so neither can mask the other.
    prompt_lines = [x.strip() for x in data.split(b"\n") if x.strip()]
    if not prompt_lines:
        stdout.push(f"\n=== Start of Exec: Failed to read prompt [{data!r}] ===\n\n")
        return None
    prompt = prompt_lines[-1]
    stdout.push(f"\n=== Start of Exec: Prompt is [{prompt!r}] ===\n\n")
    return prompt


def _uses_persistent_session(t: Any) -> bool:
    """True when exec_command will talk to a force_tty persistent session instead of a fresh exec channel"""
    # list() snapshot: the transport thread opens/closes channels while we
    # scan, and iterating the live view raises RuntimeError ("dictionary
    # changed size during iteration") out of every connect-time check
    return isinstance(t, paramiko.Transport) and any(
        s.get_name() == t.remote_version for s in list(t._channels.values())
    )


def report_discards(
    host: str, stdout: StreamBuffer, stderr: StreamBuffer, streamQ: queue.Queue[Any] | None
) -> str:
    """Log and announce console-queue discards; returns the status suffix.

    The suffix is appended straight after a status marker (leading space).
    The queue notice takes the blocking put: unlike the output it reports
    on, it has to land even though the queue is full.
    """
    dropped = int(stdout.discards) + int(stderr.discards)
    if not dropped:
        return ""
    logging.getLogger("radssh").warning(
        "%d output lines dropped with the console queue full", dropped
    )
    if streamQ is not None:
        streamQ.put(
            (
                (str(host), True),
                f"*** {dropped:d} lines of output dropped (console queue full) ***",
            )
        )
    return f" StreamBuffer encountered {dropped:d} discards"


def exec_command(
    host: str,
    t: Any,
    cmd: str,
    quota: Quota,
    streamQ: queue.Queue[Any] | None,
    encoding: str = "UTF-8",
    initial_input: str | None = None,
    abort_event: threading.Event | None = None,
) -> CommandResult:
    """Run a command across a transport via exec_cmd. Capture stdout, stderr, and return code, streaming to an optional output queue.

    initial_input, when given, is written to the command's stdin right after
    the session is opened — the channel buffers it until the remote process
    reads, so this feeds prompts (such as sudo -S) without a tty. It is only
    sent on a fresh exec channel: a persistent force_tty session echoes its
    line discipline back into the captured output.

    abort_event, when given, is the Ctrl-C abort switch for this command;
    run_command passes the cluster's own event. Direct callers fall back to
    the module-level user_abort.
    """
    abort = abort_event if abort_event is not None else user_abort
    return_code = None
    if isinstance(t, paramiko.Transport) and t.is_authenticated():
        stdout = StreamBuffer(streamQ, (str(host), False), blocksize=2048, encoding=encoding)
        stderr = StreamBuffer(streamQ, (str(host), True), blocksize=2048, encoding=encoding)
        # If transport has a persistent session (identified by being named same as the transport.remote_version)
        # then use the persistent session via send/recv to the shell quasi-interactively, rather than
        # creating a single-use session with exec_command, which gives true process termination (exit_status_ready)
        # and process return code capabilities.
        persistent_session = None
        s: Any = None
        stdout_eof = stderr_eof = False
        quiet_increment = 0.4
        quiet_time: float = 0
        failure = None
        # Constructed right here, immediately inside the try's scope: the
        # slot install and the finally's restore() then cover every path
        # that can run ping()
        keepalive = KeepAlive(t)
        try:
            # Channel setup belongs INSIDE the try: open_session/exec/send
            # and prime_persistent_session reach for a transport that died
            # between the is_authenticated() check and now; an exception here
            # must come back as a failed result with the channel closed, not
            # escape exec_command.
            # list() the channels: the transport thread mutates the dict we
            # scan for the persistent session
            for s in list(t._channels.values()):
                if s.get_name() == t.remote_version:
                    persistent_session = s
                    persist_prompt = prime_persistent_session(s, stdout)
                    s.send(f"{cmd}\n")
                    break
            else:
                s = t.open_session()
                s.set_name(t.name)
                xcmd = cmd
                s.exec_command(xcmd)  # nosec B601
            if initial_input and not persistent_session:
                s.sendall(initial_input.encode(encoding, "replace"))
            while not (stdout_eof and stderr_eof and s.exit_status_ready()):
                # Read from stdout socket
                made_progress = False
                s.settimeout(quiet_increment)
                try:
                    data = s.recv(16384)
                    if data:
                        # Idle clock stops only on actual output: resetting it
                        # before the data check also reset it on EOF, pinning
                        # quiet_time at 0 forever
                        quiet_time = 0
                        made_progress = True
                        stdout.push(data)
                        if persistent_session:
                            if persist_prompt and persist_prompt in data:
                                stdout_eof = True
                                process_completion = "*** Returned To Prompt ***"
                                break
                            if data.strip().endswith(b"--More--"):  # recv() yields bytes
                                s.sendall(" ")
                    else:
                        # Channel EOF: recv() returns b"" immediately from
                        # here on and will never time out again - the pacing
                        # wait at the bottom of this loop takes over. In
                        # paramiko exit_status_ready() is "closed or
                        # status_event.is_set()", so an instantly-true wait
                        # means the loop exits at the next condition check
                        # and the credit below never matters
                        stdout_eof = True
                except TimeoutError:
                    # Push out a (nothing) in case the queue needs to do a time-based dump
                    stdout.push("")
                    quiet_time += quiet_increment
                try:
                    if quiet_time > 5.0:
                        keepalive.ping()
                except ServerNotResponding:
                    t.close()
                    process_completion = "*** Server Not Responding ***"
                    break
                # Read from stderr socket, non-blocking: paramiko raises
                # PipeTimeout -> socket.timeout when the buffer is empty, and
                # returns b"" only when the pipe is genuinely closed — so a
                # positive timeout here would tax every 16KB of stdout with a
                # 0.1s sleep (~160 KB/s cap per host) while stderr stays silent
                try:
                    s.settimeout(0.0)
                    data = s.recv_stderr(4096)
                    if data:
                        stderr.push(data)
                        # stderr output is output: it stops the idle clock
                        # the same way stdout does (quota.time bounds
                        # silence, not stdout-only silence)
                        quiet_time = 0
                        made_progress = True
                    else:
                        stderr_eof = True
                except TimeoutError:
                    pass
                if stdout_eof and not made_progress:
                    # Pacing wait: stdout is at EOF, so recv() returns
                    # instantly and no timeout will ever pace this loop.
                    # Block on status_event (exit-status or close arrives
                    # there) and credit the wait to the idle clock - but
                    # only when THIS pass produced nothing, so stderr data
                    # arriving between EOF checks is read at full speed and
                    # still counts for quota.time. When stdout is not at EOF,
                    # recv()'s own timeout above is the pacing.
                    s.status_event.wait(quiet_increment)
                    quiet_time += quiet_increment
                # Check quota limits
                if quota.time_exceeded(quiet_time):
                    process_completion = f"*** Time Limit ({quota.time_limit:g}) Reached ***"
                    break
                # Both streams count: the config-settings doc promises the
                # caps bound stdout AND stderr
                if quota.bytes_exceeded(len(stdout) + len(stderr)):
                    process_completion = f"*** Byte Limit ({int(quota.byte_limit):d}) Reached ***"
                    break
                if quota.lines_exceeded(stdout.line_count + stderr.line_count):
                    process_completion = f"*** Line Limit ({int(quota.line_limit):d}) Reached ***"
                    break
                if abort.is_set():
                    process_completion = "*** <Ctrl-C> Abort ***"
                    break
                # Make a guess if the command completed, since persistent sessions
                # via invoke_shell don't do EOF or exit_status at all...
                if persistent_session and quiet_time > 30:
                    process_completion = "*** Presumed Complete ***"
                    break
            else:
                process_completion = "*** Complete ***"
                return_code = s.recv_exit_status()
        except Exception as e:
            # Dropped transport mid-command (EOFError/SSHException from
            # recv, an OS error on send): release the channel and keep what
            # was captured instead of turning the job into the exception -
            # the result still carries the partial output under a
            # non-normal status that names what died.
            return_code = None
            failure = f"{type(e).__name__}: {e}"
            logging.getLogger("radssh").warning("exec_command aborted for %s: %s", host, failure)
        finally:
            keepalive.restore()
            if s is not None and not persistent_session:
                s.close()
            stdout.close()
            stderr.close()
        if (
            persistent_session
            and failure is None
            and return_code is None
            and any(str(process_completion).startswith(m) for m in NORMAL_COMPLETIONS)
        ):
            # A persistent session has no real exit status: report 0 only for
            # a completion that actually finished (prompt returned, presumed
            # complete, clean loop exit). An abort, quota limit,
            # server-not-responding, or exception keeps rc None, so consumers
            # that trust the code alone (*grep, *err, summarize_return_codes)
            # never read an aborted run as success.
            return_code = 0
        if failure is not None:
            process_completion = f"*** Failed: {failure} ***"
        note = report_discards(host, stdout, stderr, streamQ)
        if note:
            process_completion += note
        return CommandResult(
            command=cmd,
            return_code=return_code,
            status=process_completion,
            stdout=stdout.buffer,
            stderr=stderr.buffer,
        )
    else:
        process_completion = "*** Skipped ***"
        return CommandResult(
            command=cmd, return_code=return_code, status=process_completion, stdout=b"", stderr=b""
        )


def sftp_thread(
    host: str, t: Any, srcfile: str, dstfile: str | None = None, attrs: Any = None
) -> CommandResult:
    if not attrs:
        attrs = paramiko.sftp_attr.SFTPAttributes.from_stat(os.stat(srcfile))
    s = t.open_sftp_client()
    if not dstfile:
        dstfile = srcfile
    try:
        s.put(srcfile, dstfile)
        s.chmod(dstfile, attrs.st_mode % 4096)
        with contextlib.suppress(OSError):
            s.chown(dstfile, attrs.st_uid, attrs.st_gid)
    finally:
        # close on every path, including a failed put/chmod
        s.close()
    return CommandResult(
        command=f"SFTP {srcfile} -> {dstfile}",
        return_code=0,
        status="*** Complete ***",
        stdout=f"Transferred {int(attrs.st_size):d} bytes".encode("ascii"),
        stderr=b"",
    )


def sftp_dial_thread(
    host: str,
    conn: Any,
    auth: AuthManager,
    sshconfig: dict[str, Any],
    srcfile: str,
    dstfile: str | None = None,
    attrs: Any = None,
) -> CommandResult:
    """sftp_thread over a one-shot paramiko dial.

    For a host whose live session is a back end without SFTP (the mitogen
    path): paramiko stays the transfer floor regardless of
    transport_backend, so the transfer takes the normal connect path -
    host keys, ssh_config, authfile - and closes it on every path after
    the put. A failed dial reports as this job's failure, not silence.
    """
    t = connection_worker(host, conn, auth, sshconfig)
    try:
        return sftp_thread(host, t, srcfile, dstfile, attrs)
    finally:
        close_connection(t)


def close_connection(t: Any, signoff: str = "") -> None:
    """Close Paramiko transport connections"""
    if isinstance(t, paramiko.Transport):
        if t.is_authenticated():
            # Scan for persistent session, and sign-off cleanly. list()
            # snapshot: the transport thread mutates _channels while we scan
            for s in list(t._channels.values()):
                if s.get_name() == t.remote_version:
                    s.send("\n".join(signoff.split(";")) + "\n")
        t.close()


def apply_force_tty(
    host: str, session: Any, defaults: dict[str, Any], console: RadSSHConsole
) -> None:
    """Open the force_tty signon shell when a configured id matches.

    An IOS-class switch may require invoke_shell instead of exec_command:
    each comma id in the force_tty setting is matched against the session's
    remote_version string, and a match opens a pty shell, sends the signon
    (semicolons as newlines plus a trailing one), waits out the pager,
    drains the banner to SIGNON, and issues a final newline for a prompt.
    Paramiko's channel API throughout - which is why it hangs on
    TransportBackend.apply_force_tty: a back end without shells never calls
    it, and Cluster never touches open_session itself.
    """
    for id_string in defaults.get("force_tty", "").split(","):
        if id_string and id_string in session.remote_version:
            console.message(f"{host} ({session.remote_version})", "FORCE TTY")
            tty = session.open_session()
            tty.set_name(session.remote_version)
            tty.get_pty(width=132, height=43)
            tty.invoke_shell()
            # If we have a signon string, send it to the remote host
            # translate semi-colons as newlines (and tack on an extra \n at the end)
            if defaults.get("force_tty.signon"):
                tty.send("\n".join(defaults.get("force_tty.signon", "").split(";")) + "\n")
                time.sleep(0.5)
            while tty.recv_ready():
                banner = tty.recv(2048)
                console.message(str(banner), "SIGNON")
            # Issue a final empty line to trigger a fresh prompt
            tty.send("\n")


def is_session(obj: Any) -> bool:
    """True for an established back end's session, not a parked failure.

    The two predicates every back end's session must answer for Cluster's
    introspection. The full surface those sites also read: get_username(),
    set_keepalive(), close(), the remote_version string (%ssh_version%, and
    the force_tty match inside the back end's apply_force_tty), and
    radssh_peer (peer_address()'s far end). Paramiko's
    Transport satisfies all of it, as does a duck-typed session such as the
    optional Mitogen back end's MitogenSession.

    A connect that failed parks an Exception in connections - no such
    methods - and tunnel_connections parks a raw socket there - also none -
    so neither is mistaken for a live session.
    """
    return callable(getattr(obj, "is_active", None)) and callable(
        getattr(obj, "is_authenticated", None)
    )


def session_without_sftp(t: Any) -> bool:
    """True for a live session whose back end offers no SFTP client.

    The transfer, source-fetch, completion, and *tty decisions share it:
    paramiko's Transport is the only session with open_sftp_client(), so
    any other live session (the mitogen path today) takes the
    paramiko-per-host route or the honest refusal. A parked Exception or
    a tunnel socket is not a session and answers False - those stay
    skipped as unreachable.
    """
    return is_session(t) and not isinstance(t, paramiko.Transport)


class TransportBackend(Protocol):
    """The dispatch surface a transport back end provides.

    ParamikoBackend is the default and the floor: connect, exec_command,
    uses_persistent_session, close, shutdown, and apply_force_tty - the one
    post-connect step Cluster cannot do itself, since a matched force_tty
    id opens channels only paramiko has. What stays outside the seam reads
    only the session surface is_session() checks (status,
    connection_summary, keepalive) or the shared exception vocabulary
    translate_connect_error writes into (retry classification), so those
    need no per-back-end hook.
    """

    def connect(
        self, host: str, conn: Any, auth: AuthManager, sshconfig: dict[str, Any] | None = None
    ) -> Any:
        """Return an authenticated session for host, or raise."""
        ...

    def exec_command(
        self,
        host: str,
        session: Any,
        cmd: str,
        quota: Quota,
        streamQ: queue.Queue[Any] | None,
        encoding: str = "UTF-8",
        initial_input: str | None = None,
        abort_event: threading.Event | None = None,
    ) -> CommandResult:
        """Run cmd on session and return its captured result."""
        ...

    def uses_persistent_session(self, session: Any) -> bool:
        """True when initial_input must be withheld (a force_tty shell)."""
        ...

    def close(self, session: Any, signoff: str = "") -> None:
        """Sign off and close session."""
        ...

    def apply_force_tty(
        self, host: str, session: Any, defaults: dict[str, Any], console: RadSSHConsole
    ) -> None:
        """Apply the force_tty policy to an authenticated session.

        Match comma ids against session.remote_version and open this back
        end's signon shell on a hit; a back end without shells is a no-op.
        """
        ...

    def shutdown(self) -> None:
        """Release back end wide resources once no session is live.

        close_connections() calls this after every session is closed. A back
        end that only ever owns per-session resources (paramiko) has nothing
        to do here; one with a shared broker ends it here.
        """
        ...


class ParamikoBackend:
    """The default back end: this module's paramiko transport functions.

    Calls bind late, so monkeypatching the module functions drives the same
    path the cluster submits.
    """

    def connect(
        self, host: str, conn: Any, auth: AuthManager, sshconfig: dict[str, Any] | None = None
    ) -> Any:
        return connection_worker(host, conn, auth, sshconfig)

    def exec_command(
        self,
        host: str,
        session: Any,
        cmd: str,
        quota: Quota,
        streamQ: queue.Queue[Any] | None,
        encoding: str = "UTF-8",
        initial_input: str | None = None,
        abort_event: threading.Event | None = None,
    ) -> CommandResult:
        # Pure forward: the B601 rationale lives at the real channel call
        return exec_command(  # nosec B601
            host, session, cmd, quota, streamQ, encoding, initial_input, abort_event
        )

    def uses_persistent_session(self, session: Any) -> bool:
        return _uses_persistent_session(session)

    def close(self, session: Any, signoff: str = "") -> None:
        close_connection(session, signoff)

    def apply_force_tty(
        self, host: str, session: Any, defaults: dict[str, Any], console: RadSSHConsole
    ) -> None:
        return apply_force_tty(host, session, defaults, console)

    def shutdown(self) -> None:
        """Nothing back end wide to release: each Transport closes itself."""
        return None


def backend_from_defaults(defaults: dict[str, Any]) -> TransportBackend:
    """Build the back end the transport_backend setting names.

    Paramiko is the default and the floor, so the import of the optional
    back end happens only for a session that asked for it: mitogen is not a
    dependency of this package.
    """
    name = str(defaults.get("transport_backend", "paramiko")).strip().lower()
    if name in ("", "paramiko"):
        return ParamikoBackend()
    if name == "mitogen":
        try:
            from .mitogen_backend import MitogenBackend
        except ImportError as error:
            raise ValueError(
                "transport_backend=mitogen needs the optional back end: "
                "pip install 'horseradssh[mitogen]'"
            ) from error
        keepalive = config.parse_int(defaults.get("keepalive", 0), "keepalive")
        return MitogenBackend(
            keepalive=keepalive,
            ssh_config=str(defaults.get("ssh_config", "") or ""),
        )
    raise ValueError(f"transport_backend must be paramiko or mitogen, not {name!r}")


class Cluster:
    """SSH Cluster"""

    def __init__(
        self,
        hostlist: Iterable[tuple[str, Any]],
        auth: AuthManager | None = None,
        console: RadSSHConsole | None = None,
        mux: dict[str, Any] | None = None,
        defaults: dict[str, Any] | None = None,
        backend: TransportBackend | None = None,
    ) -> None:
        """Create a Cluster object from a list of host entries"""
        hostlist = list(hostlist)  # generators would be consumed by the connect loop
        if defaults is None:
            defaults = {}
        if mux is None:
            mux = {}
        if auth:
            self.auth = auth
        else:
            self.auth = AuthManager()
        # Superseded managers from reauth(), closed with the cluster
        self._retired_auth: list[AuthManager] = []
        if console:
            self.console = console
        else:
            self.console = RadSSHConsole(new_console_queue(len(hostlist)))
            self.console.quiet(True)
        # A caller-supplied dict may be partial: fill in anything it omits
        # so later direct lookups (max_threads, output_mode, ...) cannot
        # KeyError. Fill a copy — setdefault must not write into the dict
        # the API caller still owns.
        base_settings = config.load_default_settings()
        if defaults:
            self.defaults = dict(defaults)
            for key, value in base_settings.items():
                self.defaults.setdefault(key, value)
        else:
            self.defaults = base_settings
        self.log_out = self.defaults.get("log_out", "out.log").strip()
        self.log_err = self.defaults.get("log_err", "err.log").strip()
        # Resolved after the defaults are filled: transport_backend is a
        # setting, and a backend the API caller injected still wins over it
        self.backend: TransportBackend = (
            backend if backend is not None else backend_from_defaults(self.defaults)
        )
        # max(1, ...) because a zero-sized pool (empty hostlist or
        # max_threads=0) submits jobs that no worker will ever run
        thread_count = max(
            1,
            min(
                config.parse_int(self.defaults.get("max_threads", 120), "max_threads", 120),
                len(hostlist),
            ),
        )
        self.dispatcher = Dispatcher(outQ=queue.Queue(), threadpool_size=thread_count)
        self.pending = {}
        # uuid4: uuid1 embeds the host MAC, and this is only the %uuid% token
        self.uuid = uuid.uuid4()
        # Per-cluster abort switch: run_command's Ctrl-C handler sets it,
        # exec_command checks it. Never shared between Cluster objects.
        self.user_abort = threading.Event()
        self.connections: dict[str, Any] = {}
        # Original (label, conn) pairs, kept so reconnects reuse the addressing
        # the session started with instead of re-deriving it from the label.
        # Filled FIRST-wins by the connect loop below: a duplicate label
        # submits one connection (two jobs overwrote connections[label] and
        # leaked the transport the first one established)
        self.host_specs: dict[str, Any] = {}
        # Transports handed to us (multiplex(), external API callers): the
        # giver owns the socket. Closing here used to kill the parent
        # cluster's sessions with the derived cluster's bookkeeping
        self._borrowed: set[int] = {id(conn) for _, conn in hostlist if is_session(conn)}
        self.connect_timings: dict[str, float] = {}
        self.mux = {}
        self.reverse_port: dict[str, int] = {}
        self.disabled: set[str] = set()
        self.last_result: dict[str, Any] | None = None
        self.user_vars: dict[str, str] = {}
        self.quota = Quota(self.defaults)
        self.chunk_size: int | None = None
        self.chunk_delay: int = 0
        self.output_mode = self.defaults["output_mode"]
        self.ordered_placeholder = self.defaults["ordered_placeholder"]
        self.sshconfig = paramiko.SSHConfig()
        # Only load SSHConfig if path is set in RadSSH config
        if self.defaults.get("ssh_config"):
            logging.getLogger("radssh").warning(
                "Loading SSH Config file: %s", self.defaults["ssh_config"]
            )
            try:
                with open(
                    os.path.expanduser(self.defaults["ssh_config"]), encoding="utf-8"
                ) as user_config:
                    self.sshconfig.parse(user_config)
            # ConfigParseError (a bad line) subclasses SSHException, not
            # OSError: a malformed config must degrade to "no config", not
            # raise out of Cluster.__init__ and kill the session
            except (OSError, paramiko.SSHException) as e:
                logging.getLogger("radssh").warning(
                    "Unable to process user ssh_config file (%s): %s",
                    self.defaults["ssh_config"],
                    e,
                )
            if os.path.isdir("/etc/ssh"):
                system_config = "/etc/ssh/ssh_config"
            else:
                # OSX location
                system_config = "/etc/ssh_config"
            try:
                with open(system_config, encoding="utf-8") as sysconfig:
                    self.sshconfig.parse(sysconfig)
            except (OSError, paramiko.SSHException) as e:
                logging.getLogger("radssh").warning(
                    "Unable to process system ssh_config file (%s): %s", system_config, e
                )

        submitted: set[str] = set()
        for label, conn in hostlist:
            if label in submitted:
                logging.getLogger("radssh.connection").warning(
                    "Duplicate host label %s - later entry ignored", label
                )
                continue
            submitted.add(label)
            self.host_specs[label] = conn
            conn_config = self.get_ssh_config(label, conn)
            if mux:
                for idx, mux_var in enumerate(mux.get(label, [])):
                    mux_label = f"{label}:{int(idx):d}"
                    # pending's VALUE becomes the connections key in
                    # update_connections, so keying by the bare label made
                    # every mux transport overwrite connections[label]
                    # (leaking the Transports already stored there) and left
                    # self.mux unreachable from prep_command, which looks up
                    # the connections target. host_specs follows the same
                    # label so retries/*auth can redial a muxed session.
                    self.host_specs[mux_label] = conn
                    self.pending[
                        self.dispatcher.submit(
                            self.backend.connect, mux_label, conn, self.auth, conn_config
                        )
                    ] = mux_label
                    self.mux[mux_label] = mux_var
            else:
                self.pending[
                    self.dispatcher.submit(
                        self.backend.connect, label, conn, self.auth, conn_config
                    )
                ] = label
        self.update_connections()
        # Transient connect failures (reset/EOF while a fleet is still booting)
        # get bounded, jittered second chances before the session starts
        self._retry_failed_connects()

    @contextlib.contextmanager
    def settings(self, **overrides: Any) -> Iterator[Cluster]:
        """Temporarily change cluster settings; previous values are restored on exit.

        Names are cluster attributes (output_mode, ordered_placeholder,
        chunk_size, ...) or dotted paths into one of them
        (quota.time_limit, passed as ``**{"quota.time_limit": 5}`` since
        it is not a valid keyword). An unknown name raises before anything is
        applied, so a block never runs against a half-applied override,
        and saved values are restored even when the block raises::

            with cluster.settings(output_mode="off"):
                cluster.run_command("noisy command")
        """
        saved = []
        try:
            # Resolve and capture every name first: validate before applying
            for name, value in overrides.items():
                owner = self
                *path, attr = name.split(".")
                for part in path:
                    owner = getattr(owner, part)
                saved.append((owner, attr, getattr(owner, attr), value))
            for owner, attr, _old, value in saved:
                setattr(owner, attr, value)
            yield self
        finally:
            for owner, attr, old, _value in saved:
                setattr(owner, attr, old)

    def update_connections(self) -> None:
        """Pull completed transport creations and save in connections dict"""
        while True:
            try:
                for pid, summary in self.dispatcher.async_results(5):
                    host = self.pending.pop(pid)
                    transport = summary.result
                    self.connections[host] = transport
                    self.connect_timings[host] = summary.end_time - summary.start_time
                    try:
                        if transport.is_authenticated():
                            transport.set_keepalive(
                                config.parse_int(self.defaults.get("keepalive", 0), "keepalive")
                            )
                            self.console.progress(".")
                            logging.getLogger("radssh.connection").info(f"Authenticated to {host}")
                            # The one post-connect step Cluster cannot do:
                            # a force_tty shell is the back end's channel work
                            self.backend.apply_force_tty(
                                host, transport, self.defaults, self.console
                            )
                        elif not transport.is_active():
                            # Not an auth problem: the transport died first
                            # (banner/kex), so report it as a connect failure
                            self.console.progress("X")
                            logging.getLogger("radssh.connection").warning(
                                f"Connection to {host} closed during SSH handshake"
                            )
                        else:
                            self.console.progress("O")
                            logging.getLogger("radssh.connection").warning(
                                f"Failed to authenticate to {host}: {str(transport)}"
                            )
                    except Exception:
                        self.console.progress("X")
                        logging.getLogger("radssh.connection").warning(
                            f"Failed to connect to {host}: {str(transport)}"
                        )
                break
            except UnfinishedJobs as e:
                self.console.message(e.message, "STALLED")
            except KeyboardInterrupt:
                self.console.message(
                    f"Aborting {len(self.pending):d} pending connections", "Ctrl-C"
                )
                for label in self.pending.values():
                    self.console.message(label, "FAILED CONNECTION")
                    self.connections[label] = Exception("Failed to connect/Ctrl-C")
                    logging.getLogger("radssh.connection").warning(
                        "Aborted connect to %s: Ctrl-C", label
                    )
                self.pending.clear()
                # A blocked connection job may still unblock and post to outQ
                # while a later batch polls it: take a fresh dispatcher
                self._abandon_dispatcher()
                break
        self.console.progress("\n")
        self.console.status("Ready")

    def _abandon_dispatcher(self) -> None:
        """Leave this dispatcher behind and start a fresh one of the same size.

        For a batch that can no longer be drained safely - a failing poll, a
        Ctrl-C that stops waiting, a connection job parked on a blocked
        thread. A late result from an abandoned job must never surface in a
        later batch, so the swap is one-way: terminate() reaps the old
        workers and refuses further submits.
        """
        self.dispatcher.terminate()
        self.dispatcher = Dispatcher(
            outQ=queue.Queue(), threadpool_size=self.dispatcher.threadpool_size
        )

    def unhealthy_connections(self, transient_only: bool = False) -> list[str]:
        """Labels whose connection is not established, or is no longer live.

        transient_only narrows the set to failures another attempt could fix,
        so callers do not hammer hosts that rejected our credentials or whose
        host key conflicts - those need a human (or *auth), not a retry.
        """
        bad = []
        for label, transport in self.connections.items():
            if is_session(transport):
                if transport.is_active() and transport.is_authenticated():
                    continue
                # Live but unauthenticated is a credential problem; a dead
                # transport lost the handshake, which is worth another attempt
                if transient_only and transport.is_active():
                    continue
            elif transient_only and not is_retryable(transport):
                continue
            bad.append(label)
        return bad

    def _submit_connects(self, labels: Iterable[str], auth: AuthManager) -> None:
        """Queue a fresh backend connect job per label, using its original spec."""
        for label in labels:
            spec = self.host_specs.get(label)
            stale = self.connections.pop(label, None)
            if is_session(stale):
                # Sessions close themselves: a dead Mitogen session must
                # release its target interpreter here too, not only via the
                # backend's sign-off path
                stale.close()
            self.pending[
                self.dispatcher.submit(
                    self.backend.connect, label, spec, auth, self.get_ssh_config(label, spec)
                )
            ] = label

    def _retry_failed_connects(self) -> None:
        """Bounded, jittered second chances for transient connect failures.

        Mass failures land in the same instant - a fleet still booting, a load
        balancer flipping - so the wait is exponential and jittered. Retrying
        in lockstep replays the very storm that caused the failure.
        """
        attempts = config.parse_int(self.defaults.get("connect.retries", 0), "connect.retries")
        delay = config.parse_float(
            self.defaults.get("connect.retry_delay", 0.0), "connect.retry_delay"
        )
        for attempt in range(1, attempts + 1):
            targets = self.unhealthy_connections(transient_only=True)
            if not targets:
                return
            if delay > 0:
                time.sleep(delay * (2 ** (attempt - 1)) * random.uniform(0.5, 1.5))  # nosec B311
            self.console.message(
                f"Retrying {len(targets)} connection(s) - attempt {attempt} of {attempts}",
                "RETRY",
            )
            self._submit_connects(targets, self.auth)
            self.update_connections()

    def retry(self) -> dict[str, int]:
        """Reconnect hosts that are down for reasons another attempt can fix.

        Credentials and host keys are untouched by design: *auth is the command
        for those. Returns counts for the caller to report.
        """
        targets = self.unhealthy_connections(transient_only=True)
        blocked = [h for h in self.unhealthy_connections() if h not in set(targets)]
        if targets:
            self.console.message(f"Reconnecting {len(targets)} host(s)", "RETRY")
            self._submit_connects(targets, self.auth)
            self.update_connections()
        remaining = set(targets) & set(self.unhealthy_connections())
        return {
            "attempted": len(targets),
            "recovered": len(targets) - len(remaining),
            "still_down": len(remaining),
            "blocked": len(blocked),
        }

    def failure_reasons(self) -> dict[str, int]:
        """Reason class -> count for hosts that never came up.

        "12 nodes failed to connect" is not actionable at fleet scale: knowing
        they were EOFErrors versus refused connections decides whether the
        fleet is still booting or actually down.
        """
        counts: dict[str, int] = {}
        for transport in self.connections.values():
            if is_session(transport):
                if transport.is_active() and transport.is_authenticated():
                    continue
                name = "NotAuthenticated" if transport.is_active() else "ConnectionClosed"
            else:
                name = type(transport).__name__
            counts[name] = counts.get(name, 0) + 1
        return counts

    def _resolve_hostname(self, hostname: str) -> str:
        """hostname as-is, or the first domains-search variant that resolves."""
        try:
            socket.getaddrinfo(hostname, None)
            return hostname
        except socket.gaierror:
            if "." in hostname:
                return hostname
            for suffix in self.defaults.get("domains", "").split():
                fqdn = f"{hostname}.{suffix}"
                try:
                    socket.getaddrinfo(fqdn, None)
                    self.console.message(f"{hostname} -> {fqdn}", "FQDN")
                    return fqdn
                except socket.gaierror:
                    continue
            return hostname

    def reauth(self, user: str | None) -> None:
        """Attempt to reconnect and reauthenticate to any hosts in the cluster that are not already properly established"""
        if not user or user == self.auth.default_user:
            # Not switching users, we know the existing auth won't work
            new_auth = AuthManager(self.auth.default_user, auth_file=None, try_auth_none=False)
        else:
            # Give the option of reusing the existing auth options with new user
            alternate_password = user_password(
                f"Please enter a password for ({user}) or leave blank to retry auth options with new user:"
            )
            if alternate_password:
                new_auth = AuthManager(user, auth_file=None, default_password=alternate_password)
            else:
                new_auth = self.auth
            self.auth.default_user = user

        if new_auth is not self.auth:
            # self.auth stays the cluster's manager - later *retry rounds
            # authenticate with its credentials - so the replacement only
            # serves this reconnect. Track it: close_connections() must
            # release its ssh-agent connection instead of leaking one
            # manager (and agent socket) per reauth call.
            self._retired_auth.append(new_auth)

        for k, t in self.connections.items():
            if is_session(t) and t.is_authenticated():
                continue
            if is_session(t):
                t.close()
            spec = self.host_specs.get(k)
            if spec is not None and not isinstance(spec, str):
                # jump:/tunnel_connections parked the Channel/socket here:
                # there is no direct address to redial, and the LABEL
                # ("bastion--target") is not a hostname
                self.console.message(
                    f"{k}: tunneled connection - reconnect through its jump host",
                    "RECONNECT",
                )
                continue
            self.console.message(str(k), "RECONNECT")
            # Address the host the way the session originally did: the label
            # and the original conn spec may both carry user@host:port, so
            # dialing the bare label on port 22 would be wrong for both.
            conn_config = self.get_ssh_config(k, spec)
            hostname = self._resolve_hostname(str(conn_config.get("hostname", k)))
            # Only a FRESH auth skips identity files: the blank-prompt branch
            # reuses self.auth ("retry auth options with new user"), and
            # clearing here silently dropped the configured IdentityFile keys
            # from that retry. A typed password IS the password path.
            if new_auth is not self.auth:
                conn_config["identityfile"] = []
            self.pending[
                self.dispatcher.submit(self.backend.connect, k, hostname, new_auth, conn_config)
            ] = k
        self.update_connections()

    def get_ssh_config(self, label: str, connection_spec: str | None = None) -> dict[str, Any]:
        """Lookup or create a dict of SSHConfig options for the given host"""
        host_spec = connection_spec if isinstance(connection_spec, str) else label
        # Support specs in form of user@host:port
        if "@" in host_spec:
            supplied_user, host_spec = host_spec.split("@", 1)
        else:
            supplied_user = None
        if ":" in host_spec:
            # Attempt to disambiguate IPv6
            supplied_port: str | None
            host_spec, supplied_port = host_spec.rsplit(":", 1)
            if ":" in host_spec:
                if host_spec[0] == "[" and host_spec[-1] == "]":
                    host_spec = host_spec[1:-1]
                else:
                    host_spec = host_spec + ":" + supplied_port
                    supplied_port = None
        else:
            supplied_port = None
        config: dict[str, Any] = self.sshconfig.lookup(host_spec)
        # If spec included port or user, overrride the SSHConfig values
        if supplied_port:
            config["port"] = supplied_port
        if supplied_user:
            config["user"] = supplied_user
        # if SSHConfig has no value for LogLevel, use the cluster setting,
        # resolved to the Python level right here: loglevel=INFO must mean
        # logging.INFO on the paramiko channel. ssh_config's own LogLevel
        # stays a name and is mapped through sshconfig_loglevels, where
        # INFO -> WARNING reflects sshd verbosity, not a Python level name.
        if "loglevel" not in config:
            native = getattr(logging, str(self.defaults.get("loglevel", "INFO")).upper(), None)
            if isinstance(native, int):
                config["loglevel"] = str(native)
            else:
                logging.getLogger("radssh").warning(
                    'Unknown loglevel setting "%s"; using WARNING',
                    self.defaults.get("loglevel"),
                )
                config["loglevel"] = str(logging.WARNING)
        return config

    def tunnel_connections(
        self, hostlist: Iterable[str], jumpbox: str | None = None
    ) -> Cluster | None:
        """Create a cluster of tunneled connections through a jumpbox"""
        if jumpbox:
            t = self.connections.get(jumpbox)
        else:
            # first connection, whatever it is; next() on an empty cluster
            # yields None
            t = next(iter(self.connections.values()), None)
        tunnel_list = []
        # A failed connect parks an Exception here (the Ctrl-C path), and it
        # has no open_channel - isinstance is the guard, not truthiness
        if not isinstance(t, paramiko.Transport):
            return None
        for host in hostlist:
            try:
                target, port = split_host_port(host)
                s = t.open_channel("direct-tcpip", (target, port), (target, port))
                tunnel_list.append((host, s))
            except Exception as e:
                self.console.q.put((("TUNNEL", True), f"Unable to tunnel to {host}: {e}"))
        return Cluster(
            tunnel_list,
            self.auth,
            console=self.console,
            defaults=self.defaults,
            backend=self.backend,
        )

    def multiplex(self, mux_command: str = "echo /mnt/gluster-brick*") -> Cluster:
        """Create a multiplex cluster based on the output of a command against the current cluster"""
        self.console.quiet(True)
        res = self.run_command(mux_command)
        self.console.quiet(False)
        mux_data = {}
        mux_list = []
        for host, vars in [
            (k, job.result.stdout)
            for k, job in res.items()
            if job.completed and job.result.return_code == 0
        ]:
            mux_data[host] = vars.split()
            mux_list.append((host, self.connections[host]))
        return Cluster(
            mux_list,
            self.auth,
            console=self.console,
            mux=mux_data,
            defaults=self.defaults,
            backend=self.backend,
        )

    def enable(self, enable_list: Sequence[str] | None = None) -> None:
        """Set active set of connections via list of fnmatch/IP patterns to limit run_command; pass in None to reset to enable all connections"""
        self.disabled = set()
        if enable_list is None:
            self.console.q.put(
                (("ENABLED", True), f"All {len(self.connections):d} hosts currently enabled")
            )
            return
        if isinstance(enable_list, str):
            # Handle single value being passed instead of list
            enable_list = [enable_list]

        # Assemble an enabled list, then complement it at the end
        enabled = set()
        for pattern in enable_list:
            direct_match = self.locate(pattern)
            if direct_match:
                enabled.add(direct_match)
                continue
            # Try using pattern as IP network or glob first
            # if it doesn't look like either, then treat it as a name wildcard
            pattern_match = set()
            try:
                ip_match: _IpPattern | None = parse_network(pattern)
            except ValueError:
                try:
                    ip_match = set(glob_addresses(pattern))
                except ValueError:
                    ip_match = None
            for host, t in self.connections.items():
                if ip_match is not None:
                    try:
                        if parse_address(peer_address(t)[0]) in ip_match:
                            pattern_match.add(host)
                    # An unparseable peer address simply doesn't match
                    except Exception:  # nosec B110
                        pass
                else:
                    if fnmatch.fnmatch(str(host), pattern):
                        pattern_match.add(host)
            if len(pattern_match) > 1:
                self.console.q.put(
                    (
                        ("ENABLED", True),
                        f'Pattern wildcard "{pattern}" matched {len(pattern_match):d} hosts',
                    )
                )
            enabled.update(pattern_match)
        if enable_list and not enabled:
            # A pattern set that matched nothing (a typo) would otherwise
            # silently disable every host in the cluster
            self.console.q.put(
                (
                    ("WARNING", True),
                    f"No hosts matched {', '.join(enable_list)} - all hosts disabled",
                )
            )
        # Take complement of enabled set
        for host in self.connections:
            if host not in enabled:
                self.disabled.add(host)
        self.console.q.put((("ENABLED", True), f"{len(enabled):d} hosts currently enabled"))

    def prep_command(self, cmd: str, target: str) -> str:
        """Preprocess command line for target host execution (%ip%, %host%, etc)"""
        # Scan for all %var% constructs - we won't care to honor any quoting rules
        vars = set(USER_VAR_PATTERN.findall(cmd))
        if not vars:
            return cmd
        t = self.connections[target]
        # Handle predefined %%'s (host, ip, port, tunnel, mux) first
        auto_vars = {
            "%host%": str(target),
            # Bandit B104: "0.0.0.0" is the %ip% display fallback for a
            # transport that never connected, not a socket bind
            "%ip%": peer_address(t)[0] if is_session(t) else "0.0.0.0",  # nosec B104
            "%ssh_version%": (
                t.remote_version if is_session(t) and t.remote_version else "No Connection"
            ),
            "%uuid%": str(self.uuid),
        }
        if self.mux:
            mux_value = self.mux.get(target, "")
            if isinstance(mux_value, bytes):
                # multiplex() stores raw stdout fragments (bytes); the command
                # line below is str, and replace() rejects bytes outright
                mux_value = mux_value.decode(self.defaults["character_encoding"], "replace")
            auto_vars["%mux%"] = mux_value
        if target in self.reverse_port:
            port = self.reverse_port[target]
            auto_vars["%port%"] = f"{int(port):d}"
            auto_vars["%tunnel%"] = f"127.0.0.1:{int(port):d}"

        # Every auto value is a str (decoded or guarded above), so plain
        # replace() cannot fail; user variables come from input() or *vars
        for v in vars:
            if v in auto_vars:
                cmd = cmd.replace(v, auto_vars[v])
            else:
                if v not in self.user_vars:
                    x = user_input(f"Missing variable setting for {v}\nEnter value : ")
                    self.user_vars[v] = x
                cmd = cmd.replace(v, self.user_vars[v])

        return cmd

    def run_command(self, template: str, initial_input: str | None = None) -> dict[str, Any]:
        """Execute a command line (template) string across all enabled host connections.

        initial_input is written to each command's stdin as it starts (see
        exec_command); hosts on a persistent force_tty session get a console
        message instead, since their line discipline would echo it back.
        """
        result: dict[str, Any] = {}
        last_interrupt: float = 0
        chunker = Chunker(self.chunk_size, self.chunk_delay)
        for k in self:
            if k in self.disabled:
                continue
            chunker.add(k)

        total = len(chunker)
        for chunk in chunker:
            ordered_list = []
            for k in chunk:
                t = self.connections[k]
                host_input = initial_input
                if host_input and self.backend.uses_persistent_session(t):
                    self.console.message(
                        f"{k}: input not sent - persistent tty session would echo it back"
                    )
                    host_input = None

                # Patch up command line with host/mux specific data prior to queueing
                cmd = self.prep_command(template, k)
                if not cmd:
                    # Nothing queued for this host: keep it out of ordered_list,
                    # or it would block every host queued behind it
                    continue
                ordered_list.append(k)
                # Now we have a legit command line to execute
                streamq = self.console.q if self.output_mode == "stream" else None
                self.pending[
                    self.dispatcher.submit(
                        self.backend.exec_command,
                        k,
                        t,
                        cmd,
                        self.quota,
                        streamq,
                        self.defaults["character_encoding"],
                        host_input,
                        self.user_abort,
                    )
                ] = k
            # Wait for background jobs to complete
            poll_failures = 0
            pending_at_last_failure = len(self.pending)
            encoding = self.defaults["character_encoding"]
            while self.pending:
                try:
                    self.console.status(f"Completed on {len(result):d}/{int(total):d} hosts")
                    for pid, summary in self.dispatcher.async_results():
                        host = self.pending.pop(pid)
                        result[host] = summary
                        if self.output_mode == "ordered":
                            while ordered_list and ordered_list[0] in result:
                                host = ordered_list.pop(0)
                                job = result[host]
                                # A failed job's result is the exception
                                # itself, not a CommandResult: read it
                                # defensively so one failed host cannot
                                # abandon every host queued behind it.
                                stdout = job.result.stdout if job.completed else b""
                                stderr = job.result.stderr if job.completed else b""
                                if stdout:
                                    self.console.q.put(
                                        (
                                            (host, False),
                                            stdout.decode(encoding, "replace"),
                                        )
                                    )
                                elif self.ordered_placeholder == "on":
                                    self.console.q.put(((host, False), "[No Output]"))
                                if stderr:
                                    self.console.q.put(
                                        (
                                            (host, True),
                                            stderr.decode(encoding, "replace"),
                                        )
                                    )
                        else:
                            ordered_list.remove(host)
                        self.console.status(f"Completed on {len(result):d}/{int(total):d} hosts")

                except UnfinishedJobs:
                    pass
                except KeyboardInterrupt:
                    self.console.status("<Ctrl-C>")
                    if time.time() - last_interrupt < 2.0:
                        self.user_abort.set()
                        # break
                    else:
                        last_interrupt = time.time()
                        self.console.status(f"Completed on {len(result):d}/{int(total):d} hosts")
                        self.console.q.put((("CONSOLE", True), "*** <Ctrl-C> ***"))
                        in_flight = sorted(
                            [str(k) for k in self.pending.values() if k not in result]
                        )
                        for host in in_flight:
                            self.console.replay_recent(host)

                        self.console.q.put(
                            (("CONSOLE", True), f"In-Flight commands running on {str(in_flight)}")
                        )
                        self.console.q.put(
                            (("CONSOLE", True), "To kill: Press <Ctrl-C> again within 2 seconds")
                        )
                except Exception as e:
                    # A poll that fails with nothing drained can never empty
                    # pending, so this loop would spin forever, flooding the
                    # console. Count consecutive no-progress failures and
                    # abandon the batch once they add up.
                    if len(self.pending) == pending_at_last_failure:
                        poll_failures += 1
                    else:
                        # Jobs did drain between failures - progress, not a
                        # stuck poll; start counting over
                        poll_failures = 1
                    pending_at_last_failure = len(self.pending)
                    self.console.q.put((("EXCEPTION", True), f"{str(e)}"))
                    if poll_failures > 5:
                        abandoned = len(self.pending)
                        self.pending.clear()
                        self._abandon_dispatcher()
                        self.console.q.put(
                            (
                                ("EXCEPTION", True),
                                f"Abandoned {abandoned:d} outstanding jobs - result polling keeps failing",
                            )
                        )
                        break
            self.console.join()
            self.console.status(f"Completed on {len(result):d}/{int(total):d} hosts")
            if self.user_abort.is_set():
                # The two-press abort is set: Chunker.__iter__ would sleep
                # chunk_delay and submit the NEXT chunk's remote commands
                # anyway - the hosts would run them and the batch would
                # abort reading their output immediately. Stop here; the
                # flag clears after the loop.
                break

        self.console.status("Ready")
        # join(True) here causes the last_lines buffer to be cleared
        self.console.join(True)
        self.user_abort.clear()
        self.last_result = result
        return result

    def results(self) -> dict[str, HostResult]:
        """Map last_result through HostResult.from_job — {} before the first command runs.

        Absent hosts stay absent (not connected, disabled, or an empty
        prepared command), exactly as in last_result. Collectors that need
        completeness iterate their own target list and add
        HostResult.unreachable() entries for hosts with no record.
        """
        if not self.last_result:
            return {}
        return {host: HostResult.from_job(host, job) for host, job in self.last_result.items()}

    @staticmethod
    def _append_log(
        logdir: str, filename: str, header: str | None, chunks: Iterable[bytes], encoding: str
    ) -> None:
        """Append an optional header line plus byte chunks to logdir/filename"""
        with open(os.path.join(logdir, filename), "ab") as f:
            if header:
                f.write((header + "\n").encode(encoding))
            for chunk in chunks:
                f.write(chunk)

    @staticmethod
    def _tagged_lines(host: str, data: bytes, encoding: str) -> list[bytes]:
        """Split output into [host]-prefixed lines with tty attributes stripped"""
        if not data.strip():
            # b"".strip().split(b"\n") is [b""]: a host with no output
            # (or only blank padding) wrote a blank "[host]" line into
            # out.log after the header
            return []
        # Strip only delimiters: data.strip() also ate the first line's
        # indentation, while the per-host logs keep raw bytes
        stripped = data.strip(b"\r\n")
        return [
            (f"[{host}]" + filter_tty_attrs(line).decode(encoding, "replace") + "\n").encode(
                encoding
            )
            for line in stripped.split(b"\n")
        ]

    def log_result(
        self, logdir: str | None = None, command_header: bool = True, encoding: str = "UTF-8"
    ) -> None:
        """Save last_result content to a log directory - 1 file per host"""
        if not logdir or self.last_result is None:
            return
        for k, job in self.last_result.items():
            v = job.result
            if isinstance(v, CommandResult):
                header = f'=== "{v.command}" {v.status} [{v.return_code}] ==='
                if self.log_out:
                    self._append_log(
                        logdir,
                        self.log_out,
                        f"[{k}] {header}",
                        self._tagged_lines(k, v.stdout, encoding),
                        encoding,
                    )
                self._append_log(
                    logdir,
                    safe_host_component(k) + ".log",
                    header if command_header else None,
                    # stdout keeps its trailing newline now (raw buffer);
                    # add one only when it lacks it, or every host log grows
                    # a phantom blank line at the end
                    [v.stdout] if v.stdout.endswith(b"\n") else [v.stdout, b"\n"],
                    encoding,
                )
                if v.stderr:
                    if self.log_err:
                        self._append_log(
                            logdir,
                            self.log_err,
                            f"[{k}] {header}",
                            self._tagged_lines(k, v.stderr, encoding),
                            encoding,
                        )
                    self._append_log(
                        logdir,
                        safe_host_component(k) + ".stderr",
                        None,
                        [v.stderr] if v.stderr.endswith(b"\n") else [v.stderr, b"\n"],
                        encoding,
                    )
            else:
                lines = str(v).split("\n")
                if self.log_err:
                    self._append_log(
                        logdir,
                        self.log_err,
                        None,
                        [f"[{k}]{line}\n".encode(encoding) for line in lines],
                        encoding,
                    )
                self._append_log(
                    logdir,
                    safe_host_component(k) + ".log",
                    None,
                    [f"{v}\n".encode(encoding)],
                    encoding,
                )

    def sftp(self, src: str, dst: str | None = None, attrs: Any = None) -> dict[str, Any]:
        """SFTP a file (put) to all nodes"""
        for k in self:
            t = self.connections[k]
            if k in self.disabled:
                continue
            if isinstance(t, paramiko.Transport) and t.is_authenticated():
                job = self.dispatcher.submit(sftp_thread, k, t, src, dst, attrs)
            elif session_without_sftp(t):
                # Transfer dials paramiko per host - the same per-host
                # fallback a tunneled socket already takes
                spec = self.host_specs.get(k)
                job = self.dispatcher.submit(
                    sftp_dial_thread,
                    k,
                    spec,
                    self.auth,
                    self.get_ssh_config(k, spec),
                    src,
                    dst,
                    attrs,
                )
            else:
                # Parked failure, tunnel socket, or a transport that never
                # authenticated: unreachable, skipped as before
                continue
            self.pending[job] = k
        total = len(self.pending)

        result = {}
        last_interrupt: float = 0
        while self.pending:
            try:
                for pid, summary in self.dispatcher.async_results():
                    host = self.pending.pop(pid)
                    result[host] = summary
                    if not summary.completed:
                        self.console.message(f"{str(host)} - {repr(summary.result)}", "EXCEPTION")
                    self.console.status(
                        f"Completed on {int(total - len(self.pending)):d}/{int(total):d} hosts"
                    )
            except UnfinishedJobs:
                pass
            except KeyboardInterrupt:
                # Two-press, like run_command: a transfer already running
                # cannot be interrupted mid-put (sftp_thread has no abort
                # point), and the old "Transfer ignored" message was true
                # only in the sense that the Ctrl-C changed nothing - the
                # loop kept waiting anyway, transfers included.
                if time.time() - last_interrupt < 2.0:
                    abandoned = len(self.pending)
                    self.pending.clear()
                    self._abandon_dispatcher()
                    self.console.message(
                        f"<Ctrl-C> Stopped waiting for {abandoned:d} transfer(s) still running."
                    )
                    break
                last_interrupt = time.time()
                in_flight = sorted(str(k) for k in self.pending.values())
                self.console.message(
                    f"<Ctrl-C> {len(in_flight):d} transfer(s) still running: "
                    f"{', '.join(in_flight)} - press <Ctrl-C> again to stop waiting"
                )
        self.last_result = result
        self.console.status("Ready")
        return result

    def status(self) -> list[tuple[str, str]]:
        """Return a combined list of connection status text messages"""
        good = []
        bad = []
        for k in self:
            t = self.connections[k]
            connect_time = self.connect_timings.get(k, -1)
            if is_session(t):
                if not t.is_active():
                    bad.append((k, f"({connect_time:7.3f}s) Not connected"))
                elif not t.is_authenticated():
                    bad.append(
                        (
                            k,
                            f"({connect_time:7.3f}s) Connected to {peer_address(t)[0]} / not authenticated",
                        )
                    )
                elif k in self.disabled:
                    good.append(
                        (
                            k,
                            f"({connect_time:7.3f}s) Authenticated as {t.get_username()} to {peer_address(t)[0]} (Disabled)",
                        )
                    )
                else:
                    good.append(
                        (
                            k,
                            f"({connect_time:7.3f}s) Authenticated as {t.get_username()} to {peer_address(t)[0]}",
                        )
                    )
            else:
                # Same width as the connected rows above, so *info columns line up
                bad.append((k, f"({connect_time:7.3f}s) {str(t)}"))
        return good + bad

    def connection_summary(self) -> tuple[int, int, int, int, int]:
        """Determine counts of various connection statuses"""
        ready = disabled = failed_auth = failed_connect = dropped = 0
        for k, t in self.connections.items():
            if is_session(t):
                if not t.is_active():
                    dropped += 1
                elif not t.is_authenticated():
                    failed_auth += 1
                elif k in self.disabled:
                    disabled += 1
                else:
                    ready += 1
            else:
                failed_connect += 1
        return (ready, disabled, failed_auth, failed_connect, dropped)

    def locate(self, s: str) -> str | None:
        """Lookup cluster entry - keys may be an IP address object, not a string"""
        # Trivial case, string to string match
        if s in self.connections:
            return s
        # Loop and compare string conversion of key to s
        for k in self.connections:
            if str(k) == s:
                return k
        return None

    def __iter__(self) -> Iterator[str]:
        """Get connection keys in (hybrid) sorted order"""

        def hybrid_key(x: str) -> tuple[str, str]:
            return (str(type(x)), x)

        result = sorted(self.connections.keys(), key=hybrid_key)
        return iter(result)

    def __enter__(self) -> Cluster:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        # An unclosed Cluster leaves daemon threads writing to stdout
        # during interpreter finalization, which can crash Python at exit
        self.close_connections()

    def close_connections(self) -> None:
        """Disconnect from all remote hosts and stop the dispatcher threads"""
        for k in list(self.connections):
            t = self.connections.pop(k)
            if id(t) in self._borrowed:
                # Lent to us: signoff/close would hit the giver's sessions.
                # star_add's explicit migration transfers ownership instead
                continue
            self.dispatcher.submit(
                self.backend.close, t, self.defaults.get("force_tty.signoff", "")
            )
        # Bound the drain: dispatcher.wait() is inQ.join(), which never
        # returns while one close job is parked on an interactive password
        # prompt or a socket with no timeout. On timeout the stragglers are
        # abandoned - terminate() reaps the pool, and a late task_done()
        # from a job that eventually returns lands on a dead queue harmlessly.
        if not self.dispatcher.wait(timeout=CLOSE_DRAIN_TIMEOUT):
            logging.getLogger("radssh").warning(
                "close_connections: %d dispatch job(s) still running after %gs - abandoning them",
                self.dispatcher.inQ.unfinished_tasks,
                CLOSE_DRAIN_TIMEOUT,
            )
        # Without this, every worker parks in inQ.get() forever: each
        # Cluster starts up to max_threads daemon threads that a plain
        # close never reclaimed, and every derived cluster (tunnel, mux,
        # *add) added its own pool per call. One-way — submit() refuses
        # work after this, matching the documented "call when you are
        # done" contract of close_connections().
        self.dispatcher.terminate()
        # Back end wide resources outlive no session: the Mitogen broker
        # ends its ssh children, which is what ends their remote interpreters
        self.backend.shutdown()
        # Release the lazily-opened agent socket; the property reopens on
        # demand, so this is safe even when the AuthManager is shared
        self.auth.close()
        # Replacement managers reauth() created but did not adopt
        for auth in self._retired_auth:
            auth.close()
        self._retired_auth.clear()
