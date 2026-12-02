"""Socket.IO app and the runner namespace handlers.

Registers the runner (``/``) and frontend (``/frontend``, see
``frontend_socket``) handlers on the shared AsyncServer owned by
``common.realtime``. A thin adapter between the Socket.IO protocol and the
runner services; only the ASGI entry point (config/asgi.py) imports it.

Every runner event comes from the catalogue in ``contracts/realtime``: a
handler runs only for an authenticated, current runner session and only with
a payload that conforms to the event's contract (``parse_payload``).
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import socketio
import structlog
from asgiref.sync import sync_to_async
from socketio.exceptions import ConnectionRefusedError as ConnectionRefused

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
    notify_runner_disconnected,
    route_runner_reply,
)
from apps.runners.services.storage import StorageService
from common.generated import realtime_runner as protocol
from common.realtime import get_sio_server
from common.realtime_contract import parse_payload

P = TypeVar("P")

logger = structlog.get_logger(__name__)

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
    current = await sync_to_async(
        get_runner_service().runner_lifecycle.is_current_runner_session
    )(runner_id, sid, require_online=event != protocol.RUNNER_HEARTBEAT)
    return str(runner_id) if current else None


def _on(
    sio: socketio.AsyncServer,
    event: protocol.RunnerToBackendEvent[P],
    handle: Handler[P],
) -> None:
    """Register *handle* for an authenticated runner event with a valid payload."""

    async def receive(sid: str, data: object) -> None:
        runner_id = await _require_runner_id(sio, sid, event)
        if not runner_id:
            return
        payload = parse_payload(event, data)
        if payload is not None:
            await handle(sid, runner_id, payload)

    sio.on(event, receive)


def _on_reply(
    sio: socketio.AsyncServer,
    event: protocol.RunnerToBackendEvent[Any],
) -> None:
    """Route an RPC reply to its owning domain service (local or relayed)."""

    async def receive(sid: str, data: object) -> None:
        runner_id = await _require_runner_id(sio, sid, event)
        payload = parse_payload(event, data) if runner_id else None
        if runner_id and payload is not None:
            await route_runner_reply(
                event, dict(payload), runner_id, service=get_runner_service()
            )

    sio.on(event, receive)


def _on_stream_reply(
    sio: socketio.AsyncServer,
    event: protocol.RunnerToBackendCall[Any, Any],
) -> None:
    """Route a stream reply and answer the runner's ack callback."""

    async def receive(sid: str, data: object) -> protocol.StreamReplyAck:
        runner_id = await _require_runner_id(sio, sid, event)
        if not runner_id:
            return {"ok": False, "error": "unauthenticated"}
        payload = parse_payload(event, data)
        if payload is None:
            return {"ok": False}
        accepted = await route_runner_reply(
            event, dict(payload), runner_id, service=get_runner_service()
        )
        return {"ok": bool(accepted)}

    sio.on(event, receive)


def _register_event_handlers(sio: socketio.AsyncServer) -> None:
    """Register the connection handlers and every runner→backend event."""
    sio.on("connect", _connect_handler(sio))
    sio.on("disconnect", _disconnect)
    _on(sio, protocol.RUNNER_REGISTER, _runner_register)
    _on(sio, protocol.RUNNER_HEARTBEAT, _runner_heartbeat)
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
        except Exception as exc:
            logger.warning("runner_connection_rejected", reason="token", sid=sid)
            raise ConnectionRefused("Invalid API token") from exc

        await sync_to_async(service.runner_lifecycle.register_runner)(runner, sid=sid)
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
        await notify_runner_disconnected(runner_id)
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


async def _runner_register(
    sid: str, runner_id: str, data: protocol.RunnerRegister
) -> None:
    """Handle runner registration with runtime capabilities.

    The DB worker owns lifecycle delivery. Result replay from the runner runs
    before its first heartbeat; reconnect never authorizes cleanup.
    """
    runner = await sync_to_async(
        get_runner_service().runner_lifecycle.get_runner_or_none
    )(uuid.UUID(runner_id))
    if runner is None:
        _deleted_runner(protocol.RUNNER_REGISTER, runner_id, sid)
        return
    await sync_to_async(get_runner_service().runner_lifecycle.register_runner)(
        runner, sid=sid, desktop_epoch=data["desktop_leases"]["epoch"]
    )


async def _runner_heartbeat(
    sid: str, runner_id: str, data: protocol.RunnerHeartbeat
) -> None:
    """Refresh liveness, renew terminal leases and reconcile workspace states."""
    service = get_runner_service()
    runner = await sync_to_async(
        get_runner_service().runner_lifecycle.get_runner_or_none
    )(uuid.UUID(runner_id))
    if runner is None:
        _deleted_runner(protocol.RUNNER_HEARTBEAT, runner_id, sid)
        return
    # Refresh transport liveness before potentially slow reconciliation.
    await sync_to_async(service.runner_lifecycle.record_runner_heartbeat)(runner)
    # Leases lapse on the runner unless an attached client is confirmed.
    try:
        await service.terminal_sessions.renew_terminal_leases(runner)
    except Exception:
        logger.exception("terminal_lease_renewal_failed", runner_id=runner_id)
    if not data["workspace_states_observed"]:
        return
    credential_sync_ids = await sync_to_async(
        service.heartbeat_reconciler.handle_heartbeat
    )(runner=runner, workspaces=[dict(item) for item in data["workspaces"]])
    # Async verify pass for heartbeat-vanished process rows: the sync
    # heartbeat only stashes candidates (no RPCs allowed there); this
    # resolves them against the runner: live rows reattach as RUNNING,
    # confirmed-gone rows become EXITED, unverifiable rows stay RUNNING.
    try:
        await service.heartbeat_reconciler.reconcile_vanished_processes(runner)
    except Exception:
        logger.exception("reconcile_vanished_processes_failed", runner_id=runner_id)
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
        logger.exception("runner_system_metrics_failed", runner_id=runner_id)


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
    """Route a started PTY to the client that requested it."""
    await get_runner_service().terminal_sessions.handle_terminal_started(
        task_id=data["task_id"],
        workspace_id=data["workspace_id"],
        terminal_id=data["terminal_id"],
        runner_id=runner_id,
    )


async def _terminal_output(
    _sid: str, runner_id: str, data: protocol.TerminalOutput
) -> None:
    """Forward PTY output to the frontend."""
    await get_runner_service().terminal_sessions.handle_terminal_output(
        workspace_id=data["workspace_id"],
        terminal_id=data["terminal_id"],
        data=data["data"],
        runner_id=runner_id,
    )


async def _terminal_closed(
    _sid: str, runner_id: str, data: protocol.TerminalClosed
) -> None:
    """Drop the route of an ended PTY."""
    await get_runner_service().terminal_sessions.handle_terminal_closed(
        workspace_id=data["workspace_id"],
        terminal_id=data["terminal_id"],
        runner_id=runner_id,
        reason=data["reason"],
    )


# --- Desktop ----------------------------------------------------------------


async def _desktop_started(
    _sid: str, runner_id: str, data: protocol.DesktopStarted
) -> None:
    """Record a started desktop and its viewer lease."""
    await get_runner_service().desktop_events.handle_desktop_started(
        task_id=data["task_id"],
        workspace_id=data["workspace_id"],
        port=data["port"],
        guest_ip=data["guest_ip"],
        runner_id=runner_id,
        viewer=data["viewer"],
        computer_use=data["computer_use"],
        mcp=data["mcp"],
        holder_count=data["holder_count"],
        generation=data["generation"],
        epoch=data["epoch"],
    )


async def _desktop_process(
    _sid: str, runner_id: str, data: protocol.DesktopProcess
) -> None:
    """Record a desktop process announcement used for proxy routing."""
    await get_runner_service().desktop_events.handle_desktop_process(
        workspace_id=data["workspace_id"],
        port=data["port"],
        guest_ip=data["guest_ip"],
        runner_id=runner_id,
        viewer=data["viewer"],
        computer_use=data["computer_use"],
        mcp=data["mcp"],
        holder_count=data["holder_count"],
        generation=data["generation"],
        epoch=data["epoch"],
    )


async def _desktop_stopped(
    _sid: str, runner_id: str, data: protocol.DesktopStopped
) -> None:
    """Record a stopped desktop process."""
    await get_runner_service().desktop_events.handle_desktop_stopped(
        task_id=data.get("task_id"),
        workspace_id=data["workspace_id"],
        runner_id=runner_id,
        generation=data["generation"],
        epoch=data["epoch"],
    )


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
        task_id=task_id,
        workspace_id=data["workspace_id"],
        runner_id=runner_id,
        computer_use_active=data["computer_use"],
        viewer_held=data["viewer"],
        mcp=data["mcp"],
        holder_count=data["holder_count"],
        generation=data["generation"],
        epoch=data["epoch"],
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
    await get_runner_service().file_transfer.handle_files_result(
        protocol.FILES_LIST_RESULT, dict(data), runner_id=runner_id
    )


async def _files_find_result(
    _sid: str, runner_id: str, data: protocol.FilesFindResult
) -> None:
    """Forward a file search result to the frontend."""
    await get_runner_service().file_transfer.handle_files_result(
        protocol.FILES_FIND_RESULT, dict(data), runner_id=runner_id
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
