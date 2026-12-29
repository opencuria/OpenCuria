"""Validate workspace byte streams and route their runner responses."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar

import structlog
from asgiref.sync import sync_to_async

from apps.runners.domain.json_guards import is_object
from common.generated import realtime_runner as runner_events
from common.runner_reply_relay import ReplyDelivery
from common.shared_reads import SharedReads

if TYPE_CHECKING:
    from apps.runners.models.runners import Runner
    from apps.runners.repositories.workspaces import WorkspaceRepository
    from apps.runners.services.infra.ownership import OwnershipService
    from apps.runners.services.ports import HarnessGateway, RunnerTransport

logger = structlog.get_logger(__name__)

P = TypeVar("P")


class _StreamReply(NamedTuple):
    """A well-formed stream reply and the ids it names."""

    payload: dict[str, object]
    workspace_id: str
    workspace_uuid: uuid.UUID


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
        # Streams of a workspace answer at the same time: equal ownership
        # checks share their reads.
        self._sender_accepted = SharedReads(self._read_sender_accepted)

    # ------------------------------------------------------------------
    # Generic byte streams (workspace:stream_* transport, no plugin/MCP
    # domain knowledge — generic bidirectional process/TCP streams only)
    # ------------------------------------------------------------------

    #: ACK timeout for stream control events (start/input/close).
    _STREAM_CALL_TIMEOUT_SECONDS = 15.0

    _STREAM_RESULT_EVENTS = frozenset(
        {
            runner_events.WORKSPACE_STREAM_OUTPUT,
            runner_events.WORKSPACE_STREAM_CLOSED,
        }
    )

    def _validate_stream_payload(self, event: str, data: object) -> _StreamReply | None:
        """Fail-closed validation for stream events (ids + ownership).

        Returns the payload with its workspace and connection ids when it is
        well-formed; otherwise logs and returns ``None``.  Never raises, never
        touches the frontend bus.
        """
        if not is_object(data):
            logger.warning(
                "stream_event_rejected", event_name=event, reason="malformed payload"
            )
            return None
        payload = data
        workspace_id = payload.get("workspace_id", "")
        connection_id = payload.get("connection_id", "")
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
            workspace_uuid = uuid.UUID(workspace_id)
        except ValueError:
            logger.warning(
                "stream_event_rejected",
                event_name=event,
                reason="invalid workspace_id",
                workspace_id=workspace_id,
            )
            return None
        return _StreamReply(payload, workspace_id, workspace_uuid)

    async def _read_sender_accepted(self, key: tuple[uuid.UUID, str | None]) -> bool:
        """Tell whether the sending runner owns the workspace (or it exists)."""
        workspace_id, runner_id = key
        if runner_id:
            return await sync_to_async(
                self.ownership.validate_harness_workspace_runner
            )(workspace_id, runner_id)
        owner = await sync_to_async(self.workspaces.get_runner_id)(workspace_id)
        return owner is not None

    async def handle_stream_reply(
        self,
        event: str,
        data: object,
        runner_id: str | None = None,
    ) -> ReplyDelivery:
        """Route a workspace:stream_* reply of this process to its byte stream.

        Validates workspace ownership like harness replies, then correlates by
        ``connection_id``.  Stream events never reach the frontend bus.

        Returns when the runner may send the next chunk. ``CLOSED`` (unknown
        events, malformed or foreign payloads, closed streams) makes the runner
        close its side.
        """
        if event not in self._STREAM_RESULT_EVENTS:
            return ReplyDelivery.CLOSED
        reply = self._validate_stream_payload(event, data)
        if reply is None:
            return ReplyDelivery.CLOSED
        if not await self._sender_accepted((reply.workspace_uuid, runner_id)):
            logger.warning(
                "stream_event_rejected",
                event_name=event,
                reason="workspace unknown or of another runner",
                workspace_id=reply.workspace_id,
                runner_id=runner_id,
            )
            return ReplyDelivery.CLOSED
        harness = self.harness()
        if event == runner_events.WORKSPACE_STREAM_OUTPUT:
            return await harness.route_stream_output(reply.payload)
        return await harness.route_stream_closed(reply.payload)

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
            ack_timeout=ack_timeout or self._STREAM_CALL_TIMEOUT_SECONDS,
        )
