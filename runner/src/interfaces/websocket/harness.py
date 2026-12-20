"""Harness RPC: runtime artifacts, command execution, background processes."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from dataclasses import dataclass
from typing import Any, TypedDict

import structlog

from src.generated import realtime_runner as protocol
from src.realtime import conform, json_object
from src.runtime.artifacts.spec import (
    ArtifactDamagedError,
    ArtifactProvisionError,
    ArtifactRequestError,
)
from src.services.harness_exec import HARNESS_EXEC_MAX_TIMEOUT
from src.services.sessions.background.guest import BackgroundLaunch

from .connection import Connection

logger = structlog.get_logger(__name__)

#: The only text a failed provisioning reports: guest output, paths and
#: environment stay out of the reply and the log.
_PROVISION_FAILED = "Runtime artifact provisioning failed"


def _text(value: object) -> str:
    """Return *value* when it is a string, otherwise an empty echo."""
    return value if isinstance(value, str) else ""


def _exec_timeout(request: protocol.HarnessExecWait) -> float:
    """Bound every command by the runner's maximum, also without a timeout."""
    timeout = request.get("timeout")
    if timeout is None:
        return HARNESS_EXEC_MAX_TIMEOUT
    return min(timeout, HARNESS_EXEC_MAX_TIMEOUT)


class _ReplyEnvelope(TypedDict):
    """Correlation fields every harness ``*_result`` event repeats."""

    workspace_id: str
    request_id: str


def _echo(data: object) -> _ReplyEnvelope:
    """Return the correlation fields of an off-contract request, as far as text."""
    raw = json_object(data) or {}
    return {
        "workspace_id": _text(raw.get("workspace_id", "")),
        "request_id": _text(raw.get("request_id", "")),
    }


@dataclass(frozen=True)
class _ProcessRequest:
    """A request about one background process and how to answer it."""

    workspace_id: uuid.UUID
    request_id: str
    process_id: str

    @classmethod
    def of(
        cls, data: protocol.ProcessRequest | protocol.ProcessStart
    ) -> _ProcessRequest:
        """Read the correlation fields; a malformed workspace ID raises."""
        return cls(
            uuid.UUID(data["workspace_id"]),
            data["request_id"],
            data.get("process_id", ""),
        )

    def envelope(self) -> _ReplyEnvelope:
        """Return the correlation fields of the reply."""
        return {"workspace_id": str(self.workspace_id), "request_id": self.request_id}


class HarnessHandlers(Connection):
    """Answer harness requests with correlated ``*_result`` events."""

    def _register_harness_handlers(self) -> None:
        """Register harness artifact, exec, process and cancel events."""
        self._on(
            protocol.WORKSPACE_ARTIFACT_ENSURE,
            self._on_artifact_ensure,
            self._refuse_artifact_ensure,
        )
        self._on(protocol.HARNESS_EXEC_WAIT, self._on_exec_wait, self._refuse_exec)
        self._on(
            protocol.HARNESS_PROCESS_START,
            self._on_process_start,
            self._refuse_process_start,
        )
        self._on(
            protocol.HARNESS_PROCESS_LIST,
            self._on_process_list,
            self._refuse_process_listing,
        )
        self._on(
            protocol.HARNESS_PROCESS_GET, self._on_process_get, self._refuse_process_get
        )
        self._on(
            protocol.HARNESS_PROCESS_STOP,
            self._on_process_stop,
            self._refuse_process_stop,
        )
        self._on(
            protocol.HARNESS_PROCESS_VERIFY,
            self._on_process_verify,
            self._refuse_process_verify,
        )
        self._on(protocol.HARNESS_CANCEL, self._on_cancel)

    # Answers to off-contract requests: the backend waits for each reply.

    async def _refuse_artifact_ensure(self, data: object, error: str) -> None:
        refused: protocol.ArtifactEnsureResult = {
            **_echo(data),
            "ok": False,
            "error": error,
        }
        await self._emit(protocol.WORKSPACE_ARTIFACT_ENSURE_RESULT, refused)

    async def _refuse_exec(self, data: object, error: str) -> None:
        await self._emit(
            protocol.HARNESS_EXEC_WAIT_RESULT, {**_echo(data), "error": error}
        )

    async def _refuse_process_start(self, data: object, error: str) -> None:
        process_id = _text((json_object(data) or {}).get("process_id", ""))
        refused: protocol.ProcessStartResult = {
            **_echo(data),
            "process_id": process_id,
            "error": error,
        }
        await self._emit(protocol.HARNESS_PROCESS_START_RESULT, refused)

    async def _refuse_process_listing(self, data: object, error: str) -> None:
        await self._emit(
            protocol.HARNESS_PROCESS_LIST_RESULT,
            {**_echo(data), "processes": [], "error": error},
        )

    async def _refuse_process_get(self, data: object, error: str) -> None:
        await self._emit(
            protocol.HARNESS_PROCESS_GET_RESULT, {**_echo(data), "error": error}
        )

    async def _refuse_process_stop(self, data: object, error: str) -> None:
        await self._emit(
            protocol.HARNESS_PROCESS_STOP_RESULT,
            {**_echo(data), "stopped": False, "error": error},
        )

    async def _refuse_process_verify(self, data: object, error: str) -> None:
        await self._emit(
            protocol.HARNESS_PROCESS_VERIFY_RESULT,
            {**_echo(data), "processes": [], "error": error},
        )

    async def _on_artifact_ensure(
        self, data: protocol.ArtifactEnsure
    ) -> protocol.ArtifactEnsureResult:
        """Ensure the one approved native artifact and emit its correlated reply."""
        result: dict[str, object] = {
            "workspace_id": data["workspace_id"],
            "request_id": data["request_id"],
            "ok": False,
        }
        try:
            ensured = await self._ensure_artifact_sanitized(data)
            result.update(ensured)
            result.update(ok=True)
        except (ArtifactRequestError, ValueError) as exc:
            result["error"] = str(exc)
        except ArtifactDamagedError as exc:
            # Its fixed text names no guest output; the code lets clients act.
            result.update(error=str(exc), code="runtime_damaged")
        except ArtifactProvisionError:
            result["error"] = _PROVISION_FAILED
            logger.warning(
                "runtime_artifact_ensure_failed",
                workspace_id=result["workspace_id"],
                request_id=result["request_id"],
                artifact_id=data["artifact_id"],
            )
        reply = conform(protocol.WORKSPACE_ARTIFACT_ENSURE_RESULT, result)
        await self._emit(protocol.WORKSPACE_ARTIFACT_ENSURE_RESULT, reply)
        return reply

    async def _ensure_artifact_sanitized(
        self, request: protocol.ArtifactEnsure
    ) -> dict[str, Any]:
        """Ensure the artifact; any failure but a validation error is opaque.

        Validation errors (``ValueError``) and a damaged runtime
        (``ArtifactDamagedError``) carry safe caller-facing text. Every other
        failure becomes an ``ArtifactProvisionError`` with a fixed message, so
        guest output never reaches the reply or the log.
        """
        try:
            return await self._ensure_artifact(request)
        except (ValueError, ArtifactDamagedError):
            raise
        except Exception as exc:
            raise ArtifactProvisionError(_PROVISION_FAILED) from exc

    async def _ensure_artifact(
        self, request: protocol.ArtifactEnsure
    ) -> dict[str, Any]:
        """Validate the request, then provision as a cancellable harness task."""
        workspace_id = uuid.UUID(request["workspace_id"])
        request_id = request["request_id"]
        if not request_id or len(request_id) > 128 or not request_id.strip():
            raise ValueError("request_id is required")
        task_key = f"harness:{request_id}"
        active = self._running_tasks.get(task_key)
        if active is not None and not active.done():
            raise ValueError("request_id is already active")
        artifact_id, version = request["artifact_id"], request["version"]
        current = asyncio.current_task()
        if current is None:
            raise RuntimeError("Runtime artifacts are ensured inside a task")
        self._running_tasks[task_key] = current
        try:
            ensured = await self._service.runtime_artifacts.ensure_runtime_artifact(
                workspace_id, artifact_id, version
            )
        finally:
            if self._running_tasks.get(task_key) is current:
                self._running_tasks.pop(task_key, None)
        return {
            **ensured,
            "workspace_id": str(workspace_id),
            "request_id": request_id,
        }

    async def _on_exec_wait(self, data: protocol.HarnessExecWait) -> None:
        workspace_id = uuid.UUID(data["workspace_id"])
        request_id = data["request_id"]
        logger.info(
            "harness_received",
            task="exec_wait",
            workspace_id=str(workspace_id),
            request_id=request_id,
        )
        task_key = f"harness:{request_id}"
        task = asyncio.create_task(self._exec_wait(workspace_id, request_id, data))
        self._running_tasks[task_key] = task
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _exec_wait(
        self, workspace_id: uuid.UUID, request_id: str, data: protocol.HarnessExecWait
    ) -> None:
        """Run one bounded harness command and send its output or error."""
        log = logger.bind(workspace_id=str(workspace_id), request_id=request_id)
        try:
            timeout = _exec_timeout(data)
            exit_code, stdout, stderr = await asyncio.wait_for(
                self._service.harness.exec_harness_command(
                    workspace_id,
                    data["command"],
                    workdir=data.get("workdir", "/workspace"),
                    env=data.get("env", {}),
                ),
                timeout,
            )
            await self._emit(
                protocol.HARNESS_EXEC_WAIT_RESULT,
                {
                    "workspace_id": str(workspace_id),
                    "request_id": request_id,
                    "exit_code": exit_code,
                    "stdout": stdout,
                    "stderr": stderr,
                },
            )
        except asyncio.TimeoutError:
            await self._emit(
                protocol.HARNESS_EXEC_WAIT_RESULT,
                {
                    "workspace_id": str(workspace_id),
                    "request_id": request_id,
                    "error": "Execution timed out",
                },
            )
            log.warning("harness_exec_timeout")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._emit(
                protocol.HARNESS_EXEC_WAIT_RESULT,
                {
                    "workspace_id": str(workspace_id),
                    "request_id": request_id,
                    "error": str(exc),
                },
            )
            log.exception("harness_exec_wait_failed")
        finally:
            self._running_tasks.pop(f"harness:{request_id}", None)

    async def _on_process_start(self, data: protocol.ProcessStart) -> None:
        request = _ProcessRequest.of(data)
        event = protocol.HARNESS_PROCESS_START_RESULT
        log = logger.bind(**request.envelope())
        log.info("harness_received", task="process_start")
        try:
            launch = BackgroundLaunch(
                process_id=request.process_id,
                command=data["command"],
                log_path=data["log_path"],
                exit_path=data["exit_path"],
                workdir=data.get("workdir", "/workspace"),
                env=data.get("env"),
                name=data.get("name", ""),
            )
            result = await self._service.background.start_background_process(
                request.workspace_id, launch
            )
            payload = {
                **request.envelope(),
                "process_id": result["process_id"],
                "pid": result["pid"],
                "log_path": result["log_path"],
                "exit_path": result["exit_path"],
                "status": "running",
            }
            if "run_count" in data:
                payload["run_count"] = data["run_count"]
            await self._emit(event, conform(event, payload))
        except Exception as exc:
            failed: protocol.ProcessStartResult = {
                **request.envelope(),
                "process_id": request.process_id,
                "error": str(exc),
            }
            await self._emit(event, failed)
            log.exception("harness_process_start_failed")

    async def _on_process_list(self, data: protocol.ProcessRequest) -> None:
        workspace_id = uuid.UUID(data["workspace_id"])
        request_id = data["request_id"]
        try:
            processes = await self._service.background.list_background_processes(
                workspace_id
            )
            listed = {
                "workspace_id": str(workspace_id),
                "request_id": request_id,
                "processes": processes,
            }
            await self._emit(
                protocol.HARNESS_PROCESS_LIST_RESULT,
                conform(protocol.HARNESS_PROCESS_LIST_RESULT, listed),
            )
        except Exception as exc:
            await self._emit(
                protocol.HARNESS_PROCESS_LIST_RESULT,
                {
                    "workspace_id": str(workspace_id),
                    "request_id": request_id,
                    "processes": [],
                    "error": str(exc),
                },
            )
            logger.exception("harness_process_list_failed")

    async def _on_process_get(self, data: protocol.ProcessRequest) -> None:
        request = _ProcessRequest.of(data)
        event = protocol.HARNESS_PROCESS_GET_RESULT
        try:
            process = await self._service.background.get_background_status(
                request.workspace_id, request.process_id
            )
            found = {**request.envelope(), "process": process}
            await self._emit(event, conform(event, found))
        except Exception as exc:
            failed: protocol.ProcessGetResult = {
                **request.envelope(),
                "process_id": request.process_id,
                "error": str(exc),
            }
            await self._emit(event, failed)
            logger.exception("harness_process_get_failed")

    async def _on_process_stop(self, data: protocol.ProcessRequest) -> None:
        request = _ProcessRequest.of(data)
        event = protocol.HARNESS_PROCESS_STOP_RESULT
        try:
            result = await self._service.background.stop_background_process(
                request.workspace_id, request.process_id
            )
            stopped = {**request.envelope(), **result}
            await self._emit(event, conform(event, stopped))
        except Exception as exc:
            failed: protocol.ProcessStopResult = {
                **request.envelope(),
                "process_id": request.process_id,
                "stopped": False,
                "error": str(exc),
            }
            await self._emit(event, failed)
            logger.exception("harness_process_stop_failed")

    async def _on_process_verify(self, data: protocol.ProcessVerify) -> None:
        request_id = data["request_id"]
        try:
            workspace_id = uuid.UUID(data["workspace_id"])
        except ValueError as exc:
            await self._emit(
                protocol.HARNESS_PROCESS_VERIFY_RESULT,
                {
                    "workspace_id": data["workspace_id"],
                    "request_id": request_id,
                    "processes": [],
                    "error": f"Invalid workspace_id: {exc}",
                },
            )
            logger.warning("harness_process_verify_invalid_workspace")
            return
        try:
            expected: list[object] = list(data["expected"])
            background = self._service.background
            processes = await background.verify_and_reattach_background_processes(
                workspace_id, expected
            )
            verified = {
                "workspace_id": str(workspace_id),
                "request_id": request_id,
                "processes": processes,
            }
            await self._emit(
                protocol.HARNESS_PROCESS_VERIFY_RESULT,
                conform(protocol.HARNESS_PROCESS_VERIFY_RESULT, verified),
            )
        except Exception as exc:
            await self._emit(
                protocol.HARNESS_PROCESS_VERIFY_RESULT,
                {
                    "workspace_id": str(workspace_id),
                    "request_id": request_id,
                    "processes": [],
                    "error": str(exc),
                },
            )
            logger.exception("harness_process_verify_failed")

    async def _on_cancel(self, data: protocol.HarnessCancel) -> None:
        request_id = data["request_id"]
        # Empty IDs must never touch task keys ("harness:"/"git:" would
        # collide across unrelated requests).
        if not request_id.strip():
            logger.warning("harness_cancel_missing_request_id")
            return
        self._uploads.cancel("harness-write", request_id, data.get("workspace_id"))
        task = self._running_tasks.pop(f"harness:{request_id}", None)
        if task is not None and not task.done():
            task.cancel()
            logger.info("harness_cancelled", request_id=request_id)
        git_task = self._running_tasks.pop(f"git:{request_id}", None)
        if git_task is not None and not git_task.done():
            git_task.cancel()
            logger.info("git_operation_cancelled", request_id=request_id)
