"""Validate workspace byte streams and route their runner responses."""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar

import structlog
from asgiref.sync import sync_to_async

from apps.runners.domain.json_guards import is_object
from common.generated import realtime_runner as runner_events
from common.shared_reads import SharedReads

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


class _StreamReply(NamedTuple):
    """A well-formed stream reply and the ids it names."""

    payload: dict[str, object]
    workspace_id: str
    workspace_uuid: uuid.UUID
    connection_id: str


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

    #: Max raw bytes per stream chunk in either direction (mirrors
    #: ``WorkspaceByteStream.MAX_CHUNK_SIZE`` and the runner's limit).
    _STREAM_CHUNK_SIZE = 1024 * 1024

    #: Encoded bytes from which a chunk is decoded off the event loop.
    _LARGE_CHUNK = 64 * 1024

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
        return _StreamReply(payload, workspace_id, workspace_uuid, connection_id)

    def _validate_stream_chunk_payload(self, data: Mapping[str, object]) -> bool:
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
    ) -> bool:
        """Route a workspace:stream_* reply to its byte stream.

        Validates workspace ownership like harness replies, then correlates by
        ``connection_id``.  Stream events never reach the frontend bus.

        Returns ``True`` (accepted) when the payload reached a live byte
        stream; ``False`` for unknown events, malformed/foreign payloads,
        or unknown/mismatched/invalid/closed streams.  The runner treats
        a negative result as a signal to close its side.
        """
        if event not in self._STREAM_RESULT_EVENTS:
            return False
        reply = self._validate_stream_payload(event, data)
        if reply is None:
            return False
        if not await self._sender_accepted((reply.workspace_uuid, runner_id)):
            logger.warning(
                "stream_event_rejected",
                event_name=event,
                reason="workspace unknown or of another runner",
                workspace_id=reply.workspace_id,
                runner_id=runner_id,
            )
            return False
        content = reply.payload.get("data")
        if isinstance(content, str) and len(content) > self._LARGE_CHUNK:
            return await sync_to_async(self._deliver)(event, reply)
        return self._deliver(event, reply)

    def _deliver(self, event: str, reply: _StreamReply) -> bool:
        """Hand an accepted runner's reply to the stream it names."""
        output = event == runner_events.WORKSPACE_STREAM_OUTPUT
        if output and not self._validate_stream_chunk_payload(reply.payload):
            logger.warning(
                "stream_event_rejected",
                event_name=event,
                reason="invalid chunk payload",
                connection_id=reply.connection_id,
            )
            return False
        harness = self.harness()
        if output:
            return harness.route_stream_output(reply.payload)
        return harness.route_stream_closed(reply.payload)

    async def pace_stream_reply(self, event: str, data: dict[str, object]) -> None:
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
