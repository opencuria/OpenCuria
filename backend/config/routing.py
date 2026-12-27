"""ASGI routing of the backend process, served by ``config.asgi``.

Combines Django HTTP, Socket.IO for runners and frontend clients, desktop
WebSocket streams, streamed workspace file transfers, the gateway from
published apps to the processes of their workspace, the public MCP endpoint
and, chosen by host before any path, web previews. Importing this module
needs a configured Django (``config.asgi`` sets it up first).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack

import structlog
from asgiref.typing import ASGIReceiveCallable, ASGISendCallable, Scope
from django.core.asgi import get_asgi_application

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
from common.server_end import EndingEventStreams, announce_end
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


async def application(
    scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
) -> None:
    """Route API traffic; only transport infrastructure shares this lifetime."""
    if scope["type"] == "lifespan":
        await _lifespan(receive, send)
        return
    # A preview host is the workspace app's: no OpenCuria path exists there.
    if is_preview_request(dict(scope)):
        await preview_asgi(scope, receive, send)
        return
    path = scope["path"]
    if path in MCP_PATHS:
        await public_mcp(scope, receive, send)
        return
    route = next(
        (app for prefixes, app in ROUTES if path.startswith(prefixes)), django_asgi
    )
    await route(scope, receive, send)
