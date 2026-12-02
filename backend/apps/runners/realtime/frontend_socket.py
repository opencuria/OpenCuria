"""Socket.IO handlers of the ``/frontend`` namespace (browser and mobile clients).

Every workspace-scoped event re-checks workspace access before it reaches the
runner services.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from functools import wraps

import socketio
from asgiref.sync import sync_to_async

from apps.runners.services.composition import get_runner_service
from common.exceptions import ConflictError
from common.realtime import (
    drop_frontend,
    register_frontend,
    subscribe_frontend,
    unsubscribe_frontend,
    user_room,
)

logger = logging.getLogger(__name__)


@sync_to_async
def _frontend_user_can_access_workspace(user_id: int, workspace_id: str) -> bool:
    """Return whether a frontend user may access a workspace.

    Same rule as the REST API: members may only access their own workspaces.
    """
    return get_runner_service().workspace_access.can_user_access_workspace(
        user_id, workspace_id
    )


async def _ensure_frontend_workspace_access(
    sio: socketio.AsyncServer,
    sid: str,
    workspace_id: str | None,
) -> bool:
    """Validate that the connected frontend user can access *workspace_id*."""
    if not workspace_id:
        return False

    session = await sio.get_session(sid, namespace="/frontend")
    user_id = session.get("user_id") if session else None
    if not user_id:
        logger.warning(
            "Frontend event rejected: no user in session (sid=%s)",
            sid,
        )
        return False

    if not await _frontend_user_can_access_workspace(int(user_id), workspace_id):
        logger.warning(
            "Frontend event rejected: unauthorized workspace access "
            "(sid=%s, user_id=%s, workspace_id=%s)",
            sid,
            user_id,
            workspace_id,
        )
        return False

    return True


def _frontend_conflict_response(
    sio: socketio.AsyncServer, event: str, **defaults: object
) -> Callable:
    """Translate conflicts into one requester-scoped protocol completion.

    The handler retains its authorization check before service dispatch. Read and
    chunked upload errors use the runner's content_result and upload_result events
    to settle existing client waiters, without duplicate completion callbacks.
    """

    def decorate(handler: Callable[..., Awaitable]) -> Callable:
        @wraps(handler)
        async def wrapped(sid: str, data: dict) -> object:
            try:
                return await handler(sid, data)
            except ConflictError as exc:
                payload = {
                    **defaults,
                    **{
                        key: data[key]
                        for key in (
                            "workspace_id",
                            "request_id",
                            "upload_id",
                            "terminal_id",
                            "path",
                            "query",
                        )
                        if key in data
                    },
                    "error": exc.message,
                    "code": exc.code,
                }
                await sio.emit(event, payload, to=sid, namespace="/frontend")
                return None

        return wrapped

    return decorate


def register_frontend_handlers(sio: socketio.AsyncServer) -> None:
    """Register Socket.IO event handlers for the /frontend namespace."""

    @sio.on("connect", namespace="/frontend")
    async def frontend_connect(
        sid: str, environ: dict, auth: dict | None = None
    ) -> None:
        """
        Handle frontend client connection with JWT authentication.

        The frontend sends { token: "<JWT>" } in the auth dict.
        The token is validated against the configured auth backend.
        """
        token = None
        if auth and isinstance(auth, dict):
            token = auth.get("token")

        if not token:
            logger.warning("Frontend connection rejected: no token (sid=%s)", sid)
            raise ConnectionRefusedError("Authentication required")

        try:
            from apps.accounts.auth_backends import get_auth_backend

            backend = get_auth_backend()
            user = await sync_to_async(backend.validate_access_token)(token)
            await sio.save_session(
                sid,
                {"user_id": str(user.id), "email": user.email},
                namespace="/frontend",
            )
            register_frontend(sid, str(user.id))
            # Owner-scoped events (e.g. a workspace created on another device)
            # reach the user without a workspace subscription.
            await sio.enter_room(sid, user_room(str(user.id)), namespace="/frontend")
            logger.info("Frontend client connected (sid=%s, user=%s)", sid, user.email)
        except Exception as exc:
            logger.warning(
                "Frontend connection rejected: invalid token (sid=%s, error=%s)",
                sid,
                exc,
            )
            raise ConnectionRefusedError("Invalid or expired token")

    @sio.on("disconnect", namespace="/frontend")
    async def frontend_disconnect(sid: str) -> None:
        """Clean up subscriptions and terminals when a frontend disconnects."""
        drop_frontend(sid)
        try:
            await get_runner_service().terminal_sessions.release_frontend_terminals(sid)
        except Exception:
            logger.exception("Releasing terminals of frontend %s failed", sid)
        logger.info("Frontend client disconnected (sid=%s)", sid)

    @sio.on("frontend:subscribe_workspace", namespace="/frontend")
    async def on_subscribe_workspace(sid: str, data: dict) -> None:
        """Subscribe a frontend client to events for a specific workspace."""
        workspace_id = data.get("workspace_id")
        if not workspace_id or not await _ensure_frontend_workspace_access(
            sio, sid, workspace_id
        ):
            return

        await sio.enter_room(sid, f"workspace:{workspace_id}", namespace="/frontend")
        subscribe_frontend(sid, workspace_id)
        logger.debug("Frontend %s subscribed to workspace %s", sid, workspace_id)

    @sio.on("frontend:unsubscribe_workspace", namespace="/frontend")
    async def on_unsubscribe_workspace(sid: str, data: dict) -> None:
        """Unsubscribe a frontend client from workspace events."""
        workspace_id = data.get("workspace_id")
        if not workspace_id:
            return

        if not await _ensure_frontend_workspace_access(sio, sid, workspace_id):
            return

        await sio.leave_room(sid, f"workspace:{workspace_id}", namespace="/frontend")
        unsubscribe_frontend(sid, workspace_id)
        await get_runner_service().terminal_sessions.release_frontend_terminals(
            sid, workspace_id
        )
        logger.debug("Frontend %s unsubscribed from workspace %s", sid, workspace_id)

    # --- Terminal events from frontend ---

    @sio.on("frontend:terminal_input", namespace="/frontend")
    @_frontend_conflict_response(sio, "terminal:error")
    async def on_frontend_terminal_input(sid: str, data: dict) -> None:
        """Forward terminal input from frontend to the runner."""
        if not await _ensure_frontend_workspace_access(
            sio, sid, data.get("workspace_id")
        ):
            return

        service = get_runner_service()
        await service.terminal_sessions.forward_terminal_input(
            workspace_id=data["workspace_id"],
            terminal_id=data["terminal_id"],
            data=data["data"],
        )

    @sio.on("frontend:terminal_resize", namespace="/frontend")
    @_frontend_conflict_response(sio, "terminal:error")
    async def on_frontend_terminal_resize(sid: str, data: dict) -> None:
        """Forward terminal resize from frontend to the runner."""
        if not await _ensure_frontend_workspace_access(
            sio, sid, data.get("workspace_id")
        ):
            return

        service = get_runner_service()
        await service.terminal_sessions.forward_terminal_resize(
            workspace_id=data["workspace_id"],
            terminal_id=data["terminal_id"],
            cols=data.get("cols", 80),
            rows=data.get("rows", 24),
        )

    @sio.on("frontend:terminal_close", namespace="/frontend")
    @_frontend_conflict_response(sio, "terminal:error")
    async def on_frontend_terminal_close(sid: str, data: dict) -> None:
        """Forward terminal close from frontend to the runner."""
        if not await _ensure_frontend_workspace_access(
            sio, sid, data.get("workspace_id")
        ):
            return

        service = get_runner_service()
        await service.terminal_sessions.forward_terminal_close(
            workspace_id=data["workspace_id"],
            terminal_id=data["terminal_id"],
        )

    # --- File explorer events from frontend ---

    @sio.on("frontend:files_list", namespace="/frontend")
    @_frontend_conflict_response(
        sio, "files:list_result", entries=[], path="/workspace", request_id=""
    )
    async def on_frontend_files_list(sid: str, data: dict) -> None:
        """Forward file list request from frontend to the runner."""
        if not await _ensure_frontend_workspace_access(
            sio, sid, data.get("workspace_id")
        ):
            return

        service = get_runner_service()
        await service.file_transfer.forward_files_event(
            workspace_id=data["workspace_id"],
            event="files:list",
            data=data,
        )

    @sio.on("frontend:files_find", namespace="/frontend")
    @_frontend_conflict_response(
        sio, "files:find_result", paths=[], truncated=False, query="", request_id=""
    )
    async def on_frontend_files_find(sid: str, data: dict) -> None:
        """Forward workspace file search from frontend to the runner."""
        if not await _ensure_frontend_workspace_access(
            sio, sid, data.get("workspace_id")
        ):
            return

        service = get_runner_service()
        await service.file_transfer.forward_files_event(
            workspace_id=data["workspace_id"],
            event="files:find",
            data=data,
        )
