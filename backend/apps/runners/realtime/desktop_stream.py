"""WebSocket leg of the desktop proxy: the VNC stream through a runner tunnel.

Browser frames are bounded so every relayed ``desktop:proxy_ws_send`` event
fits one Socket.IO frame; a lifecycle hold or a lost viewer lease closes the
tunnel.

Failures are logged with ``secret_safe=True`` (exception types and frames
only): exception text can carry proxied desktop traffic (typed keys, URLs
with tokens).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import uuid
from collections.abc import Awaitable, Callable, Coroutine, Iterable
from dataclasses import dataclass
from typing import Literal, NotRequired, TypeAlias, TypedDict
from urllib.parse import parse_qs

import structlog
from asgiref.sync import sync_to_async
from django.db import DatabaseError
from redis.exceptions import RedisError
from socketio.exceptions import SocketIOError

from apps.runners.domain.json_guards import is_object
from apps.runners.services.composition import get_runner_service
from apps.runners.services.infra.desktop_tunnels import (
    TunnelFrame,
    register_ws_tunnel,
    unregister_ws_tunnel,
)
from common import realtime
from common.exceptions import ServiceError
from common.generated import realtime_runner as runner_events

logger = structlog.get_logger(__name__)

#: Room for the event name and fields around a relayed browser frame.
_FRAME_ENVELOPE_BYTES = 64 * 1024
#: Largest encoded browser frame (base64 or JSON-escaped text) relayed to the
#: runner, so the ``desktop:proxy_ws_send`` event fits one Socket.IO frame.
_MAX_ENCODED_FRAME_BYTES = realtime.SOCKETIO_MAX_FRAME_BYTES - _FRAME_ENVELOPE_BYTES
#: Largest binary browser frame (about 12 MiB); base64 grows it by 4/3.
MAX_BROWSER_FRAME_BYTES = _MAX_ENCODED_FRAME_BYTES * 3 // 4
#: How often an open tunnel re-reads the workspace's lifecycle hold.
_LIFECYCLE_POLL_SECONDS = 0.1
#: Close code: the workspace became unavailable (lifecycle hold, lost lease).
CLOSE_UNAVAILABLE = 4009
#: Failures of a runner emit: Socket.IO, its Redis manager, the network.
_EMIT_ERRORS = (SocketIOError, RedisError, OSError)
#: Failures of a send to a browser that already went away.
_GONE_CLIENT_ERRORS = (OSError, RuntimeError)
#: Failures of a viewer lease renewal that end the tunnel.
_RENEW_ERRORS = (ServiceError, DatabaseError, ValueError, RuntimeError)


class DesktopScope(TypedDict):
    """The ASGI scope fields the desktop proxy reads."""

    type: str
    path: NotRequired[str]
    #: Present in real scopes; never trusted (the cookie follows settings).
    scheme: NotRequired[str]
    method: NotRequired[str]
    query_string: NotRequired[bytes]
    headers: NotRequired[Iterable[tuple[bytes, bytes]]]
    subprotocols: NotRequired[Iterable[str | bytes]]


class ClientMessage(TypedDict):
    """An ASGI WebSocket event from the browser (receive, disconnect)."""

    type: str
    bytes: NotRequired[bytes | None]
    text: NotRequired[str | None]
    code: NotRequired[int]


class WebSocketAccept(TypedDict):
    """Accept the browser's WebSocket, optionally with a subprotocol."""

    type: Literal["websocket.accept"]
    subprotocol: NotRequired[str]


class WebSocketClose(TypedDict):
    """Close the browser's WebSocket."""

    type: Literal["websocket.close"]
    code: int


class WebSocketFrame(TypedDict):
    """A desktop frame for the browser (binary or text)."""

    type: Literal["websocket.send"]
    bytes: NotRequired[bytes]
    text: NotRequired[str]


class ResponseStart(TypedDict):
    """Start an HTTP response."""

    type: Literal["http.response.start"]
    status: int
    headers: list[list[bytes]]


class ResponseBody(TypedDict):
    """The body of an HTTP response."""

    type: Literal["http.response.body"]
    body: bytes


#: An ASGI event the desktop proxy sends.
ServerEvent: TypeAlias = (
    WebSocketAccept | WebSocketClose | WebSocketFrame | ResponseStart | ResponseBody
)
Receive = Callable[[], Awaitable[ClientMessage]]
Send = Callable[[ServerEvent], Awaitable[None]]


class ViewerAssociation(TypedDict):
    """The manual viewer (browser tab) a desktop connection renews for."""

    viewer_client_id: str
    intent_revision: int


@dataclass(frozen=True)
class DesktopTunnel:
    """The runner side of one desktop WebSocket and whom it serves.

    ``workspace_id`` enables the lifecycle gate; ``user_id`` and a viewer
    association in ``query_string`` enable lease renewal.
    """

    tunnel_id: str
    runner_sid: str
    queue: asyncio.Queue[TunnelFrame]
    workspace_id: str | None = None
    query_string: str = ""
    user_id: str | None = None


@dataclass(frozen=True)
class DesktopTarget:
    """A connected runner serving an authorized viewer's desktop."""

    workspace_id: str
    runner_sid: str
    runner_id: str
    query_string: str
    user_id: str | None = None


def viewer_query(query_string: str | bytes) -> ViewerAssociation | None:
    """Extract a validated manual-viewer association; observers have none."""
    query = parse_qs(
        query_string.decode() if isinstance(query_string, bytes) else query_string
    )
    try:
        client = str(uuid.UUID(query["viewer_client_id"][0]))
        revision = int(query["intent_revision"][0])
    except (KeyError, ValueError, IndexError):
        return None
    if revision < 1:
        return None
    return {"viewer_client_id": client, "intent_revision": revision}


@sync_to_async
def desktop_workspace_available(workspace_id: str) -> bool:
    """Check the shared lifecycle gate without changing desktop authorization."""
    return get_runner_service().ownership.is_workspace_available(
        uuid.UUID(workspace_id)
    )


async def reject(
    scope: DesktopScope, send: Send, *, close_code: int, status: int, body: bytes
) -> None:
    """Refuse a request: close a WebSocket, answer HTTP with a plain status."""
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": close_code})
        return
    await send({"type": "http.response.start", "status": status, "headers": []})
    await send({"type": "http.response.body", "body": body})


async def reject_unavailable_desktop(scope: DesktopScope, send: Send) -> None:
    """Reject live desktop traffic while a lifecycle hold owns the workspace."""
    await reject(
        scope,
        send,
        close_code=CLOSE_UNAVAILABLE,
        status=409,
        body=b"Workspace unavailable",
    )


async def _close_quietly(send: Send, code: int) -> None:
    """Close the browser's WebSocket; a browser that already left needs none."""
    with contextlib.suppress(*_GONE_CLIENT_ERRORS):
        await send({"type": "websocket.close", "code": code})


async def _open_tunnel(
    scope: DesktopScope, send: Send, target: DesktopTarget, tunnel_id: str
) -> bool:
    """Ask the runner to open the tunnel and accept the browser's WebSocket.

    A runner of another API process would send its frames there: the browser is
    closed like after a lost runner connection and connects again.
    """
    if not realtime.holds_runner(target.runner_sid):
        await send({"type": "websocket.close", "code": 1011})
        return False
    # Negotiate the subprotocol: KasmVNC uses "binary".
    subprotocols = scope.get("subprotocols", [])
    request: runner_events.DesktopProxyWsOpen = {
        "workspace_id": target.workspace_id,
        "tunnel_id": tunnel_id,
        "subprotocols": [
            p.decode() if isinstance(p, bytes) else p for p in subprotocols
        ],
    }
    response = await realtime.get_sio_server().call(
        runner_events.DESKTOP_PROXY_WS_OPEN, request, to=target.runner_sid, timeout=15
    )
    if not is_object(response) or response.get("ok") is not True:
        await send({"type": "websocket.close", "code": 1011})
        return False
    accept: WebSocketAccept = {"type": "websocket.accept"}
    chosen = response.get("subprotocol")
    if isinstance(chosen, str) and chosen:
        accept["subprotocol"] = chosen
    await send(accept)
    return True


async def proxy_websocket(
    scope: DesktopScope, receive: Receive, send: Send, target: DesktopTarget
) -> None:
    """Reverse-proxy WebSocket connections to KasmVNC through the runner."""
    if not await desktop_workspace_available(target.workspace_id):
        await reject_unavailable_desktop(scope, send)
        return
    tunnel_id = uuid.uuid4().hex
    queue = register_ws_tunnel(
        tunnel_id, target.workspace_id, target.runner_id, runner_sid=target.runner_sid
    )
    loop_owns_cleanup = False
    try:
        if not await _open_tunnel(scope, send, target, tunnel_id):
            return
        loop_owns_cleanup = True
        await ws_proxy_loop(
            receive,
            send,
            DesktopTunnel(
                tunnel_id=tunnel_id,
                runner_sid=target.runner_sid,
                queue=queue,
                workspace_id=target.workspace_id,
                query_string=target.query_string,
                user_id=target.user_id,
            ),
        )
    except (*_EMIT_ERRORS, RuntimeError, ValueError):
        logger.warning(
            "desktop_websocket_proxy_failed", exc_info=True, secret_safe=True
        )
        await _close_quietly(send, 1011)
    finally:
        unregister_ws_tunnel(tunnel_id)
        if not loop_owns_cleanup:
            # A timed-out open may still complete on the runner. Retire its ID
            # even if no ACK arrived or the browser vanished before accept.
            cleanup_task = asyncio.create_task(
                retire_runner_tunnel(target.runner_sid, tunnel_id)
            )
            await asyncio.shield(cleanup_task)


async def retire_runner_tunnel(runner_sid: str, tunnel_id: str) -> None:
    """Retire a runner tunnel; a failed emit is logged without its text."""
    close: runner_events.DesktopProxyWsClose = {"tunnel_id": tunnel_id}
    try:
        await realtime.get_sio_server().emit(
            runner_events.DESKTOP_PROXY_WS_CLOSE, close, to=runner_sid
        )
    except (*_EMIT_ERRORS, RuntimeError):
        logger.warning("desktop_tunnel_close_failed", exc_info=True, secret_safe=True)


def browser_frame_fits(message: ClientMessage) -> bool:
    """Whether a browser frame fits one Socket.IO frame once encoded."""
    data = message.get("bytes")
    if data:
        return len(data) <= MAX_BROWSER_FRAME_BYTES
    text = message.get("text") or ""
    # JSON escaping grows one character to at most 12 bytes.
    if 12 * len(text) <= _MAX_ENCODED_FRAME_BYTES:
        return True
    return len(json.dumps(text)) <= _MAX_ENCODED_FRAME_BYTES


def sanitize_websocket_close_code(value: object) -> int:
    """Return a close code that is valid to send in an ASGI WebSocket frame."""
    if not isinstance(value, (int, str)):
        return 1011
    try:
        code = int(value)
    except ValueError:
        return 1011
    if code < 1000 or code >= 5000 or code in {1004, 1005, 1006, 1015}:
        return 1011
    return code


def _runner_frame(
    tunnel_id: str, message: ClientMessage
) -> runner_events.DesktopProxyWsSend | None:
    """Return the runner event that relays a browser frame (none if empty)."""
    data = message.get("bytes")
    if data:
        return {
            "tunnel_id": tunnel_id,
            "data": base64.b64encode(data).decode("ascii"),
            "encoding": "base64",
        }
    text = message.get("text")
    if text:
        return {"tunnel_id": tunnel_id, "text": text}
    return None


def _client_event(frame: TunnelFrame) -> WebSocketFrame | WebSocketClose:
    """Return the browser event of a frame the runner relayed."""
    if frame["type"] == "binary":
        return {"type": "websocket.send", "bytes": frame["data"]}
    if frame["type"] == "text":
        return {"type": "websocket.send", "text": frame["data"]}
    return {
        "type": "websocket.close",
        "code": sanitize_websocket_close_code(frame.get("code", 1000)),
    }


class _ProxyLoop:
    """Both directions of one tunnel plus its lifecycle gate and lease renewal."""

    def __init__(self, receive: Receive, send: Send, tunnel: DesktopTunnel) -> None:
        self.receive = receive
        self.send = send
        self.tunnel = tunnel
        self._runner_close: asyncio.Task[None] | None = None
        self._client_closed = False

    async def close_runner_tunnel(self) -> None:
        """Retire the runner tunnel once, shielded from either side's cancel."""
        if self._runner_close is None:
            self._runner_close = asyncio.create_task(
                retire_runner_tunnel(self.tunnel.runner_sid, self.tunnel.tunnel_id)
            )
        await asyncio.shield(self._runner_close)

    async def close_client(self, code: int = CLOSE_UNAVAILABLE) -> None:
        """Close the browser once (4009: the workspace became unavailable)."""
        if not self._client_closed:
            self._client_closed = True
            await self.send({"type": "websocket.close", "code": code})

    async def _relay_browser_frame(self, message: ClientMessage) -> bool:
        """Relay one browser frame; False once the tunnel must end."""
        workspace_id = self.tunnel.workspace_id
        if workspace_id is not None and not await desktop_workspace_available(
            workspace_id
        ):
            await self.close_client()
            return False
        if not browser_frame_fits(message):
            logger.warning("desktop_websocket_frame_too_large")
            await self.close_client(1009)
            return False
        frame = _runner_frame(self.tunnel.tunnel_id, message)
        if frame is not None:
            await realtime.get_sio_server().emit(
                runner_events.DESKTOP_PROXY_WS_SEND, frame, to=self.tunnel.runner_sid
            )
        return True

    async def client_to_upstream(self) -> None:
        """Forward messages from the browser to KasmVNC."""
        while True:
            message = await self.receive()
            kind = message.get("type", "")
            if kind == "websocket.receive":
                if not await self._relay_browser_frame(message):
                    return
            elif kind == "websocket.disconnect":
                await self.close_runner_tunnel()
                return

    async def upstream_to_client(self) -> None:
        """Forward messages from KasmVNC to the browser until one side ends.

        By ASGI an OSError says that the browser has left, which happens with
        every reload and at the end of the server: no failure of the tunnel.
        """
        with contextlib.suppress(OSError):
            while True:
                event = _client_event(await self.tunnel.queue.get())
                if event["type"] == "websocket.close":
                    await self.close_runner_tunnel()
                    await self.send(event)
                    return
                await self.send(event)

    async def monitor_workspace(self, workspace_id: str) -> None:
        """Retire an idle tunnel promptly when Capture acquires the workspace."""
        try:
            # The hold is database state of other processes: poll it.
            while True:
                if not await desktop_workspace_available(workspace_id):
                    break
                await asyncio.sleep(_LIFECYCLE_POLL_SECONDS)
        except DatabaseError:
            # A failed lifecycle check must never leave an input tunnel usable.
            logger.warning("desktop_websocket_lifecycle_check_failed")
        await self.close_client()

    async def renew_viewer(self, workspace_id: str, user_id: str) -> None:
        """Tunnel liveness extends existing ownership, independent of tab visibility."""
        association = viewer_query(self.tunnel.query_string)
        if association is None:
            return
        service = get_runner_service()
        try:
            user, organization_id = await sync_to_async(
                service.workspace_access.resolve_desktop_viewer
            )(user_id, workspace_id)
            while True:
                await service.desktop_sessions.renew_desktop(
                    uuid.UUID(workspace_id),
                    user=user,
                    organization_id=organization_id,
                    viewer_client_id=uuid.UUID(association["viewer_client_id"]),
                    intent_revision=association["intent_revision"],
                )
                await asyncio.sleep(45)
        except _RENEW_ERRORS:
            # Failure closes only this tunnel; never acquire or release here.
            await self.close_client()

    def tasks(self) -> list[asyncio.Task[None]]:
        """Start both directions, the lifecycle gate and the lease renewal."""
        jobs: list[Coroutine[object, object, None]] = [
            self.client_to_upstream(),
            self.upstream_to_client(),
        ]
        workspace_id, user_id = self.tunnel.workspace_id, self.tunnel.user_id
        if workspace_id is not None:
            jobs.append(self.monitor_workspace(workspace_id))
            if user_id and viewer_query(self.tunnel.query_string) is not None:
                jobs.append(self.renew_viewer(workspace_id, user_id))
        return [asyncio.create_task(job) for job in jobs]

    async def cleanup(self, tasks: list[asyncio.Task[None]]) -> None:
        """Stop every task, report failures without text, retire the runner side."""
        for task in tasks:
            if not task.done():
                task.cancel()
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        for outcome in outcomes:
            if isinstance(outcome, Exception):
                logger.warning(
                    "desktop_websocket_proxy_task_failed",
                    exc_info=outcome,
                    secret_safe=True,
                )
        # A forwarding task may have failed before initiating the close.
        await self.close_runner_tunnel()


async def ws_proxy_loop(receive: Receive, send: Send, tunnel: DesktopTunnel) -> None:
    """Bidirectional proxy between client ASGI WebSocket and the runner tunnel."""
    loop = _ProxyLoop(receive, send, tunnel)
    tasks = loop.tasks()
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        cleanup_task = asyncio.create_task(loop.cleanup(tasks))
        try:
            await asyncio.shield(cleanup_task)
        except asyncio.CancelledError:
            # Preserve cleanup if this proxy task is cancelled during teardown.
            # A second cancellation must not cancel the close emit either.
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(cleanup_task)
            raise
