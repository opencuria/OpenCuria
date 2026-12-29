"""ASGI routing of the backend process, served by ``config.asgi``.

Combines Django HTTP, Socket.IO for runners and frontend clients, desktop
WebSocket streams, streamed workspace file transfers, the gateway from
published apps to the processes of their workspace, the public MCP endpoint
and, chosen by host before any path, web previews. Importing this module
needs a configured Django (``config.asgi`` sets it up first).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from typing import cast

import structlog
from asgiref.typing import (
    ASGIReceiveCallable,
    ASGISendCallable,
    ASGISendEvent,
    Scope,
    WWWScope,
)
from django.core.asgi import get_asgi_application

from apps.gateway.proxy import (
    DATABASE_AWAY_ERROR,
    SERVER_RESTARTING_ERROR,
    ASGISend,
    send_error,
)
from apps.mcp_app.http import MCP_PATHS, PublicMcpEndpoint
from apps.mobile_apps.gateway_protocol import GATEWAY_PREFIX
from apps.mobile_apps.realtime.gateway import app_backend_gateway
from apps.previews.realtime.ingress import is_preview_request, preview_ingress
from apps.runners.realtime.desktop_proxy import desktop_proxy_app
from apps.runners.realtime.frontend_socket import register_frontend_handlers
from apps.runners.realtime.sio_server import create_sio_app
from apps.runners.services import reply_routing
from apps.workspace_files.realtime.file_links import PREFIX as FILES_PREFIX
from apps.workspace_files.realtime.file_links import workspace_files_app
from common import realtime
from common.database_outages import DATABASE_AWAY
from common.server_end import EndingEventStreams, announce_end, server_end
from common.wake_signals import wake_signals

log = structlog.get_logger(__name__)

#: An ASGI application; the mounted apps type scope and messages differently
#: (asgiref TypedDicts, Django's and Socket.IO's dicts).
ASGIApp = Callable[..., Awaitable[None]]

django_asgi: ASGIApp = get_asgi_application()
preview_asgi: ASGIApp = EndingEventStreams(preview_ingress)
sio_asgi = create_sio_app(register_frontend_handlers)
public_mcp = PublicMcpEndpoint()

#: Path prefixes of the apps besides Django, which serves everything else.
ROUTES: tuple[tuple[tuple[str, ...], ASGIApp], ...] = (
    (("/ws/desktop/",), desktop_proxy_app),
    ((f"{GATEWAY_PREFIX}/",), EndingEventStreams(app_backend_gateway)),
    ((FILES_PREFIX,), workspace_files_app),
    (("/ws/runner", "/ws/frontend", "/socket.io"), sio_asgi),
)


async def _lifespan(receive: ASGIReceiveCallable, send: ASGISendCallable) -> None:
    """Start and stop the transport infrastructure this process owns."""
    async with AsyncExitStack() as serving:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                try:
                    await reply_routing.start_runner_reply_relay()
                except Exception as exc:
                    # Reported to the server, which refuses to start.
                    log.exception("lifespan_startup_failed", secret_safe=True)
                    await reply_routing.stop_runner_reply_relay()
                    await send({"type": "lifespan.startup.failed", "message": str(exc)})
                    return
                await serving.enter_async_context(public_mcp.running())
                serving.callback(announce_end(realtime.tell_frontends_of_end))
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await serving.aclose()
                await reply_routing.stop_runner_reply_relay()
                await wake_signals().close()
                await send({"type": "lifespan.shutdown.complete"})
                return


def _app_of(scope: WWWScope) -> ASGIApp:
    """Return the app that serves a request or connection."""
    # A preview host is the workspace app's: no OpenCuria path exists there.
    if is_preview_request(dict(scope)):
        return preview_asgi
    path = scope["path"]
    if path in MCP_PATHS:
        return public_mcp
    return next(
        (app for prefixes, app in ROUTES if path.startswith(prefixes)), django_asgi
    )


async def application(
    scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
) -> None:
    """Route API traffic; only transport infrastructure shares this lifetime.

    Without the database every app answers 503, as the REST API does: clients try
    again. So they do with a request that takes longer than the end of the server.
    Once an answer has begun, only the server can break it off.
    """
    if scope["type"] == "lifespan":
        await _lifespan(receive, send)
        return
    has_begun = False

    async def answer(message: ASGISendEvent) -> None:
        nonlocal has_begun
        has_begun = True
        await send(message)

    try:
        await _app_of(scope)(scope, receive, answer)
    except DATABASE_AWAY:
        if has_begun:
            raise
        log.exception("request_database_away", secret_safe=True)
        await send_error(dict(scope), cast("ASGISend", send), DATABASE_AWAY_ERROR)
    except asyncio.CancelledError:
        if server_end.has_begun and scope["type"] == "http" and not has_begun:
            log.warning("request_cut_off_by_the_end", secret_safe=True)
            await send_error(
                dict(scope), cast("ASGISend", send), SERVER_RESTARTING_ERROR
            )
        raise
