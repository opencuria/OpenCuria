"""Harness RPC: runtime artifacts, command execution, background processes."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from typing import Any

import structlog

from src.generated import realtime_runner as protocol
from src.realtime import conform, json_object
from src.runtime.artifacts.spec import ArtifactRequestError
from src.services.harness_exec import HARNESS_EXEC_MAX_TIMEOUT

from .connection import Connection

logger = structlog.get_logger(__name__)


class HarnessHandlers(Connection):
    """Answer harness requests with correlated ``*_result`` events."""

    def _register_harness_handlers(self) -> None:
        """Register harness artifact, exec, process and cancel events."""

        @self._on(protocol.WORKSPACE_ARTIFACT_ENSURE)
        async def on_workspace_artifact_ensure(
            data: object,
        ) -> protocol.ArtifactEnsureResult:
            """Ensure the one approved native artifact and emit its correlated reply."""
            raw = json_object(data) or {}
            workspace_echo = raw.get("workspace_id", "")
            request_id = raw.get("request_id", "")
            result: dict = {
                "workspace_id": (
                    workspace_echo if isinstance(workspace_echo, str) else ""
                ),
                "request_id": request_id if isinstance(request_id, str) else "",
                "ok": False,
            }
            try:
                workspace_id = uuid.UUID(result["workspace_id"])
                if (
                    not result["request_id"]
                    or len(result["request_id"]) > 128
                    or not result["request_id"].strip()
                ):
                    raise ValueError("request_id is required")
                task_key = f"harness:{result['request_id']}"
                active = self._running_tasks.get(task_key)
                if active is not None and not active.done():
                    raise ValueError("request_id is already active")
                artifact_id = raw.get("artifact_id")
                version = raw.get("version")
                if not isinstance(artifact_id, str) or not isinstance(version, str):
                    raise TypeError("Invalid artifact identity")
                current = asyncio.current_task()
                assert current is not None
                self._running_tasks[task_key] = current
                try:
                    ensured = (
                        await self._service.runtime_artifacts.ensure_runtime_artifact(
                            workspace_id, artifact_id, version
                        )
                    )
                finally:
                    if self._running_tasks.get(task_key) is current:
                        self._running_tasks.pop(task_key, None)
                result.update(ensured)
                result.update(
                    workspace_id=str(workspace_id),
                    request_id=raw["request_id"],
                    ok=True,
                )
            except asyncio.CancelledError:
                raise
            except (ArtifactRequestError, ValueError) as exc:
                result["error"] = str(exc)
            except Exception:
                result["error"] = "Runtime artifact provisioning failed"
                logger.warning(
                    "runtime_artifact_ensure_failed",
                    workspace_id=result["workspace_id"],
                    request_id=result["request_id"],
                    artifact_id=raw.get("artifact_id")
                    if isinstance(raw.get("artifact_id"), str)
                    else "",
                )
            reply = conform(protocol.WORKSPACE_ARTIFACT_ENSURE_RESULT, result)
            await self._emit(protocol.WORKSPACE_ARTIFACT_ENSURE_RESULT, reply)
            return reply

        @self._on(protocol.HARNESS_EXEC_WAIT)
        async def on_harness_exec_wait(data: dict[str, Any]) -> None:
            workspace_id = uuid.UUID(data["workspace_id"])
            request_id = data.get("request_id", "")
            timeout = data.get("timeout")
            log = logger.bind(workspace_id=str(workspace_id), request_id=request_id)
            log.info("harness_received", task="exec_wait")
            task_key = f"harness:{request_id}"

            async def _run() -> None:
                try:
                    # The runner bounds every command, also without a timeout.
                    timeout_s = HARNESS_EXEC_MAX_TIMEOUT
                    if timeout is not None:
                        timeout_s = min(float(timeout), HARNESS_EXEC_MAX_TIMEOUT)
                    exit_code, stdout, stderr = await asyncio.wait_for(
                        self._service.harness.exec_harness_command(
                            workspace_id,
                            data.get("command", []),
                            workdir=data.get("workdir", "/workspace"),
                            env=data.get("env", {}),
                        ),
                        timeout_s,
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
                    self._running_tasks.pop(task_key, None)

            task = asyncio.create_task(_run())
            self._running_tasks[task_key] = task
            with contextlib.suppress(asyncio.CancelledError):
                await task

        @self._on(protocol.HARNESS_PROCESS_START)
        async def on_harness_process_start(data: dict[str, Any]) -> None:
            workspace_id = uuid.UUID(data["workspace_id"])
            request_id = data.get("request_id", "")
            process_id = str(data.get("process_id", ""))
            log = logger.bind(workspace_id=str(workspace_id), request_id=request_id)
            log.info("harness_received", task="process_start")
            try:
                result = await self._service.background.start_background_process(
                    workspace_id,
                    process_id,
                    str(data.get("command", "")),
                    workdir=data.get("workdir", "/workspace"),
                    env=data.get("env"),
                    name=str(data.get("name", "") or ""),
                    log_path=data["log_path"],
                    exit_path=data["exit_path"],
                )
                payload = {
                    "workspace_id": str(workspace_id),
                    "request_id": request_id,
                    "process_id": result["process_id"],
                    "pid": result["pid"],
                    "log_path": result["log_path"],
                    "exit_path": result["exit_path"],
                    "status": "running",
                }
                if data.get("run_count") is not None:
                    payload["run_count"] = data.get("run_count")
                await self._emit(
                    protocol.HARNESS_PROCESS_START_RESULT,
                    conform(protocol.HARNESS_PROCESS_START_RESULT, payload),
                )
            except Exception as exc:
                await self._emit(
                    protocol.HARNESS_PROCESS_START_RESULT,
                    {
                        "workspace_id": str(workspace_id),
                        "request_id": request_id,
                        "process_id": process_id,
                        "error": str(exc),
                    },
                )
                log.exception("harness_process_start_failed")

        @self._on(protocol.HARNESS_PROCESS_LIST)
        async def on_harness_process_list(data: dict[str, Any]) -> None:
            workspace_id = uuid.UUID(data["workspace_id"])
            request_id = data.get("request_id", "")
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

        @self._on(protocol.HARNESS_PROCESS_GET)
        async def on_harness_process_get(data: dict[str, Any]) -> None:
            workspace_id = uuid.UUID(data["workspace_id"])
            request_id = data.get("request_id", "")
            process_id = str(data.get("process_id", ""))
            try:
                process = await self._service.background.get_background_status(
                    workspace_id, process_id
                )
                found = {
                    "workspace_id": str(workspace_id),
                    "request_id": request_id,
                    "process": process,
                }
                await self._emit(
                    protocol.HARNESS_PROCESS_GET_RESULT,
                    conform(protocol.HARNESS_PROCESS_GET_RESULT, found),
                )
            except Exception as exc:
                await self._emit(
                    protocol.HARNESS_PROCESS_GET_RESULT,
                    {
                        "workspace_id": str(workspace_id),
                        "request_id": request_id,
                        "process_id": process_id,
                        "error": str(exc),
                    },
                )
                logger.exception("harness_process_get_failed")

        @self._on(protocol.HARNESS_PROCESS_STOP)
        async def on_harness_process_stop(data: dict[str, Any]) -> None:
            workspace_id = uuid.UUID(data["workspace_id"])
            request_id = data.get("request_id", "")
            process_id = str(data.get("process_id", ""))
            try:
                result = await self._service.background.stop_background_process(
                    workspace_id, process_id
                )
                stopped = {
                    "workspace_id": str(workspace_id),
                    "request_id": request_id,
                    **result,
                }
                await self._emit(
                    protocol.HARNESS_PROCESS_STOP_RESULT,
                    conform(protocol.HARNESS_PROCESS_STOP_RESULT, stopped),
                )
            except Exception as exc:
                await self._emit(
                    protocol.HARNESS_PROCESS_STOP_RESULT,
                    {
                        "workspace_id": str(workspace_id),
                        "request_id": request_id,
                        "process_id": process_id,
                        "stopped": False,
                        "error": str(exc),
                    },
                )
                logger.exception("harness_process_stop_failed")

        @self._on(protocol.HARNESS_PROCESS_VERIFY)
        async def on_harness_process_verify(data: object) -> None:
            raw = json_object(data) or {}
            request_id = raw.get("request_id", "")
            try:
                workspace_id = uuid.UUID(raw["workspace_id"])
            except (KeyError, ValueError, TypeError, AttributeError) as exc:
                await self._emit(
                    protocol.HARNESS_PROCESS_VERIFY_RESULT,
                    {
                        "workspace_id": str(raw.get("workspace_id", "")),
                        "request_id": request_id if isinstance(request_id, str) else "",
                        "processes": [],
                        "error": f"Invalid workspace_id: {exc}",
                    },
                )
                logger.warning("harness_process_verify_invalid_workspace")
                return
            try:
                raw_expected = raw.get("expected", [])
                if not isinstance(raw_expected, list):
                    raise ValueError("expected must be a list")
                background = self._service.background
                processes = await background.verify_and_reattach_background_processes(
                    workspace_id, raw_expected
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

        @self._on(protocol.HARNESS_CANCEL)
        async def on_harness_cancel(payload: object) -> None:
            data = json_object(payload)
            if data is None:
                logger.warning("harness_cancel_invalid_payload")
                return
            request_id = data.get("request_id", "")
            # Empty/missing IDs must never touch task keys ("harness:"/"git:"
            # would collide across unrelated requests).
            if not isinstance(request_id, str) or not request_id.strip():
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
