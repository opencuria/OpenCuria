"""Socket.IO app and the runner namespace handlers.

Registers the runner (``/``) and frontend (``/frontend``, see
``frontend_socket``) handlers on the shared AsyncServer owned by
``common.realtime``. A thin adapter between the Socket.IO protocol and the
runner services; only the ASGI entry point (config/asgi.py) imports it.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable

import socketio
from asgiref.sync import sync_to_async

from apps.runners.services.composition import get_runner_service
from apps.runners.services.infra.desktop_tunnels import (
    close_runner_ws_tunnels,
    push_runner_ws_closed,
    push_runner_ws_frame,
)
from apps.runners.services.reply_routing import (
    RUNNER_REPLY_METHODS,
    notify_runner_disconnected,
    route_runner_reply,
)
from apps.runners.services.storage import StorageService
from common.realtime import (
    get_sio_server,
)

logger = logging.getLogger(__name__)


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
    """Return the runner_id from *sid*'s session, or warn and return None.

    All runner→backend event handlers call this so that events from
    sessions that were never properly authenticated are silently dropped.
    """
    session = await sio.get_session(sid)
    runner_id = session.get("runner_id") if session else None
    if not runner_id:
        logger.warning("%s from unauthenticated session (sid=%s)", event, sid)
    if runner_id:
        current = await sync_to_async(
            get_runner_service().runner_lifecycle.is_current_runner_session
        )(runner_id, sid, require_online=event != "runner:heartbeat")
        if not current:
            return None
    return runner_id


def _register_event_handlers(sio: socketio.AsyncServer) -> None:
    """Register all Socket.IO event handlers."""

    @sio.on("runner:inventory")
    async def runner_inventory(sid: str, data: dict) -> None:
        runner_id = await _require_runner_id(sio, sid, "runner:inventory")
        if runner_id:
            await sync_to_async(StorageService.record_inventory)(runner_id, sid, data)

    @sio.on("operation:heartbeat")
    async def operation_heartbeat(sid: str, data: dict) -> None:
        runner_id = await _require_runner_id(sio, sid, "operation:heartbeat")
        if not runner_id:
            return
        await sync_to_async(
            get_runner_service().runner_transport.record_operation_heartbeat
        )(runner_id, data)

    @sio.on("operation:inspection")
    async def operation_inspection(sid: str, evidence: dict) -> None:
        """Reconcile terminal outcomes and safely close verified interruptions."""
        from apps.runners.services.disposition import DispositionService

        runner_id = await _require_runner_id(sio, sid, "operation:inspection")
        if not runner_id:
            return
        await sync_to_async(DispositionService.recover_inspection)(
            get_runner_service(), runner_id, sid, evidence
        )

    @sio.on("operation:result")
    async def operation_result(sid: str, packet: dict) -> None:
        runner_id = await _require_runner_id(sio, sid, "operation:result")
        if not runner_id:
            return
        data = packet.get("data", {})
        accepted = await sync_to_async(get_runner_service().apply_operation_result)(
            runner_id, packet.get("event", ""), data
        )
        if accepted:
            await sio.emit(
                "operation:ack",
                {
                    k: data[k]
                    for k in ("operation_id", "attempt", "target", "runner_id")
                },
                to=sid,
            )

    @sio.event
    async def connect(sid: str, environ: dict, auth: dict | None = None) -> None:
        """Authenticate a runner by its Bearer header or ``auth.token``."""
        service = get_runner_service()
        token = _extract_bearer_token(environ)
        if not token and isinstance(auth, dict):
            token = str(auth.get("token") or "").strip()
        if not token:
            logger.warning("Connection rejected: no Bearer token (sid=%s)", sid)
            raise socketio.exceptions.ConnectionRefusedError(
                "Missing Authorization header"
            )

        try:
            runner = await sync_to_async(service.runner_lifecycle.authenticate_runner)(
                token
            )
        except Exception:
            logger.warning("Connection rejected: invalid token (sid=%s)", sid)
            raise socketio.exceptions.ConnectionRefusedError("Invalid API token")

        await sync_to_async(service.runner_lifecycle.register_runner)(runner, sid=sid)
        # Store runner_id in the session for later lookups
        await sio.save_session(sid, {"runner_id": str(runner.id)})
        logger.info("Runner connected: %s (sid=%s)", runner.id, sid)

    @sio.event
    async def disconnect(sid: str) -> None:
        """Handle runner disconnection."""
        await close_runner_ws_tunnels(sid)
        service = get_runner_service()
        runner_id = await sync_to_async(service.runner_lifecycle.unregister_runner)(sid)
        if runner_id:
            await notify_runner_disconnected(runner_id)
        logger.info("Runner disconnected (sid=%s)", sid)

    # --- Runner → Backend events ---

    @sio.on("runner:register")
    async def on_runner_register(sid: str, data: dict) -> None:
        """Handle runner registration with runtime capabilities."""
        service = get_runner_service()
        if not await _require_runner_id(sio, sid, "runner:register"):
            return
        session = await sio.get_session(sid)
        runner_id = session.get("runner_id")

        if not runner_id:
            logger.warning("runner:register from unknown session (sid=%s)", sid)
            return

        runner = await sync_to_async(service.runner_lifecycle.get_runner_or_none)(
            uuid.UUID(runner_id)
        )
        if runner is None:
            logger.warning(
                "runner:register for deleted runner %s (sid=%s)",
                runner_id,
                sid,
            )
            return

        await sync_to_async(service.runner_lifecycle.register_runner)(
            runner,
            sid=sid,
            desktop_epoch=(data.get("desktop_leases") or {}).get("epoch"),
        )

        # DB worker owns lifecycle delivery. Result replay from runner runs
        # before its first heartbeat; reconnect never authorizes cleanup.

    @sio.on("workspace:error")
    async def on_workspace_error(sid: str, data: dict) -> None:
        """Handle direct RPC errors; lifecycle failures require operation:result."""
        runner_id = await _require_runner_id(sio, sid, "workspace:error")
        if not runner_id:
            return
        service = get_runner_service()
        await sync_to_async(service.workspace_results.handle_workspace_rpc_error)(
            task_id=data["task_id"],
            error=data["error"],
            runner_id=runner_id,
        )

    # RPC replies stay inside the backend; stream replies also ACK acceptance.
    def register_reply(event: str, *, ack: bool = False) -> None:
        @sio.on(event)
        async def on_reply(sid: str, data: dict) -> dict | None:
            runner_id = await _require_runner_id(sio, sid, event)
            if not runner_id:
                return {"ok": False, "error": "unauthenticated"} if ack else None
            accepted = await route_runner_reply(
                event, data, runner_id, service=get_runner_service()
            )
            return {"ok": bool(accepted)} if ack else None

    for event, (domain, _method) in RUNNER_REPLY_METHODS.items():
        register_reply(event, ack=domain == "stream_transport")

    # --- Terminal events from runner ---

    @sio.on("terminal:started")
    async def on_terminal_started(sid: str, data: dict) -> None:
        """Handle terminal:started event from runner."""
        runner_id = await _require_runner_id(sio, sid, "terminal:started")
        if not runner_id:
            return
        service = get_runner_service()
        await service.terminal_sessions.handle_terminal_started(
            task_id=data["task_id"],
            workspace_id=data["workspace_id"],
            terminal_id=data["terminal_id"],
            runner_id=runner_id,
        )

    @sio.on("terminal:output")
    async def on_terminal_output(sid: str, data: dict) -> None:
        """Handle terminal:output event from runner — forward to frontend."""
        runner_id = await _require_runner_id(sio, sid, "terminal:output")
        if not runner_id:
            return
        service = get_runner_service()
        await service.terminal_sessions.handle_terminal_output(
            workspace_id=data["workspace_id"],
            terminal_id=data["terminal_id"],
            data=data["data"],
            runner_id=runner_id,
        )

    @sio.on("terminal:closed")
    async def on_terminal_closed(sid: str, data: dict) -> None:
        """Handle terminal:closed event from runner."""
        runner_id = await _require_runner_id(sio, sid, "terminal:closed")
        if not runner_id:
            return
        service = get_runner_service()
        reason = data.get("reason")
        await service.terminal_sessions.handle_terminal_closed(
            workspace_id=data["workspace_id"],
            terminal_id=data["terminal_id"],
            runner_id=runner_id,
            reason=reason if isinstance(reason, str) else None,
        )

    # --- Desktop session events from runner ---

    @sio.on("desktop:started")
    async def on_desktop_started(sid: str, data: dict) -> None:
        """Handle desktop:started event from runner."""
        runner_id = await _require_runner_id(sio, sid, "desktop:started")
        if not runner_id:
            return
        service = get_runner_service()
        await service.desktop_events.handle_desktop_started(
            task_id=data.get("task_id"),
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

    @sio.on("desktop:process")
    async def on_desktop_process(sid: str, data: dict) -> None:
        """Handle desktop process announcement used for proxy routing."""
        runner_id = await _require_runner_id(sio, sid, "desktop:process")
        if not runner_id:
            return
        service = get_runner_service()
        await service.desktop_events.handle_desktop_process(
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

    @sio.on("desktop:stopped")
    async def on_desktop_stopped(sid: str, data: dict) -> None:
        """Handle desktop:stopped event from runner."""
        runner_id = await _require_runner_id(sio, sid, "desktop:stopped")
        if not runner_id:
            return
        service = get_runner_service()
        await service.desktop_events.handle_desktop_stopped(
            task_id=data.get("task_id"),
            workspace_id=data["workspace_id"],
            runner_id=runner_id,
            generation=data["generation"],
            epoch=data["epoch"],
        )

    @sio.on("desktop:viewer_released")
    async def on_desktop_viewer_released(sid: str, data: dict) -> None:
        """Handle viewer lease release while computer-use still holds the display."""
        runner_id = await _require_runner_id(sio, sid, "desktop:viewer_released")
        if not runner_id:
            return
        service = get_runner_service()
        await service.desktop_events.handle_desktop_viewer_released(
            task_id=data["task_id"],
            workspace_id=data["workspace_id"],
            runner_id=runner_id,
            computer_use_active=data["computer_use"],
            viewer_held=data["viewer"],
            mcp=data["mcp"],
            holder_count=data["holder_count"],
            generation=data["generation"],
            epoch=data["epoch"],
        )

    @sio.on("desktop:proxy_ws_frame")
    async def on_desktop_proxy_ws_frame(sid: str, data: dict) -> None:
        """Forward runner-originated desktop WebSocket frames to the proxy app."""
        runner_id = await _require_runner_id(sio, sid, "desktop:proxy_ws_frame")
        if not runner_id:
            return

        await push_runner_ws_frame(
            data["tunnel_id"],
            runner_id,
            text=data.get("text"),
            data=data.get("data"),
            encoding=data.get("encoding"),
        )

    @sio.on("desktop:proxy_ws_closed")
    async def on_desktop_proxy_ws_closed(sid: str, data: dict) -> None:
        """Forward runner-originated desktop tunnel close notifications."""
        runner_id = await _require_runner_id(sio, sid, "desktop:proxy_ws_closed")
        if not runner_id:
            return

        await push_runner_ws_closed(
            data["tunnel_id"],
            runner_id,
            code=int(data.get("code", 1000)),
        )

    # --- File explorer events from runner ---

    @sio.on("files:list_result")
    async def on_files_list_result(sid: str, data: dict) -> None:
        """Forward files:list_result from runner to frontend."""
        runner_id = await _require_runner_id(sio, sid, "files:list_result")
        if not runner_id:
            return
        service = get_runner_service()
        await service.file_transfer.handle_files_result(
            "files:list_result", data, runner_id=runner_id
        )

    @sio.on("files:find_result")
    async def on_files_find_result(sid: str, data: dict) -> None:
        """Forward files:find_result from runner to frontend."""
        runner_id = await _require_runner_id(sio, sid, "files:find_result")
        if not runner_id:
            return
        service = get_runner_service()
        await service.file_transfer.handle_files_result(
            "files:find_result", data, runner_id=runner_id
        )

    # --- Image build progress from runner ---

    @sio.on("image:build_progress")
    async def on_image_build_progress(sid: str, data: dict) -> None:
        """Handle streamed image build logs from runner."""
        runner_id = await _require_runner_id(sio, sid, "image:build_progress")
        if not runner_id:
            return
        service = get_runner_service()
        await sync_to_async(service.image_lifecycle.handle_image_build_progress)(
            build_job_id=data.get("build_job_id", ""),
            line=data.get("line", ""),
            task_id=data.get("task_id", ""),
            runner_id=runner_id,
        )

    @sio.on("runner:system_metrics")
    async def on_runner_system_metrics(sid: str, data: dict) -> None:
        """Persist host system metrics reported by a runner once per minute."""
        service = get_runner_service()
        if not await _require_runner_id(sio, sid, "runner:system_metrics"):
            return
        session = await sio.get_session(sid)
        runner_id = session.get("runner_id")

        if not runner_id:
            logger.warning("runner:system_metrics from unknown session (sid=%s)", sid)
            return

        runner = await sync_to_async(service.runner_lifecycle.get_runner_or_none)(
            uuid.UUID(runner_id)
        )
        if runner is None:
            logger.warning(
                "runner:system_metrics for deleted runner %s (sid=%s)",
                runner_id,
                sid,
            )
            return

        try:
            await sync_to_async(service.runner_lifecycle.record_runner_system_metrics)(
                runner, data
            )
            logger.debug(
                "System metrics stored for runner %s: cpu=%.1f%%",
                runner_id,
                data.get("cpu_usage_percent", 0.0),
            )
        except Exception:
            logger.exception("Failed to store system metrics for runner %s", runner_id)

    @sio.on("runner:heartbeat")
    async def on_runner_heartbeat(sid: str, data: dict) -> None:
        """Handle periodic heartbeat from a runner.

        Reconciles workspace states between the runner's actual
        container states and the backend's records.
        """
        service = get_runner_service()
        if not await _require_runner_id(sio, sid, "runner:heartbeat"):
            return
        session = await sio.get_session(sid)
        runner_id = session.get("runner_id")

        if not runner_id:
            logger.warning("runner:heartbeat from unknown session (sid=%s)", sid)
            return

        runner = await sync_to_async(service.runner_lifecycle.get_runner_or_none)(
            uuid.UUID(runner_id)
        )
        if runner is None:
            logger.warning(
                "runner:heartbeat for deleted runner %s (sid=%s)",
                runner_id,
                sid,
            )
            return

        # Refresh transport liveness before potentially slow reconciliation.
        await sync_to_async(service.runner_lifecycle.record_runner_heartbeat)(runner)
        # Leases lapse on the runner unless an attached client is confirmed.
        try:
            await service.terminal_sessions.renew_terminal_leases(runner)
        except Exception:
            logger.exception("Terminal lease renewal failed for runner %s", runner_id)
        if data.get("workspace_states_observed") is False:
            return

        credential_sync_ids = await sync_to_async(
            service.heartbeat_reconciler.handle_heartbeat
        )(
            runner=runner,
            workspaces=data.get("workspaces", []),
        )
        # Async verify pass for heartbeat-vanished process rows: the
        # sync heartbeat only stashes candidates (no RPCs allowed
        # there); this resolves them against the runner — live rows
        # reattach as RUNNING, confirmed-gone rows become EXITED,
        # unverifiable rows stay RUNNING.
        try:
            await service.heartbeat_reconciler.reconcile_vanished_processes(runner)
        except Exception:
            logger.exception(
                "reconcile_vanished_processes failed for runner %s",
                runner_id,
            )
        if credential_sync_ids:
            await service.credential_sync.dispatch_credential_reconcile(
                credential_sync_ids
            )


def _extract_bearer_token(environ: dict) -> str | None:
    """Extract the Bearer token from the Authorization header."""
    auth_header = environ.get("HTTP_AUTHORIZATION", "")
    if auth_header.startswith("Bearer "):
        return auth_header[7:].strip() or None
    return None
