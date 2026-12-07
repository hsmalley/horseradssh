"""KeepAlive ping: ACK resets the counter, silence trips ServerNotResponding,
and the completion_event slot is always given back."""

import logging
import threading

import pytest

from radssh.keepalive import KeepAlive, ServerNotResponding


class _Transport:
    def __init__(self, respond=True, name="host1", prior_event=None):
        self.name = name
        self.respond = respond
        self.messages = []
        if prior_event is not None:
            self.completion_event = prior_event

    def _send_user_message(self, message):
        self.messages.append(message)
        if self.respond:
            self.completion_event.set()


def test_ping_ack_returns_true_and_resets_the_counter():
    t = _Transport()
    ka = KeepAlive(t, threshold=1)
    assert ka.ping() is True
    assert ka.pending_count == 0
    assert not t.completion_event.is_set()
    # one message went out per ping
    assert len(t.messages) == 1


def test_ping_silence_counts_then_recovers():
    t = _Transport(respond=False)
    ka = KeepAlive(t, threshold=2)
    assert ka.ping() is False
    assert ka.ping() is False
    assert ka.pending_count == 2
    # a response clears the streak instead of accumulating forever
    t.respond = True
    assert ka.ping() is True
    assert ka.pending_count == 0


def test_ping_raises_after_threshold_exceeded():
    t = _Transport(respond=False, name="box9")
    ka = KeepAlive(t, threshold=1)
    assert ka.ping() is False
    with pytest.raises(ServerNotResponding) as exc:
        ka.ping()
    assert exc.value.args[0] == "box9"


def test_restore_puts_back_a_preexisting_event():
    sentinel = object()
    t = _Transport(prior_event=sentinel)
    ka = KeepAlive(t)
    assert t.completion_event is not sentinel  # slot taken while pinging
    ka.restore()
    assert t.completion_event is sentinel


def test_a_live_prior_event_warns_before_the_slot_is_taken(caplog):
    # The warning names the real conflict - an Event another waiter
    # installed (paramiko's wait=True global_request or rekey) - with the
    # whole message, so a later wording change cannot pass on a substring
    prior = threading.Event()
    t = _Transport(prior_event=prior)
    with caplog.at_level(logging.WARNING):
        ka = KeepAlive(t)
    assert [record.getMessage() for record in caplog.records] == [
        "KeepAlive: transport host1 completion_event already in use by another waiter"
    ]
    ka.restore()
    assert t.completion_event is prior


def test_a_paramiko_shaped_empty_slot_is_not_another_waiter(caplog):
    # History: paramiko's Transport carries completion_event = None from
    # __init__ on, so the old slot-present test read the empty slot as a
    # second waiter and warned on every exec_command - radssh.log filled
    # with a claim that was false. None means nobody is waiting.
    t = _Transport()
    t.completion_event = None
    with caplog.at_level(logging.WARNING):
        ka = KeepAlive(t)
    assert caplog.records == []
    # and the empty slot goes back exactly as it was found
    ka.restore()
    assert t.completion_event is None


def test_restore_removes_the_slot_keepalive_added():
    t = _Transport()
    ka = KeepAlive(t)
    assert "completion_event" in t.__dict__
    ka.restore()
    assert "completion_event" not in t.__dict__


def test_ping_ignores_a_stale_ack_from_a_previous_ping():
    # Pre-fix: the event was cleared only AFTER being observed, so a late ACK
    # from ping N sat in the slot and ping N+1 counted it as its own reply -
    # one free detection cycle per late reply, delaying ServerNotResponding
    # on a dead connection
    t = _Transport(respond=False)
    ka = KeepAlive(t, threshold=5)
    t.completion_event.set()  # the stale ACK arrives before this ping
    assert ka.ping() is False
    assert ka.pending_count == 1
    assert not t.completion_event.is_set()
