"""ASGI gateway from published apps to the processes of their workspace.

``/ws/app-backends/<app_id>/<label>/<port>/<path>`` carries what the app sent
to ``http://<label>.opencuria.local:<port>/<path>``: the OpenCuria mobile app
rewrites those requests and adds the app session token. HTTP requests and
WebSockets are authorized and resolved by :class:`AppBackendService` and
forwarded by :mod:`.proxy`.
"""

from __future__ import annotations

import functools
import re

import structlog

from apps.mobile_apps.gateway_protocol import (
    GATEWAY_PREFIX,
    SESSION_HEADER,
    BackendAddress,
    gateway_path,
    parse_address,
)
from apps.mobile_apps.realtime.proxy import (
    ASGIMessage,
    ASGIReceive,
    ASGISend,
    GatewayError,
    Upstream,
    UpstreamError,
    forward_http,
    send_error,
)
from apps.mobile_apps.realtime.websocket_proxy import forward_websocket
from apps.mobile_apps.services.backends import BackendError, get_app_backend_service
from common.exceptions import ServiceError

log = structlog.get_logger(__name__)

_PATH = re.compile(
    rb"^" + re.escape(GATEWAY_PREFIX.encode()) + rb"/(?P<app>[0-9a-fA-F-]{36})"
    rb"/(?P<label>[^/]+)/(?P<port>[^/]+)(?P<rest>/.*)?$"
)
_SESSION_HEADER = SESSION_HEADER.encode()


def _header(scope: ASGIMessage, name: bytes) -> str:
    for key, value in scope.get("headers", []):
        if key.lower() == name:
            return value.decode("latin-1")
    return ""


async def app_backend_gateway(
    scope: ASGIMessage, receive: ASGIReceive, send: ASGISend
) -> None:
    """Forward one app request (HTTP or WebSocket) to its workspace process."""
    if scope["type"] not in ("http", "websocket"):
        return
    websocket = scope["type"] == "websocket"
    if websocket and (await receive())["type"] != "websocket.connect":
        return
    match = _PATH.match(scope.get("raw_path") or scope.get("path", "").encode())
    try:
        if match is None:
            raise ValueError("Unknown app backend path.")
        app_id = match["app"].decode()
        address = parse_address(match["label"].decode(), match["port"].decode())
    except ValueError as exc:
        await send_error(scope, send, GatewayError(404, str(exc), "backend_not_found"))
        return
    path = (match["rest"] or b"/").decode("latin-1")
    service = get_app_backend_service()
    try:
        claims = service.verify_session(_header(scope, _SESSION_HEADER), app_id)
        target = await service.resolve(claims, address)
    except (BackendError, ServiceError) as exc:
        await send_error(scope, send, _refusal(exc, app_id, address))
        return
    upstream = Upstream(
        open_stream=functools.partial(service.open_stream, target, websocket=websocket),
        port=target.port,
        address=address,
        app_path=gateway_path(app_id),
    )
    forward = forward_websocket if websocket else forward_http
    try:
        async with service.keep_active(target.workspace_id):
            await forward(scope, receive, send, upstream, path)
    except (BackendError, ServiceError) as exc:
        await send_error(scope, send, _refusal(exc, app_id, address))
    except UpstreamError as exc:
        service.forget(target)
        log.info("app_backend_unreachable", app_id=app_id, host=address.host)
        message = (
            f"Process '{target.process_name}' did not answer on port "
            f"{target.port}: {exc}"
        )
        await send_error(scope, send, GatewayError(502, message, "backend_unreachable"))


def _refusal(
    exc: BackendError | ServiceError, app_id: str, address: BackendAddress
) -> GatewayError:
    """Return the answer to a backend refusal or a failed service call."""
    if isinstance(exc, BackendError):
        log.info("app_backend_refused", app_id=app_id, host=address.host, code=exc.code)
        return GatewayError(exc.status, exc.message, exc.code, exc.retry_after)
    log.warning("app_backend_failed", app_id=app_id, host=address.host, code=exc.code)
    return GatewayError(503, exc.message, exc.code, retry_after=5)
