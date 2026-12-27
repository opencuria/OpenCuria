"""Harness RPC: runtime artifacts, command execution, background processes."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable
from functools import partial
from typing import Any

import structlog

from src.generated import realtime_runner as protocol
from src.realtime import conform, json_object
from src.runtime.artifacts.spec import (
    ArtifactDamagedError,
    ArtifactProvisionError,
    ArtifactRequestError,
)
from src.services.harness_exec import (
    HARNESS_EXEC_MAX_TIMEOUT,
    CommandInterruptedError,
    CommandResult,
    HarnessCommand,
)
from src.services.request_store import CommandRecord
from src.services.sessions.background.guest import BackgroundLaunch

from .request_ledger import Reply
from .requests import (
    INTERRUPTED,
    AfterRestart,
    Envelope,
    Failure,
    Request,
    RequestHandlers,
    envelope_of,
    text_of,
)

logger = structlog.get_logger(__name__)

#: The only text a failed provisioning reports: guest output, paths and
#: environment stay out of the reply and the log.
_PROVISION_FAILED = "Runtime artifact provisioning failed"


def _exec_timeout(request: protocol.HarnessExecWait) -> float:
    """Bound every command by the runner's maximum, also without a timeout."""
    timeout = request.get("timeout")
    if timeout is None:
        return HARNESS_EXEC_MAX_TIMEOUT
    return min(timeout, HARNESS_EXEC_MAX_TIMEOUT)


def _process_id(data: object) -> str:
    """Return the process a raw request is about, as far as text."""
    return text_of((json_object(data) or {}).get("process_id"))


# Answers to requests that failed: the backend waits for each reply.


def _refuse_artifact(
    data: object, failure: Failure
) -> Reply[protocol.ArtifactEnsureResult]:
    return Reply(
        protocol.WORKSPACE_ARTIFACT_ENSURE_RESULT,
        {**envelope_of(data), "ok": False, "error": failure["error"]},
    )


def _refuse_exec(
    data: object, failure: Failure
) -> Reply[protocol.HarnessExecWaitResult]:
    return Reply(protocol.HARNESS_EXEC_WAIT_RESULT, {**envelope_of(data), **failure})


def _refuse_process_start(
    data: object, failure: Failure
) -> Reply[protocol.ProcessStartResult]:
    return Reply(
        protocol.HARNESS_PROCESS_START_RESULT,
        {**envelope_of(data), "process_id": _process_id(data), **failure},
    )


def _refuse_process_listing(
    data: object, failure: Failure
) -> Reply[protocol.ProcessListResult]:
    return Reply(
        protocol.HARNESS_PROCESS_LIST_RESULT,
        {**envelope_of(data), "processes": [], **failure},
    )


def _refuse_process_get(
    data: object, failure: Failure
) -> Reply[protocol.ProcessGetResult]:
    return Reply(
        protocol.HARNESS_PROCESS_GET_RESULT,
        {**envelope_of(data), "process_id": _process_id(data), **failure},
    )


def _refuse_process_stop(
    data: object, failure: Failure
) -> Reply[protocol.ProcessStopResult]:
    return Reply(
        protocol.HARNESS_PROCESS_STOP_RESULT,
        {
            **envelope_of(data),
            "process_id": _process_id(data),
            "stopped": False,
            **failure,
        },
    )


def _refuse_process_verify(
    data: object, failure: Failure
) -> Reply[protocol.ProcessListResult]:
    return Reply(
        protocol.HARNESS_PROCESS_VERIFY_RESULT,
        {**envelope_of(data), "processes": [], **failure},
    )


class HarnessHandlers(RequestHandlers):
    """Answer harness requests with correlated ``*_result`` events."""

    def _register_harness_handlers(self) -> None:
        """Register harness artifact, exec, process and cancel events."""
        self._on_request(
            protocol.WORKSPACE_ARTIFACT_ENSURE,
            self._on_artifact_ensure,
            _refuse_artifact,
        )
        self._on_request(
            protocol.HARNESS_EXEC_WAIT,
            self._on_exec_wait,
            _refuse_exec,
            lambda _: AfterRestart.GO_ON,
        )
        self._on_request(
            protocol.HARNESS_PROCESS_START,
            self._on_process_start,
            _refuse_process_start,
            lambda _: AfterRestart.REFUSE,
        )
        self._on_request(
            protocol.HARNESS_PROCESS_LIST,
            self._on_process_list,
            _refuse_process_listing,
        )
        self._on_request(
            protocol.HARNESS_PROCESS_GET, self._on_process_get, _refuse_process_get
        )
        self._on_request(
            protocol.HARNESS_PROCESS_STOP, self._on_process_stop, _refuse_process_stop
        )
        self._on_request(
            protocol.HARNESS_PROCESS_VERIFY,
            self._on_process_verify,
            _refuse_process_verify,
        )
        self._on(protocol.HARNESS_CANCEL, self._on_cancel)

    # --- Runtime artifacts --------------------------------------------------------

    async def _on_artifact_ensure(
        self, data: protocol.ArtifactEnsure
    ) -> Reply[protocol.ArtifactEnsureResult]:
        """Ensure the one approved native artifact."""
        result: dict[str, object] = {**envelope_of(data), "ok": False}
        try:
            ensured = await self._ensure_artifact_sanitized(data)
            result.update({**ensured, **envelope_of(data), "ok": True})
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
        event = protocol.WORKSPACE_ARTIFACT_ENSURE_RESULT
        return Reply(event, conform(event, result))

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
            return await self._service.runtime_artifacts.ensure_runtime_artifact(
                uuid.UUID(request["workspace_id"]),
                request["artifact_id"],
                request["version"],
            )
        except (ValueError, ArtifactDamagedError):
            raise
        except Exception as exc:
            raise ArtifactProvisionError(_PROVISION_FAILED) from exc

    # --- Commands -----------------------------------------------------------------

    async def _on_exec_wait(
        self, data: protocol.HarnessExecWait
    ) -> Reply[protocol.HarnessExecWaitResult] | None:
        """Run one bounded command and answer with its output or error."""
        envelope = envelope_of(data)
        logger.info("harness_received", task="exec_wait", **envelope)
        command = HarnessCommand(
            request_id=data["request_id"],
            command=data["command"],
            workdir=data.get("workdir", "/workspace"),
            env=data.get("env", {}),
            timeout=_exec_timeout(data),
        )
        return await self._command_reply(
            envelope,
            self._service.harness.exec_harness_command(
                uuid.UUID(data["workspace_id"]), command
            ),
        )

    async def _command_reply(
        self, envelope: Envelope, running: Awaitable[CommandResult | None]
    ) -> Reply[protocol.HarnessExecWaitResult] | None:
        """Return the reply to a command once it is over; None: it never started."""
        try:
            result = await running
        except asyncio.TimeoutError:
            logger.warning("harness_exec_timeout", **envelope)
            return _refuse_exec(envelope, {"error": "Execution timed out"})
        except CommandInterruptedError:
            logger.warning("harness_exec_interrupted", **envelope)
            return _refuse_exec(envelope, INTERRUPTED)
        if result is None:
            return None
        return Reply(
            protocol.HARNESS_EXEC_WAIT_RESULT,
            {
                **envelope,
                "exit_code": result.exit_code,
                "stdout": result.stdout,
                "stderr": result.stderr,
            },
            taken=partial(self._service.harness.settle_command, envelope["request_id"]),
        )

    async def _adopt_commands(self) -> None:
        """Answer the commands that the last process of the runner started."""
        for command in await self._service.harness.adopt_commands():
            self._start_request(self._adopted_command(command))

    def _adopted_command(self, command: CommandRecord) -> Request:
        envelope: Envelope = {
            "workspace_id": str(command.workspace_id),
            "request_id": command.request_id,
        }

        async def answer() -> Reply[protocol.HarnessExecWaitResult] | None:
            return await self._command_reply(
                envelope,
                self._service.harness.resume_command(command.workspace_id, command),
            )

        return Request(
            str(protocol.HARNESS_EXEC_WAIT),
            command.request_id,
            answer,
            partial(_refuse_exec, envelope),
            AfterRestart.GO_ON,
        )

    # --- Background processes -----------------------------------------------------

    async def _on_process_start(
        self, data: protocol.ProcessStart
    ) -> Reply[protocol.ProcessStartResult]:
        logger.info("harness_received", task="process_start", **envelope_of(data))
        launch = BackgroundLaunch(
            process_id=data.get("process_id", ""),
            command=data["command"],
            log_path=data["log_path"],
            exit_path=data["exit_path"],
            workdir=data.get("workdir", "/workspace"),
            env=data.get("env"),
            name=data.get("name", ""),
        )
        result = await self._service.background.start_background_process(
            uuid.UUID(data["workspace_id"]), launch
        )
        payload = {
            **envelope_of(data),
            "process_id": result["process_id"],
            "pid": result["pid"],
            "log_path": result["log_path"],
            "exit_path": result["exit_path"],
            "status": "running",
        }
        if "run_count" in data:
            payload["run_count"] = data["run_count"]
        event = protocol.HARNESS_PROCESS_START_RESULT
        return Reply(event, conform(event, payload))

    async def _on_process_list(
        self, data: protocol.ProcessRequest
    ) -> Reply[protocol.ProcessListResult]:
        processes = await self._service.background.list_background_processes(
            uuid.UUID(data["workspace_id"])
        )
        event = protocol.HARNESS_PROCESS_LIST_RESULT
        return Reply(
            event, conform(event, {**envelope_of(data), "processes": processes})
        )

    async def _on_process_get(
        self, data: protocol.ProcessRequest
    ) -> Reply[protocol.ProcessGetResult]:
        process = await self._service.background.get_background_status(
            uuid.UUID(data["workspace_id"]), data.get("process_id", "")
        )
        event = protocol.HARNESS_PROCESS_GET_RESULT
        return Reply(event, conform(event, {**envelope_of(data), "process": process}))

    async def _on_process_stop(
        self, data: protocol.ProcessRequest
    ) -> Reply[protocol.ProcessStopResult]:
        result = await self._service.background.stop_background_process(
            uuid.UUID(data["workspace_id"]), data.get("process_id", "")
        )
        event = protocol.HARNESS_PROCESS_STOP_RESULT
        return Reply(event, conform(event, {**envelope_of(data), **result}))

    async def _on_process_verify(
        self, data: protocol.ProcessVerify
    ) -> Reply[protocol.ProcessListResult]:
        expected: list[object] = list(data["expected"])
        background = self._service.background
        processes = await background.verify_and_reattach_background_processes(
            uuid.UUID(data["workspace_id"]), expected
        )
        event = protocol.HARNESS_PROCESS_VERIFY_RESULT
        return Reply(
            event, conform(event, {**envelope_of(data), "processes": processes})
        )

    # --- Cancel -------------------------------------------------------------------

    async def _on_cancel(self, data: protocol.HarnessCancel) -> None:
        """Stop whatever runs with this id; its reply is not wanted any more."""
        request_id = data["request_id"]
        if not request_id.strip():
            logger.warning("harness_cancel_missing_request_id")
            return
        workspace_id = data.get("workspace_id")
        if not self._uploads.cancel("harness-write", request_id, workspace_id):
            logger.warning("harness_cancel_of_foreign_upload", request_id=request_id)
            return
        self._requests.cancel(request_id)
        logger.info("request_cancelled", request_id=request_id)
        # A command goes on without the task that waits for it.
        await self._service.harness.cancel_command(request_id)
