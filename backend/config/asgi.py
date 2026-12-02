"""
ASGI config for opencuria backend.

Combines Django HTTP, Socket.IO for runners and frontend clients,
desktop WebSocket streams, streamed workspace file transfers and the
gateway from published apps to the processes of their workspace.
"""

from __future__ import annotations

import django

from config.settings import select_settings_module

select_settings_module()
django.setup()

from django.core.asgi import get_asgi_application  # noqa: E402 -- after django.setup()

from apps.mobile_apps.gateway_protocol import GATEWAY_PREFIX  # noqa: E402 -- after django.setup()
from apps.mobile_apps.realtime.gateway import app_backend_gateway  # noqa: E402 -- after django.setup()
from apps.runners.realtime.desktop_proxy import desktop_proxy_app  # noqa: E402 -- after django.setup()
from apps.runners.realtime.frontend_socket import register_frontend_handlers  # noqa: E402 -- after django.setup()
from apps.runners.realtime.sio_server import create_sio_app  # noqa: E402 -- after django.setup()
from apps.workspace_files.realtime.file_links import PREFIX as FILES_PREFIX  # noqa: E402 -- after django.setup()
from apps.workspace_files.realtime.file_links import workspace_files_app  # noqa: E402 -- after django.setup()

django_asgi = get_asgi_application()
sio_asgi = create_sio_app(register_frontend_handlers)


async def application(scope, receive, send) -> None:
    """Route API traffic; only transport infrastructure shares this lifetime."""
    if scope["type"] == "lifespan":
        from apps.runners.services.reply_routing import (
            start_runner_reply_relay,
            stop_runner_reply_relay,
        )

        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                try:
                    await start_runner_reply_relay()
                except Exception as exc:
                    await stop_runner_reply_relay()
                    await send({"type": "lifespan.startup.failed", "message": str(exc)})
                    return
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await stop_runner_reply_relay()
                await send({"type": "lifespan.shutdown.complete"})
                return
    path = scope.get("path", "")

    if path.startswith("/ws/desktop/"):
        await desktop_proxy_app(scope, receive, send)
    elif path.startswith(f"{GATEWAY_PREFIX}/"):
        await app_backend_gateway(scope, receive, send)
    elif path.startswith(FILES_PREFIX):
        await workspace_files_app(scope, receive, send)
    elif path.startswith(("/ws/runner", "/ws/frontend", "/socket.io")):
        await sio_asgi(scope, receive, send)
    else:
        await django_asgi(scope, receive, send)
