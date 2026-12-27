"""Socket.IO app and the runner namespace handlers.

Registers the runner (``/``) and frontend (``/frontend``, see
``frontend_socket``) handlers on the shared AsyncServer owned by
``common.realtime``. A thin adapter between the Socket.IO protocol and the
runner services; only the ASGI router (config/routing.py) imports it.

Every runner event comes from the catalogue in ``contracts/realtime``: a
handler runs only for an authenticated, current runner session and only with
a payload that conforms to the event's contract (``parse_payload``).
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any, TypeVar

import socketio
import structlog
from asgiref.sync import sync_to_async
from django.db import InterfaceError, OperationalError
from socketio.exceptions import ConnectionRefusedError as ConnectionRefused

from apps.runners.domain.runner_presence import RunnerRegistration
from apps.runners.domain.runner_update import NO_UPDATE, ReportedUpdate
from apps.runners.services.composition import get_runner_service
from apps.runners.services.disposition import DispositionService
from apps.runners.services.infra.desktop_tunnels import (
    close_runner_ws_tunnels,
    push_runner_ws_closed,
    push_runner_ws_frame,
)
from apps.runners.services.reply_routing import (
    RPC_REPLY_EVENTS,
    STREAM_REPLY_EVENTS,
    announce_runner,
    route_runner_reply,
)
from apps.runners.services.storage import StorageService
from common.database_outages import outlast_outage
from common.exceptions import AuthenticationError
from common.generated import realtime_runner as protocol
from common.realtime import get_sio_server
from common.realtime_contract import parse_payload
from common.runner_reply_relay import ReplyDelivery
from common.shared_reads import SharedReads

P = TypeVar("P")

#: Bounds of what a runner says about itself.
_NAME_LENGTH = 64
_MAX_CAPABILITIES = 64

logger = structlog.get_logger(__name__)

#: Replies that are followed by the request's result.
_PARTIAL_REPLIES = frozenset({protocol.HARNESS_READ_FILE_CHUNK})

#: What a query raises while the database restarts or cannot be reached.
_DATABASE_AWAY = (OperationalError, InterfaceError)

#: How long the events of a session wait for its check. The runner sends terminal
#: output and desktop frames once, and in order: all of them wait together.
_SESSION_CHECK_SECONDS = 5.0

#: A runner event handler: socket id, authenticated runner id, parsed payload.
Handler = Callable[[str, str, P], Awaitable[None]]


def create_sio_app(
    *namespaces: Callable[[socketio.AsyncServer], None],
) -> socketio.ASGIApp:
    """Create the Socket.IO ASGI application on the shared server.

    Attaches the runner handlers plus the given namespace registrars (the
    ASGI entry point passes the frontend namespace).
    """
    sio = get_sio_server()
    _register_event_handlers(sio)
    for register in namespaces:
        register(sio)
    return socketio.ASGIApp(
        sio,
        socketio_path="/ws/runner",
    )


async def _read_current(key: tuple[str, str, bool]) -> bool:
    runner_id, sid, require_online = key
    check = sync_to_async(
        get_runner_service().runner_lifecycle.is_current_runner_session
    )
    return await outlast_outage(
        partial(check, runner_id, sid, require_online=require_online),
        seconds=_SESSION_CHECK_SECONDS,
    )


#: Whether a session is its runner's current one. Streams and terminals send
#: many events at once; equal checks share their reads.
_CURRENT_SESSIONS = SharedReads(_read_current)


async def _require_runner_id(
    sio: socketio.AsyncServer, sid: str, event: str
) -> str | None:
    """Return the runner_id of *sid*'s current session, or None.

    All runner→backend event handlers call this so that events from
    sessions that were never properly authenticated, or were replaced by a
    newer connection, are dropped.
    """
    session = await sio.get_session(sid)
    runner_id = session.get("runner_id") if session else None
    if not runner_id:
        logger.warning("runner_event_unauthenticated", event_name=event, sid=sid)
        return None
    heartbeat = event == protocol.RUNNER_HEARTBEAT
    if await _CURRENT_SESSIONS((str(runner_id), sid, not heartbeat)):
        return str(runner_id)
    if heartbeat:
        # Nothing this session sends counts any more. Closing it lets a runner
        # that knows no newer one (two connects overtook each other) start over.
        logger.warning("runner_session_superseded", runner_id=runner_id, sid=sid)
        await sio.disconnect(sid)
    return None


def _log_unchecked(event: str, exc: Exception) -> None:
    """Log a reply whose sender could not be looked up; the runner keeps it."""
    logger.warning("runner_reply_unchecked", event_name=event, error=type(exc).__name__)


def _on(
    sio: socketio.AsyncServer,
    event: protocol.RunnerToBackendEvent[P],
    handle: Handler[P],
) -> None:
    """Register *handle* for an authenticated runner event with a valid payload."""

    async def receive(sid: str, data: object) -> None:
        try:
            runner_id = await _require_runner_id(sio, sid, event)
            payload = parse_payload(event, data) if runner_id else None
            if runner_id and payload is not None:
                await handle(sid, runner_id, payload)
        except Exception:
            # For example while the database is away.
            logger.exception(
                "runner_event_failed", event_name=event, sid=sid, secret_safe=True
            )
            if event == protocol.RUNNER_REGISTER:
                # Sent once per connection, and nothing goes on without it: the
                # runner connects again.
                await sio.disconnect(sid)

    sio.on(event, receive)


def _on_reply(
    sio: socketio.AsyncServer,
    event: protocol.RunnerToBackendEvent[Any],
) -> None:
    """Route an RPC reply to its owning domain service (local or relayed).

    The waiter acknowledges the result it takes. A result nobody waits for any
    more is acknowledged here, so the runner need not keep it.
    """

    async def receive(sid: str, data: object) -> None:
        try:
            runner_id = await _require_runner_id(sio, sid, event)
        except _DATABASE_AWAY as exc:
            # The request is repeated, and the runner answers it once more.
            _log_unchecked(event, exc)
            return
        payload = parse_payload(event, data) if runner_id else None
        if not runner_id or payload is None:
            return
        delivery = await route_runner_reply(
            event, dict(payload), runner_id, service=get_runner_service()
        )
        if delivery is not ReplyDelivery.CLOSED or event in _PARTIAL_REPLIES:
            return
        session = await sio.get_session(sid)
        if session.get("resumes"):
            ack: protocol.RequestAck = {"request_ids": [str(payload["request_id"])]}
            await sio.emit(protocol.REQUEST_ACK, ack, to=sid)

    sio.on(event, receive)


def _on_stream_reply(
    sio: socketio.AsyncServer,
    event: protocol.RunnerToBackendCall[Any, Any],
) -> None:
    """Route a stream reply and answer the runner's ack callback.

    Only the process that owns the stream says that it is closed; every other
    refusal leaves the reply with the runner, which sends it again.
    """

    async def receive(sid: str, data: object) -> protocol.StreamReplyAck:
        try:
            runner_id = await _require_runner_id(sio, sid, event)
        except _DATABASE_AWAY as exc:
            _log_unchecked(event, exc)
            return {"ok": False, "error": "unavailable"}
        if not runner_id:
            return {"ok": False, "error": "unauthenticated"}
        payload = parse_payload(event, data)
        if payload is None:
            return {"ok": False, "error": "invalid"}
        delivery = await route_runner_reply(
            event, dict(payload), runner_id, service=get_runner_service()
        )
        if delivery is ReplyDelivery.ACCEPTED:
            return {"ok": True}
        if delivery is ReplyDelivery.CLOSED:
            return {"ok": False, "closed": True, "error": "closed"}
        return {"ok": False, "error": "unavailable"}

    sio.on(event, receive)


def _register_event_handlers(sio: socketio.AsyncServer) -> None:
    """Register the connection handlers and every runner→backend event."""
    sio.on("connect", _connect_handler(sio))
    sio.on("disconnect", _disconnect)
    _on(sio, protocol.RUNNER_REGISTER, _runner_register_handler(sio))
    _on(sio, protocol.RUNNER_HEARTBEAT, _runner_heartbeat)
    _on(sio, protocol.RUNNER_UPDATE_STATUS, _runner_update_status)
    _on(sio, protocol.RUNNER_INVENTORY, _runner_inventory)
    _on(sio, protocol.RUNNER_SYSTEM_METRICS, _runner_system_metrics)
    _on(sio, protocol.OPERATION_HEARTBEAT, _operation_heartbeat)
    _on(sio, protocol.OPERATION_INSPECTION, _operation_inspection)
    _on(sio, protocol.OPERATION_RESULT, _operation_result_handler(sio))
    _on(sio, protocol.WORKSPACE_ERROR, _workspace_error)
    _on(sio, protocol.TERMINAL_STARTED, _terminal_started)
    _on(sio, protocol.TERMINAL_OUTPUT, _terminal_output)
    _on(sio, protocol.TERMINAL_CLOSED, _terminal_closed)
    _on(sio, protocol.DESKTOP_STARTED, _desktop_started)
    _on(sio, protocol.DESKTOP_PROCESS, _desktop_process)
    _on(sio, protocol.DESKTOP_STOPPED, _desktop_stopped)
    _on(sio, protocol.DESKTOP_VIEWER_RELEASED, _desktop_viewer_released)
    _on(sio, protocol.DESKTOP_PROXY_WS_FRAME, _desktop_proxy_ws_frame)
    _on(sio, protocol.DESKTOP_PROXY_WS_CLOSED, _desktop_proxy_ws_closed)
    _on(sio, protocol.FILES_LIST_RESULT, _files_list_result)
    _on(sio, protocol.FILES_FIND_RESULT, _files_find_result)
    _on(sio, protocol.IMAGE_BUILD_PROGRESS, _image_build_progress)
    # RPC replies stay inside the backend; stream replies also ACK acceptance.
    for event in RPC_REPLY_EVENTS:
        _on_reply(sio, event)
    for call in STREAM_REPLY_EVENTS:
        _on_stream_reply(sio, call)


# --- Connection -------------------------------------------------------------


def _connect_handler(
    sio: socketio.AsyncServer,
) -> Callable[[str, dict[str, Any], dict[str, Any] | None], Awaitable[None]]:
    """Return the handler that authenticates a runner connection."""

    async def connect(
        sid: str, environ: dict[str, Any], auth: dict[str, Any] | None = None
    ) -> None:
        """Authenticate a runner by its Bearer header or ``auth.token``."""
        service = get_runner_service()
        token = _extract_bearer_token(environ)
        if not token and isinstance(auth, dict):
            token = str(auth.get("token") or "").strip()
        if not token:
            logger.warning("runner_connection_rejected", reason="no token", sid=sid)
            raise ConnectionRefused("Missing Authorization header")

        try:
            runner = await sync_to_async(service.runner_lifecycle.authenticate_runner)(
                token
            )
            await sync_to_async(service.runner_lifecycle.connect_runner)(
                runner, sid=sid
            )
        except AuthenticationError as exc:
            logger.warning("runner_connection_rejected", reason="token", sid=sid)
            raise ConnectionRefused("Invalid API token") from exc
        except _DATABASE_AWAY as exc:
            # Says nothing about the token: the runner tries again.
            logger.warning(
                "runner_connection_rejected",
                reason="database",
                error=type(exc).__name__,
                sid=sid,
            )
            raise ConnectionRefused("The backend is not ready") from exc
        # Store runner_id in the session for later lookups
        await sio.save_session(sid, {"runner_id": str(runner.id)})
        logger.info("runner_connected", runner_id=str(runner.id), sid=sid)

    return connect


async def _disconnect(sid: str) -> None:
    """Handle runner disconnection."""
    await close_runner_ws_tunnels(sid)
    service = get_runner_service()
    runner_id = await sync_to_async(service.runner_lifecycle.unregister_runner)(sid)
    if runner_id:
        await announce_runner(runner_id)
    logger.info("runner_disconnected", sid=sid)


def _extract_bearer_token(environ: dict[str, Any]) -> str | None:
    """Extract the Bearer token from the Authorization header."""
    auth_header = str(environ.get("HTTP_AUTHORIZATION", ""))
    if auth_header.startswith("Bearer "):
        return auth_header[7:].strip() or None
    return None


# --- Runner state -----------------------------------------------------------


def _deleted_runner(event: str, runner_id: str, sid: str) -> None:
    """Log an event of a runner whose row was deleted meanwhile."""
    logger.warning(
        "runner_event_for_deleted_runner",
        event_name=event,
        runner_id=runner_id,
        sid=sid,
    )


def _runner_register_handler(
    sio: socketio.AsyncServer,
) -> Handler[protocol.RunnerRegister]:
    """Return the handler that records what a connected runner says it can do."""

    async def runner_register(
        sid: str, runner_id: str, data: protocol.RunnerRegister
    ) -> None:
        """Make the session usable: requests and streams go on from here.

        The DB worker owns lifecycle delivery. Result replay from the runner
        runs before its first heartbeat; reconnect never authorizes cleanup.
        """
        runner = await sync_to_async(
            get_runner_service().runner_lifecycle.register_runner
        )(
            uuid.UUID(runner_id),
            sid,
            _registration(data),
            desktop_epoch=data["desktop_leases"]["epoch"],
        )
        if runner is None:
            logger.warning("runner_registration_outdated", runner_id=runner_id, sid=sid)
            return
        await sio.save_session(
            sid, {"runner_id": runner_id, "resumes": runner.resumes_work}
        )
        await announce_runner(runner_id)

    return runner_register


def _registration(data: protocol.RunnerRegister) -> RunnerRegistration:
    """Read a registration; what does not fit its columns is cut off."""
    capabilities = [
        name for name in data.get("capabilities", []) if len(name) <= _NAME_LENGTH
    ]
    return RunnerRegistration(
        process_epoch=data["inventory_epoch"][:_NAME_LENGTH],
        version=data.get("version", "")[:_NAME_LENGTH],
        capabilities=tuple(sorted(set(capabilities))[:_MAX_CAPABILITIES]),
        update=_reported_update(data.get("update")),
    )


def _reported_update(update: protocol.RunnerUpdateState | None) -> ReportedUpdate:
    if update is None:
        return NO_UPDATE
    return ReportedUpdate(update["state"], update["target"], update.get("reason", ""))


async def _runner_update_status(
    _sid: str, runner_id: str, data: protocol.RunnerUpdateState
) -> None:
    """Record how the update of a runner goes on."""
    await sync_to_async(get_runner_service().runner_updates.record)(
        uuid.UUID(runner_id), _reported_update(data)
    )


async def _runner_heartbeat(
    sid: str, runner_id: str, data: protocol.RunnerHeartbeat
) -> None:
    """Refresh liveness, reconcile workspace states and follow the updates."""
    service = get_runner_service()
    runner = await sync_to_async(service.runner_lifecycle.get_runner_or_none)(
        uuid.UUID(runner_id)
    )
    if runner is None:
        _deleted_runner(protocol.RUNNER_HEARTBEAT, runner_id, sid)
        return
    # Refresh transport liveness before potentially slow reconciliation.
    await sync_to_async(service.runner_lifecycle.record_runner_heartbeat)(runner)
    await service.runner_updates.follow_up(runner)
    if not data["workspace_states_observed"]:
        return
    credential_sync_ids = await sync_to_async(
        service.heartbeat_reconciler.handle_heartbeat
    )(runner=runner, workspaces=data["workspaces"])
    service.session_store.note_desktop_report(runner_id, sid)
    # Async verify pass for heartbeat-vanished process rows: the sync
    # heartbeat only stashes candidates (no RPCs allowed there); this
    # resolves them against the runner: live rows reattach as RUNNING,
    # confirmed-gone rows become EXITED, unverifiable rows stay RUNNING.
    try:
        await service.heartbeat_reconciler.reconcile_vanished_processes(runner)
    except Exception:
        logger.exception(
            "reconcile_vanished_processes_failed", runner_id=runner_id, secret_safe=True
        )
    if credential_sync_ids:
        await service.credential_sync.dispatch_credential_reconcile(credential_sync_ids)


async def _runner_inventory(
    sid: str, runner_id: str, data: protocol.RunnerInventory
) -> None:
    """Record a full runtime inventory scan."""
    await sync_to_async(StorageService.record_inventory)(runner_id, sid, dict(data))


async def _runner_system_metrics(
    sid: str, runner_id: str, data: protocol.RunnerSystemMetrics
) -> None:
    """Persist host system metrics reported by a runner once per minute."""
    runner = await sync_to_async(
        get_runner_service().runner_lifecycle.get_runner_or_none
    )(uuid.UUID(runner_id))
    if runner is None:
        _deleted_runner(protocol.RUNNER_SYSTEM_METRICS, runner_id, sid)
        return
    try:
        await sync_to_async(
            get_runner_service().runner_lifecycle.record_runner_system_metrics
        )(runner, dict(data))
    except Exception:
        logger.exception(
            "runner_system_metrics_failed", runner_id=runner_id, secret_safe=True
        )


# --- Lifecycle operations ---------------------------------------------------


async def _operation_heartbeat(
    _sid: str, runner_id: str, data: protocol.OperationIdentity
) -> None:
    """Record that the runner executes the bound lifecycle attempt."""
    await sync_to_async(
        get_runner_service().runner_transport.record_operation_heartbeat
    )(runner_id, dict(data))


async def _operation_inspection(
    sid: str, runner_id: str, evidence: protocol.OperationEvidence
) -> None:
    """Reconcile terminal outcomes and safely close verified interruptions."""
    await sync_to_async(DispositionService.recover_inspection)(
        get_runner_service(), runner_id, sid, dict(evidence)
    )


def _operation_result_handler(
    sio: socketio.AsyncServer,
) -> Handler[protocol.OperationResult]:
    """Return the handler that applies results and acks accepted ones."""

    async def operation_result(
        sid: str, runner_id: str, packet: protocol.OperationResult
    ) -> None:
        data = packet["data"]
        accepted = await sync_to_async(get_runner_service().apply_operation_result)(
            runner_id, packet["event"], dict(data)
        )
        if accepted:
            ack: protocol.OperationIdentity = {
                "operation_id": data["operation_id"],
                "attempt": data["attempt"],
                "target": data["target"],
                "runner_id": data["runner_id"],
            }
            await sio.emit(protocol.OPERATION_ACK, ack, to=sid)

    return operation_result


async def _workspace_error(
    _sid: str, runner_id: str, data: protocol.WorkspaceError
) -> None:
    """Handle direct RPC errors; lifecycle failures require operation:result."""
    await sync_to_async(
        get_runner_service().workspace_results.handle_workspace_rpc_error
    )(task_id=data["task_id"], error=data["error"], runner_id=runner_id)


# --- Terminals --------------------------------------------------------------


async def _terminal_started(
    _sid: str, runner_id: str, data: protocol.TerminalStarted
) -> None:
    """Hand a started PTY to the user that requested it."""
    await get_runner_service().terminal_sessions.handle_terminal_started(
        runner_id, data
    )


async def _terminal_output(
    _sid: str, runner_id: str, data: protocol.TerminalOutput
) -> None:
    """Forward PTY output to the attached clients."""
    await get_runner_service().terminal_sessions.handle_terminal_output(runner_id, data)


async def _terminal_closed(
    _sid: str, runner_id: str, data: protocol.TerminalClosed
) -> None:
    """Tell the attached clients that a PTY ended."""
    await get_runner_service().terminal_sessions.handle_terminal_closed(runner_id, data)


# --- Desktop ----------------------------------------------------------------


async def _desktop_started(
    _sid: str, runner_id: str, data: protocol.DesktopStarted
) -> None:
    """Record a started desktop and its viewer lease."""
    await get_runner_service().desktop_events.handle_desktop_started(runner_id, data)


async def _desktop_process(
    _sid: str, runner_id: str, data: protocol.DesktopProcess
) -> None:
    """Record a desktop process announcement used for proxy routing."""
    await get_runner_service().desktop_events.handle_desktop_process(runner_id, data)


async def _desktop_stopped(
    _sid: str, runner_id: str, data: protocol.DesktopStopped
) -> None:
    """Record a stopped desktop process."""
    await get_runner_service().desktop_events.handle_desktop_stopped(runner_id, data)


async def _desktop_viewer_released(
    _sid: str, runner_id: str, data: protocol.DesktopViewerReleased
) -> None:
    """Handle a viewer lease release while computer use still holds the display.

    Only releases of a backend task (task:stop_desktop) are applied; the
    runner's own lifecycle announcements carry no task and are dropped.
    """
    task_id = data.get("task_id")
    if not task_id:
        return
    await get_runner_service().desktop_events.handle_desktop_viewer_released(
        runner_id, task_id, data
    )


async def _desktop_proxy_ws_frame(
    _sid: str, runner_id: str, data: protocol.DesktopProxyWsFrame
) -> None:
    """Forward runner-originated desktop WebSocket frames to the proxy app."""
    await push_runner_ws_frame(
        data["tunnel_id"],
        runner_id,
        text=data.get("text"),
        data=data.get("data"),
        encoding=data.get("encoding"),
    )


async def _desktop_proxy_ws_closed(
    _sid: str, runner_id: str, data: protocol.DesktopProxyWsClosed
) -> None:
    """Forward runner-originated desktop tunnel close notifications."""
    await push_runner_ws_closed(
        data["tunnel_id"], runner_id, code=data.get("code", 1000)
    )


# --- Files and images -------------------------------------------------------


async def _files_list_result(
    _sid: str, runner_id: str, data: protocol.FilesListResult
) -> None:
    """Forward a directory listing to the frontend."""
    await get_runner_service().file_transfer.handle_files_list_result(
        data, runner_id=runner_id
    )


async def _files_find_result(
    _sid: str, runner_id: str, data: protocol.FilesFindResult
) -> None:
    """Forward a file search result to the frontend."""
    await get_runner_service().file_transfer.handle_files_find_result(
        data, runner_id=runner_id
    )


async def _image_build_progress(
    _sid: str, runner_id: str, data: protocol.ImageBuildProgress
) -> None:
    """Record one streamed image build log line."""
    await sync_to_async(
        get_runner_service().image_lifecycle.handle_image_build_progress
    )(
        build_job_id=data["build_job_id"],
        line=data["line"],
        task_id=data["task_id"],
        runner_id=runner_id,
    )
