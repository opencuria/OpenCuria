"""API representation of runner RPC failures (Git, editor and voice calls)."""

from __future__ import annotations

from ninja import Status

from apps.runners.exceptions import (
    RunnerOfflineError,
    RunnerTimeoutError,
    WorkspaceStateError,
)
from common.exceptions import ConflictError, NotFoundError
from common.schemas import ErrorOut


def git_error_to_response(exc: Exception) -> Status[ErrorOut]:
    """Map runner RPC errors of Git, editor and voice calls to ``ErrorOut``."""
    if isinstance(exc, NotFoundError):
        return Status(404, ErrorOut(detail=exc.message, code=exc.code))
    if isinstance(exc, RunnerTimeoutError):
        return Status(504, ErrorOut(detail=exc.message, code="runner_timeout"))
    if isinstance(exc, RunnerOfflineError):
        return Status(409, ErrorOut(detail=str(exc), code="runner_offline"))
    if isinstance(exc, WorkspaceStateError):
        return Status(409, ErrorOut(detail=str(exc), code="workspace_conflict"))
    if isinstance(exc, ConflictError):
        return Status(409, ErrorOut(detail=exc.message, code=exc.code))
    if isinstance(exc, ValueError):
        return Status(400, ErrorOut(detail=str(exc), code="validation_error"))
    if isinstance(exc, RuntimeError):
        message = str(exc)
        lowered = message.lower()
        if any(marker in lowered for marker in ("timed out", "timeout")):
            return Status(504, ErrorOut(detail=message, code="runner_timeout"))
        return Status(502, ErrorOut(detail=message, code="runner_call_failed"))
    return Status(502, ErrorOut(detail=str(exc), code="runner_call_failed"))
