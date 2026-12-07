"""Suite-wide session state reset.

radssh.known_hosts caches loaded files in _loaded_files/_loaded_stats for
the life of the process - correct for a session-long shell, but a test
process that runs the suite twice in one interpreter carries the first
run's session-trusted keys into the second (mutmut's stats and clean runs
share one pytest import; the second run then fails on a conflicting
/dev/null entry). Clearing the cache at session start makes every run
start like a fresh process. Autouse fixture rather than pytest_sessionstart
so the timing does not depend on when this conftest is loaded.
"""

import logging

import pytest

import radssh.known_hosts as kh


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
