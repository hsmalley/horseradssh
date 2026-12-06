"""Frozen per-host result records — the engine's result model.

Sequencing step 1 of docs/planning/03: one record per (operation, host)
so scripts, runbooks, and the deferred MCP server read results as data
instead of branching on JobSummary.completed and hoping .result carries
a CommandResult. The wire types (JobSummary, CommandResult) are
unchanged; this module is a read layer over them.

The status vocabulary is "ok" | "failed" | "unreachable" — the same words
the runbook format uses per (host, step). "skipped" stays a runbook-level
state: a raw command either ran or it did not.
"""

import os
from dataclasses import dataclass
from typing import Self

from .dispatcher import JobSummary

# exec_command's normal completion markers, as written to
# CommandResult.status. Everything else it can write — quota aborts,
# Ctrl-C, server-not-responding, skipped — means the command did not run
# to completion, even where a force_tty session's return code says 0.
# Fail closed: a marker added later maps to "failed" until added here.
NORMAL_COMPLETIONS = (
    "*** Complete ***",
    "*** Returned To Prompt ***",
    "*** Presumed Complete ***",
)


def safe_host_component(host: object) -> str:
    """A single path component naming `host` under a destination directory.

    Host labels are operator input (and *add/jump/file_lookup specs can
    carry odd shapes like ``10.0.0.0/8``): a label with a path separator
    or a dot component must never point per-host log/result files outside
    the directory they were told to write into. Lives here (not
    star_commands) so ssh.py can use it without an import cycle.
    """
    parts = [p for p in str(host).replace(os.sep, "/").split("/") if p not in ("", ".", "..")]
    return "_".join(parts) or "host"


def _as_bytes(value: object) -> bytes:
    """Keep HostResult's bytes promise whatever a completed job hands back.

    CommandResult rejects non-bytes at construction now, so this is
    belt-and-braces: it also normalizes any other result-shaped object a
    plugin may have parked in JobSummary.result.
    """
    return value if isinstance(value, bytes) else str(value).encode("utf-8")


def normal_completion(result: object) -> bool:
    """True when a command ran to one of exec_command's normal endings.

    The completion marker is the only reliable signal for force_tty
    sessions, whose return_code is forced to 0 whatever ended the command.
    Anything outside NORMAL_COMPLETIONS — quota abort, Ctrl-C, server not
    responding, skipped — means the command did not finish. Consumers that
    gate on return_code == 0 alone count an aborted force_tty run as a
    success; route them through this instead.
    """
    status = getattr(result, "status", None)
    return status is not None and any(
        str(status).startswith(marker) for marker in NORMAL_COMPLETIONS
    )


@dataclass(frozen=True, slots=True)
class HostResult:
    """One operation's outcome on one host."""

    host: str
    status: str  # ok | failed | unreachable
    command: str
    return_code: int | None  # None: no remote exit status was obtained
    stdout: bytes
    stderr: bytes
    start_time: float | None = None
    end_time: float | None = None
    detail: str = ""  # exec_command's completion marker, verbatim
    error: str | None = None  # exception text when the job itself raised

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @classmethod
    def from_job(cls, host: str, job: JobSummary) -> Self:
        """Normalize a (host, JobSummary) pair from a dispatcher result."""
        if not job.completed:
            # The dispatcher parks the exception itself in .result
            return cls(
                host,
                "failed",
                "",
                None,
                b"",
                b"",
                job.start_time,
                job.end_time,
                error=repr(job.result),
            )
        result = job.result
        detail = str(getattr(result, "status", ""))
        return_code = getattr(result, "return_code", None)
        status = "ok" if return_code == 0 and normal_completion(result) else "failed"
        return cls(
            host,
            status,
            str(getattr(result, "command", "")),
            return_code,
            _as_bytes(getattr(result, "stdout", b"")),
            _as_bytes(getattr(result, "stderr", b"")),
            job.start_time,
            job.end_time,
            detail=detail,
        )

    @classmethod
    def unreachable(cls, host: str, command: str = "") -> Self:
        """Record for a target that never ran (no connection, no job)."""
        return cls(host, "unreachable", command, None, b"", b"")
