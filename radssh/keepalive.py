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
RadSSH Keepalive Module
Extension to Paramiko to perform keepalive global-requests with
response, so we can tell if the remote server is responding, instead
of just padding out the local Send-Q buffer with unsendable data.
"""

import logging
import struct
import threading
from typing import Any

import paramiko

_ABSENT = object()  # distinguishes "no slot" from a stored None


class ServerNotResponding(Exception):
    """
    Raised when (threshold) keepalive messages in a row fail to get
    any response, allowing better detection of severed connection.
    """

    pass


class KeepAlive:
    """
    Transport global_request() is not able to handle the scenario that
    KeepAlive test requires. The "wait" parameter, if True, will include
    in the request "want reply", but blocks the calling thread trying
    to read the reply; if False, the calling thread is not blocked, but
    the global-request is sent without "want reply" set, so there is
    nothing on the client side that indicates that the remote server
    ever got the keepalive message. Sent messages wind up in the socket
    Send-Q buffer, and no errors get detected by this process.

    This class sets up a way to send the global-request message with the
    "want reply" set, but does not block waiting for responses. After a
    short wait, if the ACK is not picked up, a counter for the number of
    pending requests is incremented, and only when it exceeds a specified
    threshold will a possible Exception be raised.

    Implementation note: this slot, Transport.completion_event, is also
    used by paramiko's own wait=True global_request() and by rekey() -
    the transport thread sets whichever Event is installed when a reply
    or a kex completion arrives. Those users never overlap with this one
    today: KeepAlive exists only inside an exec_command call (and only
    pings while that command is idle), while port-forward requests and
    rekeys happen at the prompt or during connect. Two waiters on the
    slot at once would let one consume the other's wake-up, so keep
    wait=True global requests out of in-flight command execution if
    this module changes.

    The ping() call will fabricate a suitable keepalive global-request
    message, and use the transport completion_event to track the confirming
    response from the remote server. Oddly, RFC 4254 does not specify a
    keepalive global-request message; the operation relies on the requirement
    that the remote end MUST reply to global-request, even if the reply
    is a SSH_MSG_REQUEST_FAILURE. There is nothing special about the
    string "keepalive@openssh.com". All that is needed is that the server
    sends some response, even if it is a failure, to set the Event.
    """

    def __init__(self, transport: Any, threshold: int = 5) -> None:
        self.transport = transport
        self.threshold = threshold
        # Save the slot this overwrites so restore() can put it back: the
        # transport must not keep a foreign Event after the command ends.
        # paramiko's slot EXISTS from Transport.__init__ on (as None), so
        # "another waiter" is a live Event, not a present attribute - the
        # old attribute test read the empty slot as a second waiter and
        # warned on every exec_command.
        self._prior_event = getattr(transport, "completion_event", _ABSENT)
        if self._prior_event is not _ABSENT and self._prior_event is not None:
            logging.getLogger("radssh").warning(
                "KeepAlive: transport %s completion_event already in use by another waiter",
                getattr(transport, "name", "?"),
            )
        self.transport.completion_event = threading.Event()
        self.pending_count = 0

    def restore(self) -> None:
        """Put transport.completion_event back the way KeepAlive found it."""
        if self._prior_event is _ABSENT:
            self.transport.__dict__.pop("completion_event", None)
        else:
            self.transport.completion_event = self._prior_event

    def ping(self) -> bool:
        m = paramiko.Message()
        m.add_byte(struct.pack("b", paramiko.common.MSG_GLOBAL_REQUEST))
        m.add_string("keepalive@openssh.com")
        m.add_boolean(True)
        # Clear before send: only this request's reply may count. (Residual:
        # a reply landing between clear() and send still sets it once; a
        # per-ping Event is not worth it for a one-cycle delay.)
        self.transport.completion_event.clear()
        self.transport._send_user_message(m)
        self.transport.completion_event.wait(0.1)
        if self.transport.completion_event.is_set():
            self.transport.completion_event.clear()
            self.pending_count = 0
            return True
        self.pending_count += 1
        if self.pending_count > self.threshold:
            raise ServerNotResponding(self.transport.name)
        return False
