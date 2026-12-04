"""Jumpbox route targets (review M4): a destination written host:2200 must
dial port 2200 through the jump, not lose the port to a hardcoded 22."""

import socket
from types import SimpleNamespace

import paramiko

import radssh.plugins.jumpbox as jumpbox_plugin


def test_jump_route_dials_the_target_port(monkeypatch):
    jumpbox_plugin.init(auth=SimpleNamespace(close=lambda: None), defaults={})
    opened = []
    jump = paramiko.Transport(socket.socket())
    try:
        monkeypatch.setattr(jump, "is_authenticated", lambda: True)
        monkeypatch.setattr(
            jump,
            "open_channel",
            lambda kind, dest, origin: opened.append((kind, dest, origin)) or object(),
        )
        # Plant the jump instead of dialing one: add_jumpbox's connect path
        # is out of scope here, the port split in do_jumpbox_connections is not
        monkeypatch.setattr(
            jumpbox_plugin,
            "add_jumpbox",
            lambda host: jumpbox_plugin.jb.cluster.connections.__setitem__(host, jump),
        )
        routes = list(jumpbox_plugin.lookup("jump:bastion/web1:2200,web2"))
        assert [dest for _kind, dest, _origin in opened] == [("web1", 2200), ("web2", 22)]
        assert [label for label, _host, _conn in routes] == [
            "bastion--web1:2200",
            "bastion--web2",
        ]
    finally:
        jump.close()
        jumpbox_plugin.jb.cluster.close_connections()
