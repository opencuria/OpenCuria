"""Git RPC: validate the request envelope, run the operation, echo the result."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass

import structlog

from src.generated import realtime_runner as protocol
from src.realtime import conform, json_object
from src.services.git.protocol import (
    GIT_OPERATIONS,
    GIT_READ_OPERATIONS,
    git_timeout_for,
)

from .request_ledger import Reply
from .requests import (
    AfterRestart,
    Failure,
    RequestHandlers,
    envelope_of,
    text_of,
)

logger = structlog.get_logger(__name__)

#: Keys of the request echo; they win over any service result keys so the
#: hardened backend correlation can never be overridden.
_ECHO_KEYS = ("workspace_id", "request_id", "operation")


@dataclass(frozen=True)
class _GitEcho:
    """The correlation fields every ``git:operation_result`` repeats verbatim.

    Echo convention: request_id and operation stay the raw request values so
    the backend's exact string match cannot be fooled by ``str()`` coercion.
    """

    workspace_id: str
    request_id: str
    operation: str

    @classmethod
    def of(cls, data: object) -> _GitEcho:
        """Read the fields of a raw request, as far as they are text."""
        operation = text_of((json_object(data) or {}).get("operation"))
        return cls(**envelope_of(data), operation=operation)

    def failure(self, code: str, message: str) -> Reply[protocol.GitOperationResult]:
        """Return a structured failure result for this request."""
        return Reply(
            protocol.GIT_OPERATION_RESULT,
            {
                "workspace_id": self.workspace_id,
                "request_id": self.request_id,
                "operation": self.operation,
                "ok": False,
                "code": code,
                "message": message,
            },
        )


def _refuse_git(data: object, failure: Failure) -> Reply[protocol.GitOperationResult]:
    """Answer a request off the contract, or one that must not run again."""
    echo = _GitEcho.of(data)
    code = "invalid_argument" if echo.operation.strip() else "invalid_request"
    return echo.failure(failure.get("code", code), failure["error"])


def _after_restart(data: protocol.GitOperation) -> AfterRestart:
    """Only operations that change nothing may run twice."""
    reads = data["operation"] in GIT_READ_OPERATIONS
    return AfterRestart.RUN if reads else AfterRestart.REFUSE


class GitHandlers(RequestHandlers):
    """Run ``git:operation`` requests."""

    def _register_git_handlers(self) -> None:
        """Register the git operation event."""
        self._on_request(
            protocol.GIT_OPERATION, self._on_git_operation, _refuse_git, _after_restart
        )

    async def _on_git_operation(
        self, data: protocol.GitOperation
    ) -> Reply[protocol.GitOperationResult]:
        """Run an operation; every failure gets a structured answer."""
        echo = _GitEcho.of(data)
        operation = echo.operation
        log = logger.bind(request_id=echo.request_id, git_operation=operation)
        log.info("git_operation_received")
        if operation not in GIT_OPERATIONS:
            log.warning("git_operation_unknown_operation")
            if not operation.strip():
                return echo.failure("invalid_request", "operation must not be empty")
            message = f"Unknown git operation: {operation!r}"
            return echo.failure("unknown_operation", message)
        try:
            workspace_id = uuid.UUID(echo.workspace_id)
        except ValueError:
            log.warning("git_operation_invalid_workspace")
            message = f"Invalid workspace_id: {echo.workspace_id!r}"
            return echo.failure("invalid_workspace_id", message)
        try:
            result = await asyncio.wait_for(
                self._service.git.execute_git_operation(
                    workspace_id,
                    operation,
                    data.get("repo_path"),
                    dict(data.get("args", {})),
                ),
                git_timeout_for(operation) + 30.0,
            )
            reply = {
                **{k: v for k, v in result.items() if k not in _ECHO_KEYS},
                "workspace_id": echo.workspace_id,
                "request_id": echo.request_id,
                "operation": operation,
            }
            event = protocol.GIT_OPERATION_RESULT
            return Reply(event, conform(event, reply))
        except asyncio.TimeoutError:
            log.warning("git_operation_timeout")
            return echo.failure("timeout", "Git operation timed out")
        except Exception as exc:
            log.exception("git_operation_failed")
            return echo.failure("git_failed", str(exc))
