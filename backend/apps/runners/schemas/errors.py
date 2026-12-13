"""API representation of runner RPC failures (Git, editor and voice calls)."""

from __future__ import annotations

from ninja import Status

from apps.runners.exceptions import (
    RunnerOfflineError,
    RunnerTimeoutError,
    WorkspaceStateError,
)
from common.exceptions import ConflictError, NotFoundError, ServiceError
from common.schemas import ErrorOut

#: Errors a runner RPC route answers with ``git_error_to_response``: service
#: refusals, invalid input, failed or timed out runner calls and transport
#: errors. Anything else is a programming error and fails the request.
RUNNER_CALL_ERRORS = (ServiceError, ValueError, RuntimeError, OSError)


#: Status and code of each runner RPC error, most specific first; a ``None``
#: code keeps the service error's own code.
_RPC_ERROR_ANSWERS: tuple[tuple[type[Exception], int, str | None], ...] = (
    (NotFoundError, 404, None),
    (RunnerTimeoutError, 504, "runner_timeout"),
    (RunnerOfflineError, 409, "runner_offline"),
    (WorkspaceStateError, 409, "workspace_conflict"),
    (ConflictError, 409, None),
    (ValueError, 400, "validation_error"),
)


def git_error_to_response(exc: Exception) -> Status[ErrorOut]:
    """Map runner RPC errors of Git, editor and voice calls to ``ErrorOut``."""
    message = str(exc)
    for kind, status, code in _RPC_ERROR_ANSWERS:
        if isinstance(exc, kind):
            own_code = exc.code if isinstance(exc, ServiceError) else ""
            return Status(status, ErrorOut(detail=message, code=code or own_code))
    lowered = message.lower()
    if isinstance(exc, RuntimeError) and any(
        marker in lowered for marker in ("timed out", "timeout")
    ):
        return Status(504, ErrorOut(detail=message, code="runner_timeout"))
    return Status(502, ErrorOut(detail=message, code="runner_call_failed"))
