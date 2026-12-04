"""HostResult (radssh.results): the normalized per-host record.

from_job's derivation table is the whole contract: exec_command can exit
normally, abort mid-flight (quota, Ctrl-C, server not responding — even
with a force_tty session's return code forced to 0), never start, or
raise out of the dispatcher. Each shape gets a distinct test so a change
to the completion markers or the failure convention fails loudly.
"""

import dataclasses
from types import SimpleNamespace

import pytest

from radssh import ssh
from radssh.dispatcher import JobSummary
from radssh.results import HostResult


def _command_job(rc=0, detail="*** Complete ***", stdout=b"out", stderr=b"err"):
    result = ssh.CommandResult(
        command="uptime",
        return_code=rc,
        status=detail,
        stdout=stdout,
        stderr=stderr,
    )
    return JobSummary(True, 0, result, 1000.0)


def _raised_job(exc):
    return JobSummary(False, 1, exc, 1000.0)


def test_completed_job_maps_to_ok():
    record = HostResult.from_job("alpha", _command_job())
    assert record.host == "alpha"
    assert record.status == "ok"
    assert record.ok
    assert record.command == "uptime"
    assert record.return_code == 0
    assert record.stdout == b"out"
    assert record.stderr == b"err"
    assert record.detail == "*** Complete ***"
    assert record.error is None
    assert record.start_time == 1000.0
    assert isinstance(record.end_time, float)


def test_nonzero_return_code_is_failed_but_not_an_error():
    # The remote command failed; the job itself did not.
    record = HostResult.from_job("alpha", _command_job(rc=42))
    assert record.status == "failed"
    assert not record.ok
    assert record.return_code == 42
    assert record.error is None


def test_raised_job_is_failed_with_exception_text():
    record = HostResult.from_job("alpha", _raised_job(ValueError("connection lost")))
    assert record.status == "failed"
    assert record.error is not None and "connection lost" in record.error
    assert record.return_code is None
    assert record.stdout == b""
    assert record.command == ""


def test_mid_flight_abort_with_zero_code_is_failed():
    # force_tty sessions get return_code forced to 0, so a quota or Ctrl-C
    # abort still carries 0 — rc alone would report this as ok. The
    # completion marker is the only truth.
    record = HostResult.from_job(
        "alpha", _command_job(rc=0, detail="*** Time Limit (5) Reached ***")
    )
    assert record.status == "failed"
    assert record.detail == "*** Time Limit (5) Reached ***"


def test_skipped_before_start_is_failed():
    # exec_command never opened a channel (transport not authenticated):
    # return_code stays None and the marker says so.
    record = HostResult.from_job("alpha", _command_job(rc=None, detail="*** Skipped ***"))
    assert record.status == "failed"
    assert record.return_code is None


def test_presumed_complete_counts_as_ok_and_keeps_detail():
    # The tty caveat stays observable: ok, but detail says the session was
    # only presumed finished (quiet for 30s, no real exit status).
    record = HostResult.from_job("alpha", _command_job(detail="*** Presumed Complete ***"))
    assert record.status == "ok"
    assert record.detail == "*** Presumed Complete ***"


def test_appended_diagnostics_do_not_break_marker_match():
    # exec_command concatenates StreamBuffer discard notes directly onto
    # the marker; matching is prefix-based so the note survives verbatim.
    detail = "*** Complete *** StreamBuffer encountered 2 discards"
    record = HostResult.from_job("alpha", _command_job(detail=detail))
    assert record.status == "ok"
    assert record.detail == detail


def test_str_output_is_normalized_to_bytes():
    # Belt-and-braces at the HostResult boundary: CommandResult rejects str
    # at construction now, but a completed job's result can be any
    # result-shaped object a plugin parked there. The model guarantees
    # bytes either way.
    job = JobSummary(
        True,
        0,
        SimpleNamespace(
            command="note",
            return_code=0,
            status="*** Complete ***",
            stdout="Transferred 5 bytes",
            stderr="",
        ),
        1000.0,
    )
    record = HostResult.from_job("alpha", job)
    assert record.stdout == b"Transferred 5 bytes"
    assert record.stderr == b""


def test_unreachable_record():
    plain = HostResult.unreachable("alpha")
    assert plain.status == "unreachable"
    assert not plain.ok
    assert plain.return_code is None
    assert plain.start_time is None and plain.end_time is None
    assert plain.command == ""
    assert HostResult.unreachable("alpha", command="uptime").command == "uptime"


def test_record_is_frozen():
    record = HostResult.from_job("alpha", _command_job())
    with pytest.raises(dataclasses.FrozenInstanceError):
        record.status = "failed"


def test_cluster_results_maps_last_result():
    # Mirror of the log_result tests: construct without connecting, drive
    # last_result directly, close in finally.
    cluster = ssh.Cluster([], defaults={"ssh_config": ""})
    try:
        assert cluster.results() == {}
        cluster.last_result = {
            "alpha": _command_job(),
            "beta": _raised_job(ValueError("boom")),
        }
        results = cluster.results()
        assert set(results) == {"alpha", "beta"}
        assert results["alpha"].status == "ok"
        assert results["beta"].status == "failed"
    finally:
        cluster.close_connections()


def test_result_without_command_result_shape_is_normalized():
    # _as_bytes already defends stdout/stderr against odd plugin-parked
    # results; .status/.return_code/.command must be equally tolerant
    job = JobSummary(True, 1, "just a string")
    record = HostResult.from_job("alpha", job)
    assert record.status == "failed"
    assert record.return_code is None
    assert record.command == ""
    assert record.detail == ""
    # a non-command object carries no stdout: normalized to empty bytes,
    # not an AttributeError on .status
    assert record.stdout == b""
    assert record.stderr == b""
