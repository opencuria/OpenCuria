"""Git RPC: validate the request envelope, run the operation, echo the result."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any

import structlog

from src.generated import realtime_runner as protocol
from src.realtime import conform, json_object
from src.services.git.protocol import GIT_OPERATIONS, git_timeout_for

from .connection import Connection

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

    def failure(self, code: str, message: str) -> protocol.GitOperationResult:
        """Return a structured failure result for this request."""
        return {
            "workspace_id": self.workspace_id,
            "request_id": self.request_id,
            "operation": self.operation,
            "ok": False,
            "code": code,
            "message": message,
        }


class _InvalidGitRequestError(Exception):
    """A git request that fails validation, with its structured answer."""

    def __init__(self, code: str, message: str, log_event: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.log_event = log_event


@dataclass(frozen=True)
class _GitRequest:
    """A validated git operation request."""

    workspace_id: uuid.UUID
    operation: str
    repo_path: str | None
    args: dict[str, Any]


def _git_workspace(raw_workspace_id: str, operation: str) -> uuid.UUID:
    """Reject unknown operations (without a task) and invalid workspace ids."""
    if operation not in GIT_OPERATIONS:
        raise _InvalidGitRequestError(
            "unknown_operation",
            f"Unknown git operation: {operation!r}",
            "git_operation_unknown_operation",
        )
    try:
        return uuid.UUID(raw_workspace_id)
    except ValueError:
        raise _InvalidGitRequestError(
            "invalid_workspace_id",
            f"Invalid workspace_id: {raw_workspace_id!r}",
            "git_operation_invalid_workspace",
        ) from None


class GitHandlers(Connection):
    """Run ``git:operation`` requests as cancellable tasks."""

    def _register_git_handlers(self) -> None:
        """Register the git operation event."""
        self._on(
            protocol.GIT_OPERATION, self._on_git_operation, self._refuse_git_operation
        )

    async def _refuse_git_operation(self, payload: object, error: str) -> None:
        """Answer an off-contract request that names its request_id, else log."""
        data = json_object(payload) or {}
        request_id, operation = data.get("request_id"), data.get("operation")
        if not isinstance(request_id, str) or not request_id.strip():
            # No request_id to correlate with: log only, as the
            # hardened backend would drop such a reply as well.
            logger.warning("git_operation_invalid_payload")
            return
        workspace_id = data.get("workspace_id")
        echo = _GitEcho(
            workspace_id if isinstance(workspace_id, str) else "",
            request_id,
            operation if isinstance(operation, str) else "",
        )
        code = "invalid_argument" if echo.operation.strip() else "invalid_request"
        await self._emit(protocol.GIT_OPERATION_RESULT, echo.failure(code, error))

    async def _on_git_operation(self, data: protocol.GitOperation) -> None:
        request_id, operation = data["request_id"], data["operation"]
        log = logger.bind(request_id=request_id, git_operation=operation)
        log.info("git_operation_received")
        # Trust boundary: request_id and operation are required non-empty
        # strings on EVERY result path (the backend drops replies without
        # them). A present request_id gets a structured validation error;
        # without one there is nobody to correlate with, so log only.
        if not request_id.strip():
            log.warning("git_operation_missing_request_id")
            return
        echo = _GitEcho(data["workspace_id"], request_id, operation)
        if not echo.operation.strip():
            await self._emit(
                protocol.GIT_OPERATION_RESULT,
                echo.failure(
                    "invalid_request",
                    "request_id and operation are required non-empty strings",
                ),
            )
            log.warning("git_operation_invalid_request")
            return
        try:
            self._reject_duplicate(request_id)
            workspace_id = _git_workspace(data["workspace_id"], echo.operation)
        except _InvalidGitRequestError as rejection:
            await self._emit(
                protocol.GIT_OPERATION_RESULT,
                echo.failure(rejection.code, rejection.message),
            )
            log.warning(rejection.log_event)
            return
        request = _GitRequest(
            workspace_id,
            echo.operation,
            data.get("repo_path"),
            dict(data.get("args", {})),
        )
        self._start_git_task(request, echo)

    def _reject_duplicate(self, request_id: str) -> None:
        """Refuse a request_id that is still in flight.

        Duplicates would make cancel ambiguous (the second task would replace
        the first in ``_running_tasks``); the first waiter keeps its
        correlation.
        """
        existing = self._running_tasks.get(f"git:{request_id}")
        if existing is not None and not existing.done():
            raise _InvalidGitRequestError(
                "conflict",
                f"Duplicate git request_id: {request_id!r}",
                "git_operation_duplicate_request_id",
            )

    def _start_git_task(self, request: _GitRequest, echo: _GitEcho) -> None:
        """Run the request as a cancellable task registered by request_id."""
        task_key = f"git:{echo.request_id}"
        task = asyncio.create_task(self._run_git_operation(request, echo, task_key))
        self._running_tasks[task_key] = task

        # Consume task exceptions on the event loop: without a done-callback
        # an unretrieved failure logs "Task exception was never retrieved".
        # The task already emits a structured git:operation_result for every
        # failure path, so the callback only drains the exception (identity
        # check: never pop a replacement task registered under a reused
        # request_id after cancel/finish).
        def consume_result(done: asyncio.Task[None]) -> None:
            if self._running_tasks.get(task_key) is task:
                self._running_tasks.pop(task_key, None)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(consume_result)

    async def _run_git_operation(
        self, request: _GitRequest, echo: _GitEcho, task_key: str
    ) -> None:
        """Execute the operation and send its result or a structured failure."""
        log = logger.bind(request_id=echo.request_id, git_operation=echo.operation)
        reply_echo = _GitEcho(
            str(request.workspace_id), echo.request_id, echo.operation
        )
        try:
            result = await asyncio.wait_for(
                self._service.git.execute_git_operation(
                    request.workspace_id,
                    request.operation,
                    request.repo_path,
                    dict(request.args),
                ),
                git_timeout_for(request.operation) + 30.0,
            )
            reply = {
                **{k: v for k, v in result.items() if k not in _ECHO_KEYS},
                "workspace_id": reply_echo.workspace_id,
                "request_id": reply_echo.request_id,
                "operation": reply_echo.operation,
            }
            await self._emit(
                protocol.GIT_OPERATION_RESULT,
                conform(protocol.GIT_OPERATION_RESULT, reply),
            )
        except asyncio.TimeoutError:
            await self._emit(
                protocol.GIT_OPERATION_RESULT,
                reply_echo.failure("timeout", "Git operation timed out"),
            )
            log.warning("git_operation_timeout")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._emit(
                protocol.GIT_OPERATION_RESULT,
                reply_echo.failure("git_failed", str(exc)),
            )
            log.exception("git_operation_failed")
        finally:
            # Only drop our own registration: without the identity check a
            # duplicate request could pop the newer task (or a cancel could
            # race a finishing task and swallow the cleanup of its
            # replacement).
            if self._running_tasks.get(task_key) is asyncio.current_task():
                self._running_tasks.pop(task_key, None)
