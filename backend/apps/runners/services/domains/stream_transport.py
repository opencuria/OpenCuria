"""Validate workspace byte streams and route their runner responses."""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypeVar

import structlog

from common.generated import realtime_runner as runner_events

if TYPE_CHECKING:
    from apps.runners.models.runners import Runner
    from apps.runners.repositories.workspaces import WorkspaceRepository
    from apps.runners.services.infra.ownership import OwnershipService
    from apps.runners.services.ports import HarnessGateway, RunnerTransport

logger = structlog.get_logger(__name__)

P = TypeVar("P")

#: Base64 alphabet (whitespace tolerated); strict decoding happens once, in
#: the consuming byte stream.
_BASE64 = re.compile(r"[A-Za-z0-9+/\s]+={0,2}\s*")


class StreamTransportService:
    """Generic workspace:stream_* byte-stream transport for RunnerService."""

    def __init__(
        self,
        *,
        workspaces: type[WorkspaceRepository],
        harness: Callable[[], HarnessGateway],
        ownership: OwnershipService,
        runner_transport: RunnerTransport,
    ) -> None:
        """Compose this service without inheriting sibling behavior or state."""
        self.workspaces = workspaces
        self.harness = harness
        self.ownership = ownership
        self.runner_transport = runner_transport

    # ------------------------------------------------------------------
    # Generic byte streams (workspace:stream_* transport, no plugin/MCP
    # domain knowledge — generic bidirectional process/TCP streams only)
    # ------------------------------------------------------------------

    #: ACK timeout for stream control events (start/input/close).
    _STREAM_CALL_TIMEOUT_SECONDS = 15.0

    #: Max raw bytes per stream chunk in either direction (mirrors
    #: ``WorkspaceByteStream.MAX_CHUNK_SIZE`` and the runner's limit).
    _STREAM_CHUNK_SIZE = 1024 * 1024

    _STREAM_RESULT_EVENTS = frozenset(
        {
            runner_events.WORKSPACE_STREAM_OUTPUT,
            runner_events.WORKSPACE_STREAM_CLOSED,
        }
    )

    def _validate_stream_payload(
        self, event: str, data: dict
    ) -> tuple[str, str] | None:
        """Fail-closed validation for stream events (ids + ownership).

        Returns ``(workspace_id, connection_id)`` when the payload is
        well-formed and owned by the sending runner; otherwise logs and
        returns ``None``.  Never raises, never touches the frontend bus.
        """
        if not isinstance(data, dict):
            logger.warning(
                "stream_event_rejected", event_name=event, reason="malformed payload"
            )
            return None
        workspace_id = data.get("workspace_id", "")
        connection_id = data.get("connection_id", "")
        if not isinstance(workspace_id, str) or not workspace_id.strip():
            logger.warning(
                "stream_event_rejected", event_name=event, reason="missing workspace_id"
            )
            return None
        if not isinstance(connection_id, str) or not connection_id.strip():
            logger.warning(
                "stream_event_rejected",
                event_name=event,
                reason="missing connection_id",
            )
            return None
        try:
            uuid.UUID(workspace_id)
        except (ValueError, TypeError, AttributeError):
            logger.warning(
                "stream_event_rejected",
                event_name=event,
                reason="invalid workspace_id",
                workspace_id=workspace_id,
            )
            return None
        return workspace_id, connection_id

    def _validate_stream_chunk_payload(self, data: dict) -> bool:
        """Bound one ``workspace:stream_output`` chunk before routing it.

        Only the size is checked here; the consuming byte stream decodes the
        base64 strictly once (decoding every MiB twice halves throughput).
        """
        stream = data.get("stream", "")
        if stream not in ("stdout", "stderr"):
            return False
        content = data.get("data", "")
        if not isinstance(content, str) or not content:
            return False
        if _BASE64.fullmatch(content) is None:
            return False
        encoded_limit = (self._STREAM_CHUNK_SIZE + 2) // 3 * 4
        if len(content) <= encoded_limit:
            return True
        return 0 < len("".join(content.split())) <= encoded_limit

    def handle_stream_reply(
        self,
        event: str,
        data: dict,
        runner_id: str | None = None,
    ) -> bool:
        """Route a workspace:stream_* reply to its byte stream (sync).

        Called from Socket.IO handlers via ``sync_to_async``.  Validates
        workspace ownership like harness replies, then correlates by
        ``connection_id``.  Stream events never reach the frontend bus.

        Returns ``True`` (accepted) when the payload reached a live byte
        stream; ``False`` for unknown events, malformed/foreign payloads,
        or unknown/mismatched/invalid/closed streams.  The runner treats
        a negative result as a signal to close its side.
        """
        if event not in self._STREAM_RESULT_EVENTS:
            return False
        validated = self._validate_stream_payload(event, data)
        if validated is None:
            return False
        workspace_id, connection_id = validated
        if runner_id:
            try:
                workspace_uuid = uuid.UUID(workspace_id)
            except (ValueError, TypeError):
                return False
            if not self.ownership.validate_harness_workspace_runner(
                workspace_uuid, runner_id
            ):
                logger.warning(
                    "stream_event_rejected",
                    event_name=event,
                    reason="workspace of another runner",
                    workspace_id=workspace_id,
                    runner_id=runner_id,
                )
                return False
        else:
            try:
                workspace_uuid = uuid.UUID(workspace_id)
            except (ValueError, TypeError):
                return False
            if self.workspaces.get_runner_id(workspace_uuid) is None:
                logger.warning(
                    "stream_event_rejected",
                    event_name=event,
                    reason="workspace not found",
                    workspace_id=workspace_id,
                )
                return False
        if (
            event == runner_events.WORKSPACE_STREAM_OUTPUT
            and not self._validate_stream_chunk_payload(data)
        ):
            logger.warning(
                "stream_event_rejected",
                event_name=event,
                reason="invalid chunk payload",
                connection_id=connection_id,
            )
            return False
        harness = self.harness()
        if event == runner_events.WORKSPACE_STREAM_OUTPUT:
            return harness.route_stream_output(data)
        return harness.route_stream_closed(data)

    async def pace_stream_reply(self, event: str, data: dict) -> None:
        """Delay the ACK of accepted output until its consumer catches up.

        The runner sends one chunk per ACK, so holding the ACK applies
        backpressure up to the workspace process instead of overflowing
        the byte stream's bounded queue.
        """
        if event == runner_events.WORKSPACE_STREAM_OUTPUT:
            await self.harness().wait_stream_capacity(data)

    async def call_stream_event(
        self,
        runner: Runner,
        event: runner_events.BackendToRunnerCall[P, Any],
        payload: P,
        ack_timeout: float | None = None,
    ) -> dict[str, Any]:
        """ACKed call for stream control events (start/input/close)."""
        return await self.runner_transport.call_runner(
            runner,
            event,
            payload,
            ack_timeout=int(ack_timeout or self._STREAM_CALL_TIMEOUT_SECONDS),
        )

    def fail_streams_for_runner(self, runner_id: str) -> None:
        """Fail all byte streams owned by a disconnecting runner (sync)."""
        try:
            claimed = uuid.UUID(str(runner_id))
        except (ValueError, TypeError, AttributeError):
            logger.warning(
                "stream_fail_rejected", reason="invalid runner_id", runner_id=runner_id
            )
            return

        def owned_by_runner(workspace_id: str) -> bool:
            try:
                owner_id = self.workspaces.get_runner_id(uuid.UUID(workspace_id))
            except (ValueError, TypeError, AttributeError):
                return False
            return owner_id == claimed

        self.harness().fail_streams(owned_by_runner, f"runner {runner_id} disconnected")
