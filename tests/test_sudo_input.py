"""Interactive input: feeding stdin to commands that prompt (sudo -S)."""

import radssh.shell
from radssh.console import RadSSHConsole, monochrome
from radssh.shell import prepare_sudo
from radssh.ssh import Cluster, CommandResult


def fake_result(cmd, return_code=0, stdout=b"", stderr=b""):
    return CommandResult(
        command=cmd, return_code=return_code, status="ok", stdout=stdout, stderr=stderr
    )


def make_cluster(**defaults):
    base = {"ssh_config": "", "output_mode": "stream"}
    base.update(defaults)
    return Cluster([], console=RadSSHConsole(formatter=monochrome), defaults=base)


def test_prepare_sudo_inserts_dash_s(monkeypatch):
    monkeypatch.setattr(radssh.shell, "user_password", lambda prompt: "hunter2")
    cmd, initial_input = prepare_sudo("sudo tail /var/log/syslog", ["sudo", "tail", "/var/log/x"])
    assert cmd == "sudo -S tail /var/log/syslog"
    assert initial_input == "hunter2\n"


def test_prepare_sudo_keeps_existing_dash_s(monkeypatch):
    monkeypatch.setattr(radssh.shell, "user_password", lambda prompt: "hunter2")
    cmd, initial_input = prepare_sudo("sudo -S id", ["sudo", "-S", "id"])
    assert cmd == "sudo -S id"
    assert initial_input == "hunter2\n"


def test_prepare_sudo_handles_absolute_path(monkeypatch):
    monkeypatch.setattr(radssh.shell, "user_password", lambda prompt: "hunter2")
    cmd, _ = prepare_sudo("/usr/bin/sudo id", ["/usr/bin/sudo", "id"])
    assert cmd == "/usr/bin/sudo -S id"


def test_prepare_sudo_empty_password_feeds_nothing(monkeypatch):
    monkeypatch.setattr(radssh.shell, "user_password", lambda prompt: "")
    cmd, initial_input = prepare_sudo("sudo id", ["sudo", "id"])
    assert cmd == "sudo -S id"
    assert initial_input is None


def test_run_command_forwards_initial_input(monkeypatch):
    seen = []

    def fake_exec(
        host, t, cmd, quota, streamQ, encoding="UTF-8", initial_input=None, abort_event=None
    ):
        seen.append((host, initial_input))
        return fake_result(cmd)

    monkeypatch.setattr("radssh.ssh.exec_command", fake_exec)
    cluster = make_cluster()
    cluster.connections = {"alpha": object(), "beta": object()}
    cluster.run_command("sudo -S id", initial_input="secret\n")
    assert seen == [("alpha", "secret\n"), ("beta", "secret\n")]


def test_run_command_omits_input_when_not_given(monkeypatch):
    seen = []

    def fake_exec(
        host, t, cmd, quota, streamQ, encoding="UTF-8", initial_input=None, abort_event=None
    ):
        seen.append(initial_input)
        return fake_result(cmd)

    monkeypatch.setattr("radssh.ssh.exec_command", fake_exec)
    cluster = make_cluster()
    cluster.connections = {"alpha": object()}
    cluster.run_command("uptime")
    assert seen == [None]


def test_run_command_refuses_input_for_persistent_session(monkeypatch):
    seen = []
    messages = []

    def fake_exec(
        host, t, cmd, quota, streamQ, encoding="UTF-8", initial_input=None, abort_event=None
    ):
        seen.append((host, initial_input))
        return fake_result(cmd)

    monkeypatch.setattr("radssh.ssh.exec_command", fake_exec)
    monkeypatch.setattr("radssh.ssh._uses_persistent_session", lambda t: True)
    cluster = make_cluster()
    cluster.connections = {"alpha": object()}
    monkeypatch.setattr(cluster.console, "message", lambda m, label="CONSOLE": messages.append(m))
    cluster.run_command("sudo -S id", initial_input="secret\n")
    # The password must not be sent where the line discipline echoes it back
    assert seen == [("alpha", None)]
    assert any("persistent tty session" in m for m in messages)
