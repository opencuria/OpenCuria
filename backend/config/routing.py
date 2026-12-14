"""ASGI routing of the backend process, served by ``config.asgi``.

Combines Django HTTP, Socket.IO for runners and frontend clients, desktop
WebSocket streams, streamed workspace file transfers, the gateway from
published apps to the processes of their workspace and, chosen by host
before any path, web previews. Importing this module needs a configured
Django (``config.asgi`` sets it up first).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import structlog
from asgiref.typing import ASGIReceiveCallable, ASGISendCallable, Scope
from django.core.asgi import get_asgi_application

from apps.mobile_apps.gateway_protocol import GATEWAY_PREFIX
from apps.mobile_apps.realtime.gateway import app_backend_gateway
from apps.previews.realtime.ingress import is_preview_request, preview_ingress
from apps.runners.realtime.desktop_proxy import desktop_proxy_app
from apps.runners.realtime.frontend_socket import register_frontend_handlers
from apps.runners.realtime.sio_server import create_sio_app
from apps.runners.services import reply_routing
from apps.workspace_files.realtime.file_links import PREFIX as FILES_PREFIX
from apps.workspace_files.realtime.file_links import workspace_files_app

log = structlog.get_logger(__name__)

#: An ASGI application; the mounted apps type scope and messages differently
#: (asgiref TypedDicts, Django's and Socket.IO's dicts).
ASGIApp = Callable[..., Awaitable[None]]

django_asgi: ASGIApp = get_asgi_application()
preview_asgi: ASGIApp = preview_ingress
sio_asgi = create_sio_app(register_frontend_handlers)

#: Path prefixes of the apps besides Django, which serves everything else.
ROUTES: tuple[tuple[tuple[str, ...], ASGIApp], ...] = (
    (("/ws/desktop/",), desktop_proxy_app),
    ((f"{GATEWAY_PREFIX}/",), app_backend_gateway),
    ((FILES_PREFIX,), workspace_files_app),
    (("/ws/runner", "/ws/frontend", "/socket.io"), sio_asgi),
)


async def _lifespan(receive: ASGIReceiveCallable, send: ASGISendCallable) -> None:
    """Start and stop the transport infrastructure this process owns."""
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
            await send({"type": "lifespan.startup.complete"})
        elif message["type"] == "lifespan.shutdown":
            await reply_routing.stop_runner_reply_relay()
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
    route = next(
        (app for prefixes, app in ROUTES if path.startswith(prefixes)), django_asgi
    )
    await route(scope, receive, send)
