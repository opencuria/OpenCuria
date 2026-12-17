"""Socket.IO handlers of the ``/frontend`` namespace (browser and mobile clients).

Every client event comes from the catalogue in ``contracts/realtime``: a
handler runs only with a payload that conforms to the event's contract
(``parse_payload``), and every workspace-scoped event re-checks workspace
access before it reaches the runner services.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import socketio
import structlog
from asgiref.sync import sync_to_async

from apps.accounts import auth_backends
from apps.accounts.services.sessions import session_ref
from apps.runners.services.composition import get_runner_service
from common.exceptions import ConflictError
from common.generated import realtime_frontend as protocol
from common.realtime import (
    drop_frontend,
    register_frontend,
    shared_workspace_room,
    subscribe_frontend,
    unsubscribe_frontend,
    user_room,
    workspace_room,
)
from common.realtime_contract import parse_payload
from common.session_watch import SESSION_WATCH
from common.workspace_sharing import WorkspaceAccess

P = TypeVar("P")

NAMESPACE = "/frontend"

logger = structlog.get_logger(__name__)

#: Stop watching the login session of a connected client (by Socket.IO sid).
_session_watches: dict[str, Callable[[], None]] = {}

#: A client event handler: socket id and the parsed payload.
Handler = Callable[[str, P], Awaitable[None]]
#: Builds the requester's completion of a refused request.
ConflictReply = Callable[[P, ConflictError], Awaitable[None]]


@sync_to_async
def _frontend_user_access(user_id: int, workspace_id: str) -> WorkspaceAccess | None:
    """Return what a frontend user may do in a workspace (the REST rule)."""
    return get_runner_service().workspace_access.user_access(user_id, workspace_id)


async def _frontend_workspace_access(
    sio: socketio.AsyncServer,
    sid: str,
    workspace_id: str,
) -> WorkspaceAccess | None:
    """Return the access of the connected user if they may use *workspace_id*.

    Workspace events, terminals and files need the ``use`` access; members
    who may only open previews get None like strangers.
    """
    if not workspace_id:
        return None
    session = await sio.get_session(sid, namespace=NAMESPACE)
    user_id = session.get("user_id") if session else None
    if not user_id:
        logger.warning("frontend_event_rejected", reason="no user", sid=sid)
        return None
    access = await _frontend_user_access(int(user_id), workspace_id)
    if access is None or not access.allows(WorkspaceAccess.USE):
        logger.warning(
            "frontend_event_rejected",
            reason="workspace access",
            sid=sid,
            user_id=user_id,
            workspace_id=workspace_id,
        )
        return None
    return access


async def _ensure_frontend_workspace_access(
    sio: socketio.AsyncServer,
    sid: str,
    workspace_id: str,
) -> bool:
    """Validate that the connected frontend user may use *workspace_id*."""
    return await _frontend_workspace_access(sio, sid, workspace_id) is not None


def _events_room(workspace_id: str, access: WorkspaceAccess) -> str:
    """Return the room a client with *access* watches a workspace in."""
    if access == WorkspaceAccess.OWNER:
        return workspace_room(workspace_id)
    return shared_workspace_room(workspace_id)


def _on(
    sio: socketio.AsyncServer,
    event: protocol.ClientEvent[P],
    handle: Handler[P],
    conflict: Callable[[str], ConflictReply[P]] | None = None,
) -> None:
    """Register *handle* for a client event with a conforming payload.

    With *conflict*, a ``ConflictError`` of the service becomes one
    requester-scoped completion event instead of an unanswered request.
    """

    async def receive(sid: str, data: object) -> None:
        payload = parse_payload(event, data)
        if payload is None:
            return
        try:
            await handle(sid, payload)
        except ConflictError as exc:
            if conflict is None:
                raise
            await conflict(sid)(payload, exc)

    sio.on(event, receive, namespace=NAMESPACE)


def _replies(
    sio: socketio.AsyncServer,
) -> tuple[
    Callable[[str], ConflictReply[Any]],
    Callable[[str], ConflictReply[protocol.FilesList]],
    Callable[[str], ConflictReply[protocol.FilesFind]],
]:
    """Return the conflict completions of terminal, list and find requests."""

    def terminal(sid: str) -> ConflictReply[protocol.TerminalClose]:
        async def reply(data: protocol.TerminalClose, exc: ConflictError) -> None:
            payload: protocol.TerminalError = {
                "workspace_id": data["workspace_id"],
                "terminal_id": data["terminal_id"],
                "error": exc.message,
                "code": exc.code,
            }
            await sio.emit(
                protocol.TERMINAL_ERROR, payload, to=sid, namespace=NAMESPACE
            )

        return reply

    def files_list(sid: str) -> ConflictReply[protocol.FilesList]:
        async def reply(data: protocol.FilesList, exc: ConflictError) -> None:
            payload: protocol.FilesListResult = {
                "workspace_id": data["workspace_id"],
                "request_id": data["request_id"],
                "path": data.get("path", "/workspace"),
                "entries": [],
                "error": exc.message,
                "code": exc.code,
            }
            await sio.emit(
                protocol.FILES_LIST_RESULT, payload, to=sid, namespace=NAMESPACE
            )

        return reply

    def files_find(sid: str) -> ConflictReply[protocol.FilesFind]:
        async def reply(data: protocol.FilesFind, exc: ConflictError) -> None:
            payload: protocol.FilesFindResult = {
                "workspace_id": data["workspace_id"],
                "request_id": data["request_id"],
                "query": data["query"],
                "paths": [],
                "truncated": False,
                "error": exc.message,
                "code": exc.code,
            }
            await sio.emit(
                protocol.FILES_FIND_RESULT, payload, to=sid, namespace=NAMESPACE
            )

        return reply

    return terminal, files_list, files_find


def register_frontend_handlers(sio: socketio.AsyncServer) -> None:
    """Register Socket.IO event handlers for the /frontend namespace."""
    sio.on("connect", _connect_handler(sio), namespace=NAMESPACE)
    sio.on("disconnect", _disconnect, namespace=NAMESPACE)
    terminal, files_list, files_find = _replies(sio)
    _on(sio, protocol.FRONTEND_SUBSCRIBE_WORKSPACE, _subscribe_handler(sio))
    _on(sio, protocol.FRONTEND_UNSUBSCRIBE_WORKSPACE, _unsubscribe_handler(sio))
    _on(sio, protocol.FRONTEND_TERMINAL_INPUT, _terminal_input(sio), terminal)
    _on(sio, protocol.FRONTEND_TERMINAL_RESIZE, _terminal_resize(sio), terminal)
    _on(sio, protocol.FRONTEND_TERMINAL_CLOSE, _terminal_close(sio), terminal)
    _on(sio, protocol.FRONTEND_FILES_LIST, _files_list(sio), files_list)
    _on(sio, protocol.FRONTEND_FILES_FIND, _files_find(sio), files_find)


# --- Connection -------------------------------------------------------------


def _connect_handler(
    sio: socketio.AsyncServer,
) -> Callable[[str, dict[str, Any], dict[str, Any] | None], Awaitable[None]]:
    """Return the handler that authenticates a frontend connection."""

    async def frontend_connect(
        sid: str, _environ: dict[str, Any], auth: dict[str, Any] | None = None
    ) -> None:
        """Authenticate a client by the JWT in its ``auth.token``.

        The connection ends with the token's login session.
        """
        token = auth.get("token") if isinstance(auth, dict) else None
        if not token:
            logger.warning("frontend_connection_rejected", reason="no token", sid=sid)
            raise ConnectionRefusedError("Authentication required")
        try:
            backend = auth_backends.get_auth_backend()
            authentication = await sync_to_async(backend.validate_access_token)(token)
            user = authentication.user
            await sio.save_session(
                sid, {"user_id": str(user.id), "email": user.email}, namespace=NAMESPACE
            )
            register_frontend(sid, str(user.id))
            # Owner-scoped events (e.g. a workspace created on another device)
            # reach the user without a workspace subscription.
            await sio.enter_room(sid, user_room(str(user.id)), namespace=NAMESPACE)
            _session_watches[sid] = SESSION_WATCH.watch(
                session_ref(authentication.session_id),
                lambda: sio.disconnect(sid, namespace=NAMESPACE),
            )
            logger.info("frontend_connected", sid=sid, user_id=str(user.id))
        except Exception as exc:
            logger.warning(
                "frontend_connection_rejected",
                reason="token",
                sid=sid,
                error_type=type(exc).__name__,
            )
            raise ConnectionRefusedError("Invalid or expired token") from exc

    return frontend_connect


async def _disconnect(sid: str) -> None:
    """Clean up subscriptions and terminals when a frontend disconnects."""
    unwatch = _session_watches.pop(sid, None)
    if unwatch is not None:
        unwatch()
    drop_frontend(sid)
    try:
        await get_runner_service().terminal_sessions.release_frontend_terminals(sid)
    except Exception:
        logger.exception("frontend_terminal_release_failed", sid=sid, secret_safe=True)
    logger.info("frontend_disconnected", sid=sid)


# --- Workspace rooms --------------------------------------------------------


def _subscribe_handler(
    sio: socketio.AsyncServer,
) -> Handler[protocol.WorkspaceSubscription]:
    """Return the handler that joins a client to a workspace's event room."""

    async def subscribe(sid: str, data: protocol.WorkspaceSubscription) -> None:
        workspace_id = data["workspace_id"]
        access = await _frontend_workspace_access(sio, sid, workspace_id)
        if access is None:
            return
        await sio.enter_room(
            sid, _events_room(workspace_id, access), namespace=NAMESPACE
        )
        subscribe_frontend(sid, workspace_id)
        logger.debug("frontend_subscribed", sid=sid, workspace_id=workspace_id)

    return subscribe


def _unsubscribe_handler(
    sio: socketio.AsyncServer,
) -> Handler[protocol.WorkspaceSubscription]:
    """Return the handler that removes a client from a workspace's event room."""

    async def unsubscribe(sid: str, data: protocol.WorkspaceSubscription) -> None:
        workspace_id = data["workspace_id"]
        for room in (workspace_room(workspace_id), shared_workspace_room(workspace_id)):
            await sio.leave_room(sid, room, namespace=NAMESPACE)
        unsubscribe_frontend(sid, workspace_id)
        await get_runner_service().terminal_sessions.release_frontend_terminals(
            sid, workspace_id
        )
        logger.debug("frontend_unsubscribed", sid=sid, workspace_id=workspace_id)

    return unsubscribe


# --- Terminals --------------------------------------------------------------


def _terminal_input(sio: socketio.AsyncServer) -> Handler[protocol.TerminalInput]:
    """Return the handler that forwards terminal input to the runner."""

    async def terminal_input(sid: str, data: protocol.TerminalInput) -> None:
        if not await _ensure_frontend_workspace_access(sio, sid, data["workspace_id"]):
            return
        await get_runner_service().terminal_sessions.forward_terminal_input(
            workspace_id=data["workspace_id"],
            terminal_id=data["terminal_id"],
            data=data["data"],
            sid=sid,
        )

    return terminal_input


def _terminal_resize(sio: socketio.AsyncServer) -> Handler[protocol.TerminalResize]:
    """Return the handler that forwards a terminal resize to the runner."""

    async def terminal_resize(sid: str, data: protocol.TerminalResize) -> None:
        if not await _ensure_frontend_workspace_access(sio, sid, data["workspace_id"]):
            return
        await get_runner_service().terminal_sessions.forward_terminal_resize(
            workspace_id=data["workspace_id"],
            terminal_id=data["terminal_id"],
            cols=data.get("cols", 80),
            rows=data.get("rows", 24),
            sid=sid,
        )

    return terminal_resize


def _terminal_close(sio: socketio.AsyncServer) -> Handler[protocol.TerminalClose]:
    """Return the handler that forwards a terminal close to the runner."""

    async def terminal_close(sid: str, data: protocol.TerminalClose) -> None:
        if not await _ensure_frontend_workspace_access(sio, sid, data["workspace_id"]):
            return
        await get_runner_service().terminal_sessions.forward_terminal_close(
            workspace_id=data["workspace_id"],
            terminal_id=data["terminal_id"],
            sid=sid,
        )

    return terminal_close


# --- File explorer ----------------------------------------------------------


def _files_list(sio: socketio.AsyncServer) -> Handler[protocol.FilesList]:
    """Return the handler that forwards a directory listing request."""

    async def files_list(sid: str, data: protocol.FilesList) -> None:
        if not await _ensure_frontend_workspace_access(sio, sid, data["workspace_id"]):
            return
        await get_runner_service().file_transfer.forward_files_list(
            data["workspace_id"], data
        )

    return files_list


def _files_find(sio: socketio.AsyncServer) -> Handler[protocol.FilesFind]:
    """Return the handler that forwards a workspace file search."""

    async def files_find(sid: str, data: protocol.FilesFind) -> None:
        if not await _ensure_frontend_workspace_access(sio, sid, data["workspace_id"]):
            return
        await get_runner_service().file_transfer.forward_files_find(
            data["workspace_id"], data
        )

    return files_find
