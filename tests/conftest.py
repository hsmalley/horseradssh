"""Suite-wide session state reset.

radssh.known_hosts caches loaded files in _loaded_files/_loaded_stats for
the life of the process - correct for a session-long shell, but a test
process that runs the suite twice in one interpreter carries the first
run's session-trusted keys into the second (mutmut's stats and clean runs
share one pytest import; the second run then fails on a conflicting
/dev/null entry). Clearing the cache at session start makes every run
start like a fresh process. Autouse fixture rather than pytest_sessionstart
so the timing does not depend on when this conftest is loaded.

A MitogenBackend construction arms process-wide exit hooks (atexit plus two
signal handlers) - right for a control node that owes its broker teardown,
wrong for a test process that must keep its own signal handling. Every test
records those hooks instead of applying them; a test that cares reads the
record.
"""

import logging
import signal
import threading
import types

import pytest

import radssh.known_hosts as kh
import radssh.mitogen_backend as mb


class _SignalRecorder:
    """The signal module contract the back end relies on, recorded.

    Constants pass through, getsignal reports SIG_DFL until something
    installs, and - like the real module - signal() refuses off the main
    thread, so the back end's worker-thread path is exercised for real.
    """

    SIG_DFL = signal.SIG_DFL
    SIGTERM = signal.SIGTERM
    SIGHUP = signal.SIGHUP

    def __init__(self):
        self.installed = {}

    def getsignal(self, event):
        return self.installed.get(event, signal.SIG_DFL)

    def signal(self, event, handler):
        if threading.current_thread() is not threading.main_thread():
            raise ValueError("signal only works in main thread")
        self.installed[event] = handler


class _AexitRecorder:
    """atexit.register, recorded."""

    def __init__(self):
        self.callbacks = []

    def register(self, callback):
        self.callbacks.append(callback)


@pytest.fixture(autouse=True)
def record_mitogen_exit_hooks(monkeypatch):
    hooks = types.SimpleNamespace(signal=_SignalRecorder(), atexit=_AexitRecorder())
    monkeypatch.setattr(mb, "signal", hooks.signal)
    monkeypatch.setattr(mb, "atexit", hooks.atexit)
    return hooks


@pytest.fixture(autouse=True)
def restore_root_log_level():
    # radssh_shell_main sets the ROOT logger level from its loglevel
    # setting - right for a real shell, but a test that runs it with
    # loglevel=ERROR would otherwise leave WARNING records from every
    # later test unlogged, failing plain-caplog assertions on whoever
    # happens to run next (file order hid it; mutmut's subset order
    # exposed it). Restore per test, like the cache reset below.
    root = logging.getLogger()
    level = root.level
    yield
    root.setLevel(level)


@pytest.fixture(scope="session", autouse=True)
def fresh_known_hosts_cache():
    with kh._lock:
        kh._loaded_files.clear()
        kh._loaded_stats.clear()
    yield
