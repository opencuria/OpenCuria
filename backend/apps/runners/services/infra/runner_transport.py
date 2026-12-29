"""Deliver runner commands and route validated harness responses."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, TypeAlias, TypeVar

import socketio
import structlog
from asgiref.sync import sync_to_async
from socketio.exceptions import TimeoutError as SocketIOTimeoutError

from apps.runners.domain.json_guards import is_mapping, is_object
from apps.runners.exceptions import RunnerCallTimeoutError, RunnerOfflineError
from apps.runners.repositories.lifecycle import (
    LIFECYCLE_TYPES,
    SECRET_PAYLOAD_KEYS,
    OperationRepository,
)
from common.generated import realtime_runner as protocol
from common.realtime_contract import parse_ack

if TYPE_CHECKING:
    from apps.runners.models.runners import Runner

if TYPE_CHECKING:
    from apps.runners.repositories.runners import RunnerRepository
    from apps.runners.services.infra.ownership import OwnershipService
    from apps.runners.services.ports import HarnessGateway, LifecycleEvent

logger = structlog.get_logger(__name__)

P = TypeVar("P")

#: The command-specific request of a lifecycle event (task_id, workspace_id,
#: ...); the transport journals it and sends its ``LifecycleCommand`` envelope.
LifecycleRequest: TypeAlias = Mapping[str, Any]

#: Replies the runner sends to a waiting harness accessor.
HARNESS_REPLY_EVENTS = (
    protocol.HARNESS_EXEC_WAIT_RESULT,
    protocol.HARNESS_READ_FILE_RESULT,
    protocol.HARNESS_READ_FILE_CHUNK,
    protocol.HARNESS_WRITE_FILE_RESULT,
    protocol.HARNESS_LIST_RESULT,
    protocol.HARNESS_DESKTOP_ACTION_RESULT,
    protocol.WORKSPACE_ARTIFACT_ENSURE_RESULT,
)


def _lifecycle_request(data: object) -> LifecycleRequest:
    """Return the request of a lifecycle command, which is always a mapping."""
    if not is_mapping(data):
        raise TypeError("A lifecycle command request must be a mapping")
    return data


def _acknowledgement(response: object) -> dict[str, Any]:
    """Normalize a runner's acknowledgement into a dict."""
    if response is None:
        return {}
    if not is_object(response):
        return {"result": response}
    return response


class RunnerTransportService:
    """Runner Socket.IO transport with explicitly supplied collaborators."""

    def __init__(
        self,
        *,
        runners: type[RunnerRepository],
        harness: Callable[[], HarnessGateway],
        ownership: OwnershipService,
        validate_file_chunk: Callable[[str, Mapping[str, object]], bool],
        sio_server: socketio.AsyncServer | None,
    ) -> None:
        """Compose this service without inheriting sibling behavior or state."""
        self.runners = runners
        self.harness = harness
        self.ownership = ownership
        self.validate_file_chunk = validate_file_chunk
        self.sio = sio_server

    async def disconnect(self, sid: str) -> None:
        """Close a runner session on whichever backend process holds it."""
        if sid:
            await self._server().disconnect(sid)

    async def emit_to_runner(
        self,
        runner: Runner,
        event: protocol.BackendToRunnerEvent[Any]
        | protocol.BackendToRunnerCall[Any, Any],
        data: object,
    ) -> None:
        """Send a catalogue event to a specific runner by its SID.

        Callers reach this through the ``RunnerTransport`` port, whose
        overloads pair every event with its payload type.
        """
        lifecycle_type = event.removeprefix("task:")
        if lifecycle_type == "delete_image_instance":
            lifecycle_type = "delete_image"
        if lifecycle_type in LIFECYCLE_TYPES:
            sid, envelope = await self._prepare_lifecycle_delivery(
                runner, event, _lifecycle_request(data)
            )
            if not sid:
                return
            # The journaled command keeps its lease; recovery redelivers it, so
            # a failed direct emit only defers delivery.
            try:
                await self._server().emit(event, envelope, to=sid)
            except Exception:
                logger.warning(
                    "lifecycle_delivery_deferred",
                    task_id=envelope["task_id"],
                    exc_info=True,
                    secret_safe=True,
                )
            return
        if self.sio is None:
            logger.error("runner_emit_without_server")
            raise RuntimeError("Socket.IO server is not configured")

        if not runner.sid:
            logger.error(
                "runner_emit_without_sid", runner_id=str(runner.id), event_name=event
            )
            raise RunnerOfflineError(str(runner.id))

        await self.sio.emit(event, data, to=runner.sid)
        logger.debug("runner_event_emitted", event_name=event, runner_id=str(runner.id))

    async def confirm_replies(self, runner: Runner, request_ids: list[str]) -> None:
        """Tell *runner* that the replies of these requests arrived."""
        await self.emit_to_runner(
            runner, protocol.REQUEST_ACK, {"request_ids": request_ids}
        )

    async def _prepare_lifecycle_delivery(
        self, runner: Runner, event: str, data: LifecycleRequest
    ) -> tuple[str | None, dict[str, Any]]:
        """Prepare and claim one durable attempt for either emit or ACK transport."""
        command = await sync_to_async(OperationRepository.prepare)(
            data["task_id"], event, dict(data)
        )
        durable = await sync_to_async(OperationRepository.delivery_payload)(command)
        durable.update({k: data[k] for k in SECRET_PAYLOAD_KEYS if k in data})
        envelope = await sync_to_async(OperationRepository.envelope)(command, durable)
        if not runner.sid or self.sio is None:
            return None, envelope
        sid = await sync_to_async(OperationRepository.claim_direct_delivery)(
            command.task_id
        )
        return sid, envelope

    def record_operation_heartbeat(
        self, runner_id: str, data: Mapping[str, object]
    ) -> None:
        """Record that the runner is executing the bound lifecycle attempt."""
        OperationRepository.record_heartbeat(runner_id, data)

    async def call_runner(
        self,
        runner: Runner,
        event: protocol.BackendToRunnerCall[P, Any],
        data: P,
        *,
        ack_timeout: float = 15,
    ) -> dict[str, Any]:
        """Call a runner handler and return its acknowledgement.

        An acknowledgement off the event's contract is logged and treated like
        a missing one (``{}``).
        """
        sid = self._require_sid(runner)
        response = await self._call(sid, event, data, ack_timeout)
        if response is None:
            return {}
        ack = parse_ack(event, response)
        return {} if ack is None else dict(ack)

    async def deliver(
        self,
        runner: Runner,
        event: protocol.BackendToRunnerEvent[P],
        data: P,
        *,
        ack_timeout: float,
    ) -> None:
        """Send an event and wait until the runner has handled it.

        Any Socket.IO client confirms an event that asks for it, whether or not
        its handler returns something.

        Raises:
            RunnerCallTimeoutError: Nobody knows whether it arrived.
        """
        await self._call(self._require_sid(runner), event, data, ack_timeout)

    async def call_lifecycle(
        self,
        runner: Runner,
        event: LifecycleEvent,
        request: LifecycleRequest,
        *,
        ack_timeout: float,
    ) -> dict[str, Any]:
        """Deliver a durable lifecycle command with a call; return its ack.

        A dict ack carries ``_operation_identity`` so callers can apply it as
        one more delivery of the exact journaled result.
        """
        self._require_sid(runner)
        sid, envelope = await self._prepare_lifecycle_delivery(runner, event, request)
        if not sid:
            return {}
        response = await self._call(sid, event, envelope, ack_timeout)
        if not isinstance(response, dict):
            return _acknowledgement(response)
        if not await sync_to_async(self.runners.has_session)(str(runner.id), sid):
            return {}
        identity = {
            key: envelope[key]
            for key in ("operation_id", "attempt", "target", "runner_id")
        }
        return {**response, "_operation_identity": identity}

    def _server(self) -> socketio.AsyncServer:
        """Return the configured Socket.IO server, or raise."""
        if self.sio is None:
            raise RuntimeError("No Socket.IO server configured")
        return self.sio

    def _require_sid(self, runner: Runner) -> str:
        """Return the session of a connected runner, or raise."""
        if self.sio is None:
            raise RuntimeError("No Socket.IO server configured")
        if not runner.sid:
            raise RunnerOfflineError(str(runner.id))
        return runner.sid

    async def _call(
        self, sid: str, event: str, data: object, ack_timeout: float
    ) -> object:
        """Send one Socket.IO call and return the runner's raw acknowledgement."""
        try:
            return await self._server().call(event, data, to=sid, timeout=ack_timeout)
        except SocketIOTimeoutError as exc:
            raise RunnerCallTimeoutError(event) from exc

    def route_harness_reply(
        self,
        event: str,
        data: object,
        runner_id: str | None = None,
    ) -> bool | None:
        """Route harness reply events to the owning accessor.

        Return None for unrelated events and a boolean acceptance result for
        harness replies. A False reply is consumed but rejected; callers must
        not forward harness replies to the frontend.
        """
        if event not in HARNESS_REPLY_EVENTS:
            return None
        if not is_object(data):
            logger.warning(
                "runner_chunk_rejected", event_name=event, reason="malformed payload"
            )
            return False
        payload = data
        workspace_id = str(payload.get("workspace_id", ""))
        if runner_id and not self._reply_owned(event, workspace_id, runner_id):
            return False
        if event == protocol.HARNESS_READ_FILE_CHUNK and not self.validate_file_chunk(
            event, payload
        ):
            logger.warning(
                "runner_chunk_rejected",
                event_name=event,
                reason="invalid chunk payload",
                workspace_id=workspace_id,
            )
            return False
        harness = self.harness()
        if event == protocol.HARNESS_READ_FILE_CHUNK:
            return bool(harness.route_harness_file_chunk(payload))
        return bool(harness.route_harness_result(payload))

    def _reply_owned(self, event: str, workspace_id: str, runner_id: str) -> bool:
        """Tell whether the sending runner owns the reply's workspace.

        Ownership stays fail-closed for harness chunk replies as well: a
        runner claim requires a valid, owned workspace_id; missing or
        malformed ids drop instead of reaching the accessor.
        """
        try:
            workspace_uuid = uuid.UUID(workspace_id)
        except ValueError:
            logger.warning(
                "runner_chunk_rejected",
                event_name=event,
                reason="invalid workspace_id",
                workspace_id=workspace_id,
            )
            return False
        return self.ownership.validate_harness_workspace_runner(
            workspace_uuid, runner_id
        )

    async def emit_harness_event(
        self,
        runner: Runner,
        event: protocol.BackendToRunnerEvent[P] | protocol.BackendToRunnerCall[P, Any],
        payload: P,
    ) -> None:
        """Emit a harness RPC event to the runner owning a workspace."""
        await self.emit_to_runner(runner, event, payload)

    def handle_harness_reply(
        self,
        event: str,
        data: object,
        runner_id: str | None = None,
    ) -> bool:
        """Route a harness reply from a runner to its accessor (sync).

        Called from Socket.IO handlers via ``sync_to_async``. Harness
        operations never touch the frontend event bus.
        """
        return bool(self.route_harness_reply(event, data, runner_id=runner_id))
