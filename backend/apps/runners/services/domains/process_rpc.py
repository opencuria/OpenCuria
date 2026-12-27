"""Correlated ``harness:process_*`` RPCs between the backend and runners."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping
from typing import TYPE_CHECKING, TypeVar

import structlog

from apps.runners.domain.json_guards import is_object
from apps.runners.services.infra.rpc_registry import PendingProcessRequest
from apps.runners.services.infra.runner_requests import (
    RunnerRequest,
    exchange,
    explain_interruption,
)
from common.exceptions import ConflictError
from common.generated import realtime_runner as runner_events
from common.generated.realtime_runner import JsonObject

if TYPE_CHECKING:
    from apps.runners.models.runners import Runner
    from apps.runners.services.infra.context import RunnerInfra

logger = structlog.get_logger(__name__)

#: The payload of one ``harness:process_*`` request.
ProcessPayload = TypeVar(
    "ProcessPayload",
    runner_events.ProcessStart,
    runner_events.ProcessRequest,
    runner_events.ProcessVerify,
)


def process_log_paths(
    process_id: uuid.UUID,
    run_count: int,
) -> tuple[str, str]:
    """Return the absolute (log_path, exit_path) for a process run.

    Every run gets ``<id>_r<run>.log`` so earlier logs are never
    overwritten or deleted.
    """
    base = f"/workspace/.opencuria/processes/{process_id}_r{run_count}"
    return (f"{base}.log", f"{base}.exit")


class ProcessRpc:
    """Emit process RPCs and resolve their results by request id.

    Runner ``harness:process_*`` handlers only emit ``*_result`` events (no
    Socket.IO ACK payload), so requests correlate via futures stored in
    ``rpc_registry.process_pending``.
    """

    #: Timeout of commands (start, stop) and of live reads (list, get, verify).
    RPC_TIMEOUT_SECONDS = 30
    LIVE_TIMEOUT_SECONDS = 10
    RESULT_EVENTS = frozenset(
        {
            runner_events.HARNESS_PROCESS_START_RESULT,
            runner_events.HARNESS_PROCESS_LIST_RESULT,
            runner_events.HARNESS_PROCESS_GET_RESULT,
            runner_events.HARNESS_PROCESS_STOP_RESULT,
            runner_events.HARNESS_PROCESS_VERIFY_RESULT,
        }
    )

    def __init__(self, infra: RunnerInfra) -> None:
        """Reach runners through *infra*."""
        self.ownership = infra.ownership
        self.rpc_registry = infra.rpc_registry
        self.runner_links = infra.runner_links
        self.runner_transport = infra.runner_transport

    def handle_reply(
        self,
        event: str,
        data: object,
        runner_id: str | None = None,
    ) -> bool:
        """Route a harness:process_*_result reply to its waiter (sync).

        Called from Socket.IO handlers via ``sync_to_async``. Validates
        that the workspace belongs to the sending runner, then resolves
        the correlated request future.
        """
        if event not in self.RESULT_EVENTS or not is_object(data):
            return False
        request_id = str(data.get("request_id", ""))
        if not request_id:
            logger.warning("%s rejected: missing request_id", event)
            return False
        if not self._matches_pending(event, request_id, data, runner_id):
            return False
        return self.rpc_registry.resolve_process_future(request_id, data)

    def _matches_pending(
        self,
        event: str,
        request_id: str,
        data: Mapping[str, object],
        runner_id: str | None,
    ) -> bool:
        """Tell whether a reply answers its live request from the owning runner."""
        workspace_id = str(data.get("workspace_id", ""))
        pending = self.rpc_registry.process_pending.get(request_id)
        if pending is None or pending.future.done():
            return False
        if (
            workspace_id != pending.workspace_id
            or event != pending.result_event
            or (runner_id is not None and runner_id != pending.runner_id)
        ):
            logger.warning("%s rejected: process request context mismatch", event)
            return False
        if not runner_id:
            return True
        try:
            workspace_uuid = uuid.UUID(workspace_id)
        except (ValueError, TypeError):
            logger.warning(
                "%s rejected: invalid workspace_id %s",
                event,
                workspace_id,
            )
            return False
        return self.ownership.validate_harness_workspace_runner(
            workspace_uuid, runner_id
        )

    async def call(
        self,
        *,
        request_id: str,
        event: runner_events.BackendToRunnerEvent[ProcessPayload],
        payload: ProcessPayload,
        runner: Runner,
        budget_seconds: float,
    ) -> JsonObject:
        """Emit a process RPC and wait up to *budget_seconds* for its result.

        The budget includes waiting for a runner that is away for a moment.
        """
        loop = asyncio.get_running_loop()
        future: asyncio.Future[JsonObject] = loop.create_future()
        self.rpc_registry.process_pending[request_id] = PendingProcessRequest(
            future=future,
            workspace_id=str(payload["workspace_id"]),
            result_event=f"{event}_result",
            runner_id=str(runner.id),
        )
        link = self.runner_links.link(runner)

        async def send() -> None:
            await self.runner_transport.emit_to_runner(link.runner, event, payload)

        try:
            async with asyncio.timeout(budget_seconds):
                result = await exchange(link, RunnerRequest(request_id, send, future))
            return explain_interruption(result, "error")
        except TimeoutError as exc:
            raise ConflictError(
                f"Runner did not respond to '{event}' within {budget_seconds:.0f}s"
            ) from exc
        finally:
            self.rpc_registry.process_pending.pop(request_id, None)
            if not future.done():
                future.cancel()
