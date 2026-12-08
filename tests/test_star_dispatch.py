"""Behavior tests for the *-commands whose paths no other unit file reaches.

The podman fleet sweep (benchmarks/star_sweep.py) proves every command is
delivered over real SSH, and test_sweep_inventory.py pins the set of
registered commands statically; this file owns each command's behavior on a
real ``Cluster`` with fake transports - no network. One claim, one level:
delivery lives in the sweep, behavior lives here.

Built-in commands dispatch through their registry via ``_call``, so a
``KeyError`` there means a built-in dropped out of ``*help``; plugin
commands are driven at their handler level, and the sweep inventory owns
the registries themselves.
"""

import builtins
import os
import subprocess  # nosec B404
from pathlib import Path
from types import SimpleNamespace

import paramiko
import pytest

import radssh.ssh as ssh
from radssh.authmgr import AuthManager
from radssh.extra_plugins import swedish_chef
from radssh.plugins import alias as alias_plugin
from radssh.plugins import auth as auth_plugin
from radssh.plugins import banner as banner_plugin
from radssh.plugins import jumpbox, ssh_key
from radssh.plugins import sftp as sftp_plugin
from radssh.plugins import vcr as vcr_plugin
from radssh.plugins.add_drop import star_add, star_drop
from radssh.plugins.grep import star_error, star_noerror
from radssh.star_commands import commands as builtin_commands
from radssh.star_commands import star_result


def _call(registry, name, cluster, logdir, *args):
    """Dispatch through a registry, resolving StarCommand wrappers."""
    entry = registry[name]  # KeyError here means the command dropped out
    handler = entry.handler if hasattr(entry, "handler") else entry
    return handler(cluster, logdir, name, *args)


def _job(rc=0, stdout=b"", completed=True, stderr=b""):
    """A JobSummary-shaped result for cluster.last_result."""
    result = ssh.CommandResult(
        command="hostname",
        return_code=rc,
        status="*** Complete ***",
        stdout=stdout,
        stderr=stderr,
    )
    return SimpleNamespace(completed=completed, result=result, start_time=0.0, end_time=0.5)


class _FakeTransport(paramiko.Transport):
    """Enough transport surface for status/enable/fwd/drop paths.

    A Transport subclass (as in test_ssh.py) so isinstance checks in *drop,
    *status and *fwd see a real transport: a plain object would be read as
    "unauthenticated" and dropped by bare *drop.
    """

    def __init__(self, host="192.0.2.1", port=22, forward=40000):
        # Transport is a Thread subclass; start no thread
        import threading

        threading.Thread.__init__(self)
        self.host = host
        self.port = port
        self.forward = forward
        self.closed = False
        self.remote_version = "SSH-2.0-OpenSSH_9.9"
        self.auth_banner = None  # servers that send a pre-auth message set this

    def get_banner(self):
        return self.auth_banner

    def is_authenticated(self):
        return not self.closed

    def is_active(self):
        return not self.closed

    def close(self):
        self.closed = True

    def getpeername(self):
        return (self.host, self.port)

    def request_port_forward(self, bind_address, port, handler):
        self.bound = (bind_address, port)
        return self.forward


@pytest.fixture
def cluster():
    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    try:
        yield cluster
    finally:
        cluster.close_connections()


def _add_hosts(cluster, *labels):
    for index, label in enumerate(labels):
        cluster.connections[label] = _FakeTransport(host=f"192.0.2.{index + 1}")
    return cluster


# ---------------------------------------------------------------- built-ins


def test_help_lists_registered_commands_and_resolves_one(capsys):
    # *? is the documented alias and must stay wired to the same handler
    assert "*?" in builtin_commands and "*retry" in builtin_commands

    _call(builtin_commands, "*help", None, None)
    out = capsys.readouterr().out
    assert "*retry -" in out
    assert "*exit -" in out

    _call(builtin_commands, "*help", None, None, "retry")
    assert "Help for *retry" in capsys.readouterr().out


def test_status_before_any_command_says_so(cluster, capsys):
    # Real-SSH sweep: *status typed as the first command must not raise
    _call(builtin_commands, "*status", cluster, None)
    assert "no command has been run" in capsys.readouterr().out


def test_status_itemizes_each_host_return_code(cluster, capsys):
    _add_hosts(cluster, "h1", "h2")
    cluster.last_result = {"h1": _job(rc=0), "h2": _job(rc=1)}

    _call(builtin_commands, "*status", cluster, None)
    out = capsys.readouterr().out
    assert "h1: *** Complete *** - Return Code [0]" in out
    assert "h2: *** Complete *** - Return Code [1]" in out


def test_enable_narrows_by_pattern_and_bare_enable_resets(cluster):
    _add_hosts(cluster, "h1.example", "h2.example")

    _call(builtin_commands, "*enable", cluster, None, "h2.example")
    assert cluster.disabled == {"h1.example"}

    # bare *enable, and *enable *, both restore everything
    _call(builtin_commands, "*enable", cluster, None)
    assert cluster.disabled == set()
    _call(builtin_commands, "*enable", cluster, None, "h2.example")
    _call(builtin_commands, "*enable", cluster, None, "*")
    assert cluster.disabled == set()


def test_chunk_sets_size_and_delay(cluster, capsys):
    _call(builtin_commands, "*chunk", cluster, None, "5", "2")
    assert (cluster.chunk_size, cluster.chunk_delay) == (5, 2.0)
    assert "chunk-factor is 5" in capsys.readouterr().out

    # *chunk 0 disables chunking (grouping 0 is falsy in Chunker.add)
    _call(builtin_commands, "*chunk", cluster, None, "0")
    assert cluster.chunk_size == 0


def test_output_mode_switches_and_rejects_garbage(cluster, capsys):
    _call(builtin_commands, "*output", cluster, None, "ordered")
    assert cluster.output_mode == "ordered"
    assert "Output mode set to ordered" in capsys.readouterr().out

    with pytest.raises(ValueError, match="Output mode must be one of"):
        _call(builtin_commands, "*output", cluster, None, "bogus")


def test_vars_sets_reports_and_validates_percent_names(cluster, capsys, monkeypatch):
    monkeypatch.setattr(builtins, "input", lambda prompt: "42")
    _call(builtin_commands, "*vars", cluster, None, "%ttl%")
    assert cluster.user_vars == {"%ttl%": "42"}

    capsys.readouterr()
    _call(builtin_commands, "*vars", cluster, None, "ttl")
    assert 'must start and end with "%"' in capsys.readouterr().out
    assert cluster.user_vars == {"%ttl%": "42"}  # rejected before prompting

    _call(builtin_commands, "*vars", cluster, None)
    assert "%ttl%" in capsys.readouterr().out


def test_get_collects_one_file_per_host_and_restores_output_mode(
    cluster, tmp_path, capsys, monkeypatch
):
    _add_hosts(cluster, "h1", "h2")
    runs = []

    def fake_run(template, initial_input=None):
        runs.append(template)
        return {h: _job(stdout=f"{h}-content\n".encode()) for h in cluster}

    monkeypatch.setattr(cluster, "run_command", fake_run)
    before = cluster.output_mode

    _call(builtin_commands, "*get", cluster, str(tmp_path), "/etc/hostname")

    assert runs == ["cat /etc/hostname"]  # one cluster-wide command, not per host
    for host in ("h1", "h2"):
        collected = tmp_path / "files" / host / "hostname"
        assert collected.read_bytes() == f"{host}-content\n".encode()
    # the settings() context must put output_mode back even on success
    assert cluster.output_mode == before
    assert f"Collecting files into {tmp_path}" in capsys.readouterr().out


def test_forward_registers_only_granted_listeners(cluster, capsys):
    _add_hosts(cluster, "granted", "denied")
    cluster.connections["denied"].forward = None  # server refused the request

    _call(builtin_commands, "*fwd", cluster, None, "127.0.0.1", "8080")

    assert "granted" in cluster.reverse_port
    assert "denied" not in cluster.reverse_port
    out = capsys.readouterr().out
    assert "Setting up remote port forwards to ('127.0.0.1', 8080)" in out
    assert "denied" in out.lower()


def test_exit_closes_connections_then_exits(cluster, monkeypatch):
    calls = []
    monkeypatch.setattr(cluster, "close_connections", lambda: calls.append("closed"))
    with pytest.raises(SystemExit):
        _call(builtin_commands, "*exit", cluster, None)
    assert calls == ["closed"]


# ------------------------------------------------------------------ plugins


def test_add_merges_a_new_subcluster_and_skips_known_hosts(cluster, capsys, monkeypatch):
    sub = SimpleNamespace(
        connections={"new1": _FakeTransport(host="203.0.113.11")},
        connect_timings={"new1": 0.01},
        host_specs={"new1": "root@new1.example:2222"},
        status=lambda: [("new1", "Authenticated as root to 203.0.113.11")],
        dispatcher=SimpleNamespace(terminate=lambda: None),
    )
    made = []
    shared = []

    def fake_cluster(hosts, auth=None, console=None, defaults=None, backend=None):
        made.append(list(hosts))
        shared.append(backend)
        return sub

    monkeypatch.setattr(ssh, "Cluster", fake_cluster)

    star_add(cluster, None, "*add", "new1")
    assert made == [[("new1", None)]]
    # the parent's back end, as *mux and *tunnel hand it over: a second
    # MitogenBackend per *add starts a second broker and arms its exit
    # hooks again, and the merged sessions never count down its _live set
    assert shared == [cluster.backend]
    assert "new1" in cluster.connections
    # the original addressing survives the merge: *retry/*auth dial
    # user@host:port through host_specs, not the bare label
    assert cluster.host_specs["new1"] == "root@new1.example:2222"
    assert "Added to cluster:" in capsys.readouterr().out

    capsys.readouterr()
    star_add(cluster, None, "*add", "new1")
    assert "Host new1 already connected" in capsys.readouterr().out
    assert len(made) == 1  # no second sub-cluster for a known host


def test_add_merges_a_host_whose_connect_was_abandoned(cluster, monkeypatch):
    # History: a Ctrl-C during the sub-cluster's connect parks the host in
    # connections with no connect_timings entry, and the merge read the
    # timing with [k] - KeyError mid-merge, half the hosts already added.
    # The fallback is status()'s own -1.
    sub = SimpleNamespace(
        connections={"new1": Exception("Failed to connect/Ctrl-C")},
        connect_timings={},
        host_specs={"new1": "new1.example"},
        status=lambda: [("new1", "(   -1.000s) Failed to connect/Ctrl-C")],
        dispatcher=SimpleNamespace(terminate=lambda: None),
    )
    monkeypatch.setattr(ssh, "Cluster", lambda *args, **kwargs: sub)

    star_add(cluster, None, "*add", "new1")
    assert "new1" in cluster.connections
    assert cluster.connect_timings["new1"] == -1


def test_drop_without_args_takes_disabled_and_named_hosts_close(cluster, capsys):
    _add_hosts(cluster, "h1", "h2")
    cluster.disabled.add("h2")
    # bookkeeping that must not outlive the connection it describes
    cluster.host_specs["h1"] = "root@h1.example:22"
    cluster.connect_timings["h1"] = 0.01
    cluster.reverse_port["h1"] = 40000
    cluster.mux["h1"] = b"brick"

    star_drop(cluster, None, "*drop")
    assert "h2" not in cluster.connections
    assert "h1" in cluster.connections
    assert "Dropping 1 disabled/unauthenticated connections" in capsys.readouterr().out

    star_drop(cluster, None, "*drop", "h1")
    assert cluster.connections == {}
    assert cluster.connections.get("h1") is None  # popped, not left dangling
    # stale state would let *retry/*auth/%port% address a gone connection
    assert "h1" not in cluster.host_specs
    assert "h1" not in cluster.connect_timings
    assert "h1" not in cluster.reverse_port
    assert "h1" not in cluster.mux


def test_auth_delegates_to_reauth_with_the_supplied_user(cluster, monkeypatch):
    seen = []
    monkeypatch.setattr(cluster, "reauth", lambda user: seen.append(user))

    auth_plugin.star_auth(cluster, None, "*auth")
    auth_plugin.star_auth(cluster, None, "*auth", "alice")

    assert seen == [None, "alice"]


def test_err_counts_a_non_commandresult_without_crashing(cluster):
    # Pre-fix: a completed job whose result was not CommandResult-shaped
    # raised AttributeError out of *err, surfacing as "Invoking *command
    # failed"). A result without a return_code counts as suspect
    _add_hosts(cluster, "odd")
    cluster.last_result = {"odd": SimpleNamespace(completed=True, result=object())}
    star_error(cluster, None, "*err")
    assert cluster.disabled == set()  # odd enabled as an error host


def test_err_and_noerr_enable_by_return_code(cluster):
    _add_hosts(cluster, "good", "bad", "dead")
    cluster.last_result = {
        "good": _job(rc=0),
        "bad": _job(rc=1),
        "dead": _job(rc=0, completed=False),  # failed jobs have no return code
    }

    star_error(cluster, None, "*err")  # any non-zero
    assert cluster.disabled == {"good", "dead"}

    star_noerror(cluster, None, "*noerr")  # rc == 0 only
    assert cluster.disabled == {"bad", "dead"}

    star_error(cluster, None, "*err", "1")  # specific code
    assert cluster.disabled == {"good", "dead"}


def test_record_pause_and_stop_roundtrip(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(vcr_plugin, "vcr", None)
    owner = SimpleNamespace(user_vars={})  # Recorder snapshots cluster.user_vars

    vcr_plugin.pause(owner, str(tmp_path), "*pause")
    assert "VCR not running" in capsys.readouterr().out

    tape = str(tmp_path / "tape")
    vcr_plugin.record(owner, str(tmp_path), "*record", tape)
    assert vcr_plugin.vcr is not None
    assert "Started new recording" in capsys.readouterr().out

    vcr_plugin.pause(owner, str(tmp_path), "*pause")
    assert "VCR paused" in capsys.readouterr().out
    assert not vcr_plugin.vcr.active
    vcr_plugin.pause(owner, str(tmp_path), "*pause")
    assert "VCR unpaused" in capsys.readouterr().out

    vcr_plugin.vcr.feed("hostname")
    vcr_plugin.record(owner, str(tmp_path), "*record")  # bare = stop and save
    assert "Finished recording saved to" in capsys.readouterr().out
    assert Path(tape).read_text().strip() == "hostname"
    assert vcr_plugin.vcr is None


def test_playback_replays_a_saved_tape(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(vcr_plugin, "vcr", None)
    owner = SimpleNamespace(user_vars={})
    tape = str(tmp_path / "tape")
    vcr_plugin.record(owner, str(tmp_path), "*record", tape)
    vcr_plugin.vcr.feed("echo TAPE-REC")
    vcr_plugin.record(owner, str(tmp_path), "*record")

    played = []
    owner = SimpleNamespace(defaults={}, user_vars={})  # playback passes cluster.defaults
    monkeypatch.setattr(
        vcr_plugin, "shell", lambda cluster, logdir, fh, defaults: played.append(fh.read())
    )
    vcr_plugin.playback(owner, str(tmp_path), "*playback", tape)

    assert played and "echo TAPE-REC" in played[0]
    assert f"Playback of {tape} complete" in capsys.readouterr().out
    vcr_plugin.shell = None  # avoid leaking a fake into a later test


def test_propagate_splits_a_port_bearing_label(capsys):
    import threading

    located = []
    pushed = {}

    class _Client:
        def get(self, path, destination):
            Path(destination).write_text("payload")

        def stat(self, path):
            return SimpleNamespace(st_size=7, st_mode=0o100644, st_uid=0, st_gid=0)

        def close(self):
            pass

    label = "root@192.0.2.5:2200"

    class _Transport(paramiko.Transport):
        # isinstance-guard contract: propagate_file requires a real
        # (socketless) paramiko Transport, not a duck-typed namespace
        def __init__(self):
            threading.Thread.__init__(self)

        def is_authenticated(self):
            return True

        def open_sftp_client(self):
            return _Client()

    fake = SimpleNamespace(
        locate=lambda name: located.append(name) or (name if name == label else None),
        connections={label: _Transport()},
        sftp=lambda src, dst, attrs=None: pushed.update(src=src, dst=dst, attrs=attrs),
    )

    sftp_plugin.propagate_file(fake, None, "*propagate", f"{label}:/etc/hostname")

    # split on the colon that introduces the path: the first colon would
    # look up "root@192.0.2.5", which is never in the cluster
    assert located == [label]
    assert pushed["dst"] == "/etc/hostname"
    assert pushed["attrs"].st_size == 7
    assert f"Fetching master copy of /etc/hostname from [{label}]" in capsys.readouterr().out


def test_propagate_unknown_host_names_the_whole_label(capsys):
    fake = SimpleNamespace(locate=lambda name: None, connections={}, sftp=None)
    sftp_plugin.propagate_file(fake, None, "*propagate", "root@192.0.2.5:2200:/etc/h")
    out = capsys.readouterr().out
    assert "Host [root@192.0.2.5:2200] does not appear" in out


def test_propagate_relative_path_keeps_the_first_colon_split(capsys):
    located = []
    fake = SimpleNamespace(
        locate=lambda name: located.append(name) or None,
        connections={},
        sftp=None,
    )
    sftp_plugin.propagate_file(fake, None, "*propagate", "host1:data.txt")
    assert located == ["host1"]


def test_pushkey_greps_before_appending(tmp_path, cluster, monkeypatch):
    keyfile = tmp_path / "id_test"
    subprocess.run(  # nosec B603
        ["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(keyfile), "-q"],
        check=True,
    )
    key = paramiko.Ed25519Key.from_private_key_file(str(keyfile))
    runs = []
    monkeypatch.setattr(
        cluster, "run_command", lambda template, initial_input=None: runs.append(template) or {}
    )

    ssh_key.push_key(cluster, None, "*pushkey", str(keyfile))

    assert len(runs) == 1
    command = runs[0]
    # Presence check first, append only on a miss - *pushkey must not duplicate
    assert 'grep -q -e "^ssh-ed25519' in command  # -e so an options-prefixed entry also matches
    assert '-e " ssh-ed25519' in command
    assert "|| echo" in command and ">> .ssh/authorized_keys" in command
    assert key.get_base64() in command


def test_pushkey_works_without_a_controlling_terminal(tmp_path, cluster, monkeypatch):
    # CI runners, cron, systemd units, and containers have no controlling
    # terminal, where os.getlogin() raises ENOTTY (errno 25) - all four CI
    # matrix legs failed on *pushkey for exactly this. The local-user lookup
    # must not need a tty, so force os.getlogin to fail the way a runner does.
    def no_tty(*_args, **_kwargs):
        raise OSError(25, "Inappropriate ioctl for device")

    monkeypatch.setattr(os, "getlogin", no_tty)
    keyfile = tmp_path / "id_test"
    subprocess.run(  # nosec B603
        ["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(keyfile), "-q"],
        check=True,
    )
    runs = []
    monkeypatch.setattr(
        cluster, "run_command", lambda template, initial_input=None: runs.append(template) or {}
    )

    ssh_key.push_key(cluster, None, "*pushkey", str(keyfile))

    assert len(runs) == 1
    # the comment tag still carries user@host without touching a terminal
    assert "@" in runs[0]


def test_jump_prints_the_jumpbox_cluster_status(capsys, monkeypatch):
    monkeypatch.setattr(jumpbox.jb, "cluster", None, raising=False)
    jumpbox.init(defaults={"ssh_config": ""}, auth=AuthManager(auth_file=None, try_auth_none=False))
    try:
        jumpbox.jump_info(None, None, "*jump")
        out = capsys.readouterr().out
        assert "*** Cluster Status ***" in out
    finally:
        jumpbox.jb.cluster.close_connections()


def test_alias_prints_loaded_definitions_or_says_none(capsys, monkeypatch):
    monkeypatch.setattr(alias_plugin, "aliases", {})
    alias_plugin.print_aliases(None, None, "*alias")
    assert "No local aliases loaded" in capsys.readouterr().out

    monkeypatch.setattr(alias_plugin, "aliases", {"ll": "ls -l"})
    alias_plugin.print_aliases(None, None, "*alias")
    out = capsys.readouterr().out
    assert "Aliases loaded:" in out
    assert "ll = 'ls -l'" in out


def test_history_lists_numbered_command_lines(capsys, monkeypatch):
    monkeypatch.setattr(alias_plugin, "gather_history", lambda: ["hostname", "*exit"])
    alias_plugin.star_history(None, None, "*history")
    out = capsys.readouterr().out
    assert "1 - hostname" in out
    assert "2 - *exit" in out


def test_chef_prints_its_demo_line(capsys):
    swedish_chef.star_bork(None, None, "*chef")
    assert "Bork bork bork" in capsys.readouterr().out


def test_banner_falls_back_to_the_identification_string(cluster):
    # get_banner() is the *auth* banner, which OpenSSH never sends: on
    # Paramiko 5 it returned None for every fleet host and *banner printed
    # "No SSH Banner Received", starving *grep/*match of content.
    _add_hosts(cluster, "h1", "h2")

    banner_plugin.banner(cluster, None, "*banner")

    for host in ("h1", "h2"):
        job = cluster.last_result[host]
        assert job.result.stdout == b"SSH-2.0-OpenSSH_9.9"
        assert job.result.stderr == b""


def test_banner_prefers_a_real_auth_banner_when_the_server_sends_one(cluster):
    transport = _FakeTransport()
    transport.auth_banner = b"Restricted access only"
    transport.remote_version = "SSH-2.0-OpenSSH_9.9"
    cluster.connections["chatty"] = transport

    banner_plugin.banner(cluster, None, "*banner")

    assert cluster.last_result["chatty"].result.stdout == b"Restricted access only"


def test_banner_reports_an_unconnected_host_on_stderr(cluster):
    # A label whose connection never became a Transport (refused, Ctrl-C,
    # *drop) still gets a record: its failure text lands on stderr, where
    # *grep and the err.log pick it up instead of reading as stdout
    cluster.connections["unreachable"] = OSError("connect refused")

    banner_plugin.banner(cluster, None, "*banner")

    result = cluster.last_result["unreachable"].result
    assert result.stdout == b""
    assert result.stderr == "connect refused".encode(
        cluster.defaults["character_encoding"], "xmlcharrefreplace"
    )


def test_banner_reports_absence_only_when_nothing_was_offered(cluster):
    transport = _FakeTransport()
    transport.remote_version = ""
    cluster.connections["silent"] = transport

    banner_plugin.banner(cluster, None, "*banner")

    result = cluster.last_result["silent"].result
    assert result.stdout == b""
    assert result.stderr == b"No SSH Banner Received"


def test_banner_names_a_live_session_on_another_back_end(cluster):
    # A Mitogen session is connected, not failed, but it exposes no
    # identification string: naming that beats the object repr the
    # not-a-Transport fallback used to print as if the host had errored.
    class _OtherBackendSession:
        def is_active(self):
            return True

        def is_authenticated(self):
            return True

    cluster.connections["mitogenhost"] = _OtherBackendSession()

    banner_plugin.banner(cluster, None, "*banner")

    result = cluster.last_result["mitogenhost"].result
    assert result.stdout == b""
    assert result.stderr == b"*banner needs a paramiko session"


# The *genders command and genders: resolver live in tests/test_genders_plugin.py,
# on a stub of the optional module - the old importorskip here skipped itself
# in every environment that ever ran CI.


def test_get_quotes_metacharacters_in_paths(cluster, tmp_path, capsys, monkeypatch):
    # *get must quote its path: an unquoted "cat {filename}" lets a path
    # next to a shell metacharacter become more remote command on every
    # enabled host - bypassing commands.forbidden/restricted, which see
    # only "*get"
    _add_hosts(cluster, "h1")
    runs = []

    def fake_run(template, initial_input=None):
        runs.append(template)
        return {h: _job(stdout=b"data\n") for h in cluster}

    monkeypatch.setattr(cluster, "run_command", fake_run)
    _call(builtin_commands, "*get", cluster, str(tmp_path), "/var/log/a.log; reboot")
    assert runs == ["cat '/var/log/a.log; reboot'"]
    capsys.readouterr()


def test_get_without_a_logdir_prints_a_message_and_runs_nothing(cluster, capsys, monkeypatch):
    # os.path.join(None, "files") raises TypeError, and the supported
    # empty (stdout-only) logdir would silently collect into ./files under
    # the operator's cwd. Empty logdir is documented support, so the
    # command refuses instead of guessing.
    _add_hosts(cluster, "h1")
    runs = []
    monkeypatch.setattr(
        cluster, "run_command", lambda template, initial_input=None: runs.append(template) or {}
    )
    _call(builtin_commands, "*get", cluster, None, "/etc/hosts")
    _call(builtin_commands, "*get", cluster, "", "/etc/hosts")
    out = capsys.readouterr().out
    assert out.count("*get needs a session logdir") == 2
    assert runs == []


def test_forwarding_closes_the_channel_when_the_connect_fails(monkeypatch):
    # Nothing will ever relay on the channel if the destination connect
    # fails: close it instead of parking it on the transport until
    # disconnect
    import radssh.star_commands as star_cmds

    def refuse(dest):
        raise ConnectionRefusedError("no route")

    monkeypatch.setattr(star_cmds.socket, "create_connection", refuse)
    closed = []
    channel = SimpleNamespace(get_name=lambda: "chan", close=lambda: closed.append(True))
    star_cmds.forwarding(channel, None, None)
    assert closed == [True]


def test_flow_relays_in_full_and_closes_both_ends():
    # send() could write a short segment (silent truncation), and any
    # error mid-relay skipped the closes (leaked socket + channel)
    import contextlib
    import socket as socket_mod

    from radssh.star_commands import flow

    a, a_peer = socket_mod.socketpair()
    b, b_peer = socket_mod.socketpair()
    try:
        a_peer.sendall(b"segment bytes")
        a_peer.close()  # EOF after the data: flow drains, then breaks
        flow(a, b)
        assert b_peer.recv(100) == b"segment bytes"  # delivered in full
        assert a.fileno() == -1  # both ends closed on the way out
        assert b.fileno() == -1
    finally:
        for s in (a_peer, b_peer):
            with contextlib.suppress(Exception):
                s.close()


def test_jump_lookup_without_a_target_reports_instead_of_raising(capsys):
    # rsplit("/", 1) on a bare "jump:bastion" yields one element and
    # hops[1] raised IndexError - name what the route is missing instead
    assert jumpbox.lookup("jump:bastion") is None
    assert "needs a target" in capsys.readouterr().out
    assert jumpbox.lookup("host1") is None  # not a jump route at all


def test_get_keeps_host_labels_inside_the_destination(cluster, tmp_path, capsys, monkeypatch):
    # A label with path separators or a dot component ("../escape") must
    # not join straight into the path: *get would write OUTSIDE
    # logdir/files
    _add_hosts(cluster, "../escape")
    monkeypatch.setattr(
        cluster,
        "run_command",
        lambda cmd, initial_input=None: {h: _job(stdout=b"data\n") for h in cluster},
    )
    _call(builtin_commands, "*get", cluster, str(tmp_path), "/etc/hostname")
    collected = tmp_path / "files" / "escape" / "hostname"
    assert collected.read_bytes() == b"data\n"
    # nothing escaped the files/ tree
    assert not (tmp_path / "escape").exists()
    assert not (tmp_path.parent / "escape").exists()


def test_get_skips_paths_with_no_file_name(cluster, tmp_path, capsys, monkeypatch):
    # "*get /etc/" splits to namepart "" - open() of the directory raised
    # IsADirectoryError mid-collection, after the fan-out already ran
    _add_hosts(cluster, "h1")
    runs = []
    monkeypatch.setattr(
        cluster, "run_command", lambda cmd, initial_input=None: runs.append(cmd) or {}
    )
    _call(builtin_commands, "*get", cluster, str(tmp_path), "/etc/")
    assert runs == []  # refused before any remote command went out
    assert "no file name to save as" in capsys.readouterr().out


def test_replay_recent_snapshots_before_iterating(monkeypatch, capsys):
    # replay_recent must iterate a snapshot: console_thread appends under
    # console_mutex while it runs, and iterating the live deque raises
    # RuntimeError on a Ctrl-C while other hosts still queue output.
    import builtins
    from collections import deque

    from radssh.console import RadSSHConsole

    console = RadSSHConsole(retain_recent=3)
    try:
        console.recent_history["h"] = deque(["first\n", "second\n"])
        real_print = builtins.print

        def appending_print(*args, **kwargs):
            if args and str(args[0]).startswith("STALLED"):
                console.recent_history["h"].append("raced-in\n")  # mutate mid-iteration
            real_print(*args, **kwargs)

        monkeypatch.setattr(builtins, "print", appending_print)
        console.replay_recent("h")  # must survive an append mid-iteration
    finally:
        monkeypatch.setattr(builtins, "print", real_print)
    out = capsys.readouterr().out
    assert "STALLED: first" in out and "STALLED: second" in out
    assert "raced-in" not in out  # a snapshot, not the live view the mutator grew


def test_bare_tar_prints_usage_instead_of_broadcasting(cluster, monkeypatch, capsys, tmp_path):
    # raw function registration: a bare *tar gets the synopsis, not a
    # pathless "tar -cv " broadcast to every host
    from radssh.plugins import tar as tar_plugin

    sent = []
    monkeypatch.setattr(cluster, "run_command", lambda *a, **k: sent.append(a) or {})
    tar_plugin.star_commands["*tar"](cluster, None, "*tar")
    assert sent == []
    assert "takes at least 1 argument" in capsys.readouterr().out
    tar_plugin.star_commands["*tar"](cluster, str(tmp_path), "*tar", "/etc/hosts")
    assert sent  # with the path, it fans out as before


def test_propagate_refuses_a_source_without_a_usable_connection(cluster, capsys):
    # a failed connect parks an Exception in connections: refuse by name
    # instead of raising AttributeError out of open_sftp_client()
    cluster.connections["src"] = OSError("failed connect")
    sftp_plugin.propagate_file(cluster, None, "*propagate", "src:/etc/hosts")
    assert "no authenticated connection" in capsys.readouterr().out


def test_pushkey_ensures_the_directory_and_matches_optioned_entries(cluster, monkeypatch):
    # ~/.ssh missing made both the grep and the append fail silently, and
    # the ^type-b64 grep missed an options-prefixed entry (duplicate push)
    monkeypatch.setattr(
        ssh_key,
        "_importKey",
        lambda f: SimpleNamespace(get_name=lambda: "ssh-ed25519", get_base64=lambda: "AAAAdata"),
    )
    commands = []
    monkeypatch.setattr(
        cluster, "run_command", lambda cmd, initial_input=None: commands.append(cmd) or {}
    )
    ssh_key.push_key(cluster, None, "*pushkey", "mykey")
    (cmd,) = commands
    assert cmd.startswith("mkdir -p .ssh && chmod 700 .ssh && ")
    assert '-e "^ssh-ed25519 AAAAdata"' in cmd  # plain entry
    assert '-e " ssh-ed25519 AAAAdata"' in cmd  # options-prefixed entry
    assert "|| echo" in cmd and ">> .ssh/authorized_keys" in cmd


def test_star_result_redirect_guards(cluster, monkeypatch, tmp_path, capsys):
    # split(">", 1) not split(">"): a second ">" exploded the 2-way unpack
    # with ValueError; an empty target died in open() with FileNotFoundError
    from radssh.star_commands import star_result

    monkeypatch.chdir(tmp_path)
    cluster.last_result = {"h1": _job(rc=0)}
    star_result(cluster, None, "*result > ")
    assert "Usage:" in capsys.readouterr().out
    star_result(cluster, None, "*result > out > file")
    capsys.readouterr()
    assert (tmp_path / "out > file").exists()  # odd name, but no crash


def _capture_console(cluster, monkeypatch):
    """Record what *result puts on the console queue instead of draining it."""
    captured = []
    monkeypatch.setattr(cluster.console.q, "put", captured.append)
    monkeypatch.setattr(cluster.console, "join", lambda: None)
    return captured


def test_star_result_replays_each_stream_under_its_own_tag(cluster, monkeypatch):
    # The replay loop was never entered by any test (the fixture cluster
    # has no hosts): stdout must carry the (host, False) tag and stderr the
    # (host, True) tag, or the console renders both as normal output
    _add_hosts(cluster, "h1", "ghost")
    cluster.last_result = {
        "h1": _job(rc=0, stdout=b"up 4 days\n", stderr=b"disk 91%\n"),
        # "ghost" is connected but has no result for the run, "gone.example"
        # has a result but is not in the session: neither reaches the console
        "gone.example": _job(rc=0, stdout=b"never shown\n"),
    }
    captured = _capture_console(cluster, monkeypatch)
    expected = [
        (("h1", False), "up 4 days\n"),
        (("h1", True), "disk 91%\n"),
    ]
    star_result(cluster, None, "*result")
    assert captured == expected
    # the shell's host arguments (*result h1) filter the same replay
    captured.clear()
    star_result(cluster, None, "*result", "h1")
    assert captured == expected


def test_star_result_redirect_writes_headers_and_streams_to_the_file(
    cluster, monkeypatch, tmp_path
):
    _add_hosts(cluster, "h1", "h2")
    cluster.last_result = {
        "h1": _job(rc=0, stdout=b"up 4 days\n", stderr=b"disk 91%\n"),
        "h2": _job(rc=7),
    }
    captured = _capture_console(cluster, monkeypatch)
    monkeypatch.chdir(tmp_path)
    star_result(cluster, None, "*result > run.txt")

    data = (tmp_path / "run.txt").read_bytes()
    # Each host gets a header naming host, command, status, rc, wall time
    assert b'<<< h1: "hostname" *** Complete *** - Return Code [0] took 0.5 seconds >>>' in data
    assert b'<<< h2: "hostname" *** Complete *** - Return Code [7] took 0.5 seconds >>>' in data
    # The captured streams land byte-exact after their header
    assert b"up 4 days\n" in data and b"disk 91%\n" in data
    assert data.endswith(b"\n\n")
    # ...while the console still receives them, and hears where the file went
    assert (("h1", False), "up 4 days\n") in captured
    assert (("*result", False), 'Output saved to file "run.txt"') in captured


def test_star_result_append_mode_keeps_earlier_runs(cluster, monkeypatch, tmp_path):
    _add_hosts(cluster, "h1")
    captured = _capture_console(cluster, monkeypatch)
    monkeypatch.chdir(tmp_path)
    cluster.last_result = {"h1": _job(rc=0, stdout=b"first\n")}
    star_result(cluster, None, "*result >> run.txt")
    cluster.last_result = {"h1": _job(rc=1, stdout=b"second\n")}
    star_result(cluster, None, "*result >> run.txt")

    data = (tmp_path / "run.txt").read_bytes()
    # Two runs, two headers, both bodies - "wb" mode here would erase the first
    assert data.count(b"<<< h1:") == 2
    assert b"first\n" in data and b"second\n" in data
    assert captured.count((("*result", False), 'Output saved to file "run.txt"')) == 2


def test_star_result_file_records_a_crashed_job_by_repr(cluster, monkeypatch, tmp_path):
    # A job whose result is an exception never became a CommandResult:
    # it goes to the file as Failed[repr] and to the console as highlighted
    # repr text, not through the stream path
    _add_hosts(cluster, "h1")
    cluster.last_result = {
        "h1": SimpleNamespace(
            completed=False, result=ValueError("kaboom"), start_time=0.0, end_time=0.5
        )
    }
    captured = _capture_console(cluster, monkeypatch)
    monkeypatch.chdir(tmp_path)
    star_result(cluster, None, "*result > run.txt")

    assert b"<<< h1: Failed [ValueError('kaboom')] >>>" in (tmp_path / "run.txt").read_bytes()
    assert (("h1", True), "ValueError('kaboom')") in captured


def test_star_chunk_validates_before_applying(cluster, capsys):
    # negatives would feed Chunker an empty leading chunk and time.sleep a
    # ValueError; a bad delay must not leave chunk_size already changed
    from radssh.star_commands import star_chunk

    star_chunk(cluster, None, "*chunk", "-1")
    assert "negative" in capsys.readouterr().out
    assert cluster.chunk_size is None
    star_chunk(cluster, None, "*chunk", "abc")
    assert "Usage:" in capsys.readouterr().out
    assert cluster.chunk_size is None
    star_chunk(cluster, None, "*chunk", "5", "-1")  # bad delay must not half-apply
    capsys.readouterr()
    assert cluster.chunk_size is None
    star_chunk(cluster, None, "*chunk", "2", "1")
    assert (cluster.chunk_size, cluster.chunk_delay) == (2, 1.0)
