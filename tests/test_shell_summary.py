"""The post-command summary must not trust a zero return code alone.

force_tty sessions get return_code forced to 0 whatever ended the
command, so the completion marker decides whether a host counts as a
completion — pre-fix the summary gated on rc == 0 and counted an
aborted run as a success.
"""

import pytest

from radssh.dispatcher import JobSummary
from radssh.shell import summarize_return_codes
from radssh.ssh import CommandResult


def _job(rc, status, job_id):
    result = CommandResult(
        command="show ip route",
        return_code=rc,
        status=status,
        stdout=b"partial output",
        stderr=b"",
    )
    return JobSummary(True, job_id, result, 1000.0)


def test_aborted_force_tty_run_counts_as_a_failure_not_a_completion():
    aborted = _job(0, "*** <Ctrl-C> Abort ***", 0)
    returned = _job(0, "*** Returned To Prompt ***", 1)
    nonzero = _job(1, "*** Complete ***", 2)

    completions, failures, elapsed = summarize_return_codes(
        {"r1": aborted, "r2": returned, "r3": nonzero}
    )

    assert completions == ["r2"]
    # The lying rc 0 groups under the marker; a normal end with a real
    # nonzero code still groups under that code
    assert failures["*** <Ctrl-C> Abort ***"] == ["r1"]
    assert failures[1] == ["r3"]
    assert elapsed > 0


def test_dispatcher_failures_group_under_none():
    raised = JobSummary(False, 0, ValueError("connection lost"), 1000.0)

    completions, failures, elapsed = summarize_return_codes({"r1": raised})

    assert completions == []
    assert failures == {None: ["r1"]}
    assert elapsed == 0.0


def test_session_complete_exits_zero_with_message_on_stdout(capsys):
    # F5: SystemExit("Session complete") exits 1 with the message on
    # stderr - a successful *tty session looked like a failure to any
    # wrapper script or && chain
    import radssh.shell

    with pytest.raises(SystemExit) as exc:
        radssh.shell._session_complete()
    assert exc.value.code == 0
    out = capsys.readouterr()
    assert out.out.strip() == "Session complete"
    assert out.err == ""


def test_importing_the_shell_module_does_not_create_ssh_dir(tmp_path):
    # R26: ~/.ssh was created at import time, surprising API users who
    # just imported the module; it now happens in radssh_shell_main
    import os
    import subprocess
    import sys

    env = dict(os.environ, HOME=str(tmp_path))
    code = (
        "import radssh.shell, os, sys; "
        "sys.exit(1 if os.path.exists(os.path.expanduser('~/.ssh')) else 0)"
    )
    res = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True)
    assert res.returncode == 0, res.stderr.decode()
