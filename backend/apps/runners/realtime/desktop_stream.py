"""WebSocket leg of the desktop proxy: the VNC stream through a runner tunnel.

Browser frames are bounded so every relayed ``desktop:proxy_ws_send`` event
fits one Socket.IO frame; a lifecycle hold or a lost viewer lease closes the
tunnel.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import uuid
from urllib.parse import parse_qs

from asgiref.sync import sync_to_async
from socketio.exceptions import TimeoutError as SocketIOTimeoutError

from apps.runners.services.composition import get_runner_service
from apps.runners.services.infra.desktop_tunnels import (
    register_ws_tunnel,
    unregister_ws_tunnel,
)
from common import realtime

logger = logging.getLogger(__name__)

#: Room for the event name and fields around a relayed browser frame.
_FRAME_ENVELOPE_BYTES = 64 * 1024
#: Largest encoded browser frame (base64 or JSON-escaped text) relayed to the
#: runner, so the ``desktop:proxy_ws_send`` event fits one Socket.IO frame.
_MAX_ENCODED_FRAME_BYTES = realtime.SOCKETIO_MAX_FRAME_BYTES - _FRAME_ENVELOPE_BYTES
#: Largest binary browser frame (about 12 MiB); base64 grows it by 4/3.
MAX_BROWSER_FRAME_BYTES = _MAX_ENCODED_FRAME_BYTES * 3 // 4


def viewer_query(query_string: str | bytes) -> dict:
    """Extract a validated manual-viewer association; observers have none."""
    query = parse_qs(
        query_string.decode() if isinstance(query_string, bytes) else query_string
    )
    try:
        client = str(uuid.UUID(query["viewer_client_id"][0]))
        revision = int(query["intent_revision"][0])
        if revision < 1:
            return {}
        return {"viewer_client_id": client, "intent_revision": revision}
    except (KeyError, ValueError, TypeError, IndexError):
        return {}


@sync_to_async
def desktop_workspace_available(workspace_id: str) -> bool:
    """Check the shared lifecycle gate without changing desktop authorization."""
    return get_runner_service().ownership.is_workspace_available(
        uuid.UUID(workspace_id)
    )


async def reject_unavailable_desktop(scope, send) -> None:
    """Reject live desktop traffic while a lifecycle hold owns the workspace."""
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 4009})
    else:
        await send({"type": "http.response.start", "status": 409, "headers": []})
        await send({"type": "http.response.body", "body": b"Workspace unavailable"})


async def proxy_websocket(
    scope,
    receive,
    send,
    workspace_id,
    runner_sid,
    runner_id,
    query_string,
    user_id=None,
) -> None:
    """Reverse-proxy WebSocket connections to KasmVNC through the runner."""
    if not await desktop_workspace_available(workspace_id):
        await reject_unavailable_desktop(scope, send)
        return

    # Negotiate subprotocol — KasmVNC uses "binary"
    client_protocols = [
        p.decode() if isinstance(p, bytes) else p for p in scope.get("subprotocols", [])
    ]
    tunnel_id = uuid.uuid4().hex
    queue = register_ws_tunnel(
        tunnel_id, workspace_id, runner_id, runner_sid=runner_sid
    )
    loop_owns_cleanup = False

    try:
        response = await realtime.get_sio_server().call(
            "desktop:proxy_ws_open",
            {
                "workspace_id": workspace_id,
                "tunnel_id": tunnel_id,
                "subprotocols": client_protocols,
            },
            to=runner_sid,
            timeout=15,
        )

        if not isinstance(response, dict) or response.get("ok") is not True:
            await send({"type": "websocket.close", "code": 1011})
            return

        accept_msg = {"type": "websocket.accept"}
        chosen_protocol = response.get("subprotocol")
        if chosen_protocol:
            accept_msg["subprotocol"] = chosen_protocol
        await send(accept_msg)
        loop_owns_cleanup = True
        await ws_proxy_loop(
            receive,
            send,
            tunnel_id=tunnel_id,
            runner_sid=runner_sid,
            queue=queue,
            workspace_id=workspace_id,
            query_string=query_string,
            user_id=user_id,
        )
    except SocketIOTimeoutError:
        logger.error("Desktop WebSocket proxy via runner timed out")
        try:
            await send({"type": "websocket.close", "code": 1011})
        except Exception:
            pass
    except Exception:
        # Do not include upstream exception text or tracebacks: they can contain
        # request details from the proxied desktop session.
        logger.error("Desktop WebSocket proxy unexpected error")
        try:
            await send({"type": "websocket.close", "code": 1011})
        except Exception:
            pass
    finally:
        unregister_ws_tunnel(tunnel_id)
        if not loop_owns_cleanup:
            # A timed-out open may still complete on the runner. Retire its ID
            # even if no ACK arrived or the browser vanished before accept.
            cleanup_task = asyncio.create_task(
                retire_runner_tunnel(runner_sid, tunnel_id)
            )
            await asyncio.shield(cleanup_task)


async def retire_runner_tunnel(runner_sid: str, tunnel_id: str) -> None:
    """Retire a runner tunnel without exposing upstream request details."""
    try:
        await realtime.get_sio_server().emit(
            "desktop:proxy_ws_close",
            {"tunnel_id": tunnel_id},
            to=runner_sid,
        )
    except Exception:
        logger.error("Desktop WebSocket runner tunnel close failed")


def browser_frame_fits(message: dict) -> bool:
    """Whether a browser frame fits one Socket.IO frame once encoded."""
    if message.get("bytes"):
        return len(message["bytes"]) <= MAX_BROWSER_FRAME_BYTES
    text = message.get("text") or ""
    # JSON escaping grows one character to at most 12 bytes.
    if 12 * len(text) <= _MAX_ENCODED_FRAME_BYTES:
        return True
    return len(json.dumps(text)) <= _MAX_ENCODED_FRAME_BYTES


def sanitize_websocket_close_code(value) -> int:
    """Return a close code that is valid to send in an ASGI WebSocket frame."""
    try:
        code = int(value)
    except (OverflowError, TypeError, ValueError):
        return 1011
    if code < 1000 or code >= 5000 or code in {1004, 1005, 1006, 1015}:
        return 1011
    return code


async def ws_proxy_loop(
    receive,
    send,
    *,
    tunnel_id,
    runner_sid,
    queue,
    workspace_id=None,
    query_string="",
    user_id=None,
) -> None:
    """Bidirectional proxy between client ASGI WebSocket and the runner tunnel."""
    runner_close_task: asyncio.Task | None = None
    client_close_sent = False

    async def close_runner_tunnel() -> None:
        nonlocal runner_close_task
        if runner_close_task is None:
            runner_close_task = asyncio.create_task(
                retire_runner_tunnel(runner_sid, tunnel_id)
            )
        # Shield the close emit from cancellation of either forwarding task.
        await asyncio.shield(runner_close_task)

    async def close_client(code: int = 4009) -> None:
        """Close the browser once; 4009 means the workspace became unavailable."""
        nonlocal client_close_sent
        if not client_close_sent:
            client_close_sent = True
            await send({"type": "websocket.close", "code": code})

    async def client_to_upstream() -> None:
        """Forward messages from the browser to KasmVNC."""
        try:
            while True:
                message = await receive()
                msg_type = message.get("type", "")

                if msg_type == "websocket.receive":
                    if (
                        workspace_id is not None
                        and not await desktop_workspace_available(workspace_id)
                    ):
                        await close_client()
                        return
                    if not browser_frame_fits(message):
                        logger.warning(
                            "Desktop WebSocket frame exceeds the relay limit"
                        )
                        await close_client(1009)
                        return
                    if message.get("bytes"):
                        await realtime.get_sio_server().emit(
                            "desktop:proxy_ws_send",
                            {
                                "tunnel_id": tunnel_id,
                                "data": base64.b64encode(message["bytes"]).decode(
                                    "ascii"
                                ),
                                "encoding": "base64",
                            },
                            to=runner_sid,
                        )
                    elif message.get("text"):
                        await realtime.get_sio_server().emit(
                            "desktop:proxy_ws_send",
                            {
                                "tunnel_id": tunnel_id,
                                "text": message["text"],
                            },
                            to=runner_sid,
                        )
                elif msg_type == "websocket.disconnect":
                    await close_runner_tunnel()
                    return
        except Exception:
            logger.error("Desktop WebSocket client-to-runner proxy failed")

    async def upstream_to_client() -> None:
        """Forward messages from KasmVNC to the browser."""
        try:
            while True:
                msg = await queue.get()
                if msg["type"] == "binary":
                    await send(
                        {
                            "type": "websocket.send",
                            "bytes": msg["data"],
                        }
                    )
                elif msg["type"] == "text":
                    await send(
                        {
                            "type": "websocket.send",
                            "text": msg["data"],
                        }
                    )
                elif msg["type"] == "close":
                    try:
                        await close_runner_tunnel()
                    except Exception:
                        logger.error("Desktop WebSocket runner tunnel close failed")
                    code = sanitize_websocket_close_code(msg.get("code", 1000))
                    await send({"type": "websocket.close", "code": code})
                    break
        except Exception:
            logger.error("Desktop WebSocket runner-to-client proxy failed")

    async def monitor_workspace() -> None:
        """Retire an idle tunnel promptly when Capture acquires the workspace."""
        try:
            while await desktop_workspace_available(workspace_id):
                await asyncio.sleep(0.1)
        except Exception:
            # A failed lifecycle check must never leave an input tunnel usable.
            logger.error("Desktop WebSocket lifecycle check failed")
        await close_client()

    async def renew_viewer() -> None:
        """Tunnel liveness extends existing ownership, independent of tab visibility."""
        association = viewer_query(query_string)
        if not association or not user_id:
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
        except asyncio.CancelledError:
            raise
        except Exception:
            # Failure closes only this tunnel; never acquire or release here.
            await close_client()

    # Run both directions concurrently and always await/cancel the other side.
    tasks = [
        asyncio.create_task(client_to_upstream()),
        asyncio.create_task(upstream_to_client()),
    ]
    if workspace_id is not None:
        tasks.append(asyncio.create_task(monitor_workspace()))

    if user_id and viewer_query(query_string):
        tasks.append(asyncio.create_task(renew_viewer()))

    async def cleanup() -> None:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # A forwarding task may have failed before initiating the close.
        await close_runner_tunnel()

    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        cleanup_task = asyncio.create_task(cleanup())
        try:
            await asyncio.shield(cleanup_task)
        except asyncio.CancelledError:
            # Preserve cleanup if this proxy task is cancelled during teardown.
            try:
                await asyncio.shield(cleanup_task)
            except asyncio.CancelledError:
                # A second cancellation must not cancel the close emit either.
                pass
            raise
