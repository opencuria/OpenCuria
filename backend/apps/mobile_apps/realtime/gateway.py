"""ASGI gateway from published apps to the processes of their workspace.

``/ws/app-backends/<app_id>/<label>/<port>/<path>`` carries what the app sent
to ``http://<label>.opencuria.local:<port>/<path>``: the OpenCuria mobile app
rewrites those requests and adds the app session token. The token yields a
grant for the app's workspace (:class:`AppBackendService`); resolving and
forwarding HTTP requests and WebSockets are the gateway's (``apps.gateway``).
A WebSocket closes as soon as its login session or its access ends.
"""

from __future__ import annotations

import functools
import re

import structlog

from apps.gateway.addresses import ProcessAddress
from apps.gateway.proxy import (
    LOOPBACK_HOSTS,
    ASGIMessage,
    ASGIReceive,
    ASGISend,
    GatewayError,
    Headers,
    Locator,
    Upstream,
    UpstreamError,
    forward_http,
    send_error,
)
from apps.gateway.services.backends import (
    BackendError,
    WorkspaceBackendService,
    get_backend_service,
)
from apps.gateway.websocket_proxy import forward_websocket
from apps.mobile_apps.gateway_protocol import (
    BACKEND_DOMAIN,
    GATEWAY_PREFIX,
    SESSION_HEADER,
    BackendAddress,
    backend_path,
    gateway_path,
    is_label,
    parse_address,
)
from apps.mobile_apps.services.backends import AppBackendService, SessionClaims
from common.exceptions import ServiceError
from common.session_watch import SESSION_ENDED_CLOSE_CODE, closed_when_ended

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


def _without_session(headers: Headers) -> Headers:
    """Drop the app session token: it stays with the gateway."""
    return [(name, value) for name, value in headers if name != _SESSION_HEADER]


def backend_locator(app_id: str, address: BackendAddress, own_port: int) -> Locator:
    """Map redirects to other backends of the app into their gateway paths.

    Loopback ports besides the process's own are other ports of the same
    process; ``<label>.opencuria.local`` hosts are other processes.
    """
    app_path = gateway_path(app_id)
    suffix = f".{BACKEND_DOMAIN}"

    def locate(host: str, port: int) -> str | None:
        if host in LOOPBACK_HOSTS and port != own_port:
            return f"{app_path}/{address.label}/{port}"
        label = host[: -len(suffix)] if host.endswith(suffix) else ""
        return f"{app_path}/{label}/{port}" if is_label(label) else None

    return locate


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
    service, apps = get_backend_service(), AppBackendService()
    try:
        claims = apps.verify_session(_header(scope, _SESSION_HEADER), app_id)
        grant = await apps.grant(claims)
        target = await service.resolve(
            grant, ProcessAddress(address.label, address.explicit_port)
        )
    except (BackendError, ServiceError) as exc:
        await send_error(scope, send, _refusal(exc, app_id, address))
        return
    upstream = Upstream(
        open_stream=functools.partial(
            service.open_websocket if websocket else service.open_stream, target
        ),
        reuse_stream=functools.partial(service.reuse_stream, target),
        port=target.port,
        public_host=address.host,
        base_path=backend_path(app_id, address),
        locate=backend_locator(app_id, address, target.port),
        request_filter=_without_session,
    )
    try:
        async with service.keep_active(target.workspace_id):
            if not websocket:
                await forward_http(scope, receive, send, upstream, path)
                return
            async with closed_when_ended(
                grant.user_id,
                functools.partial(_lasts, apps, service, claims),
                send,
                {"type": "websocket.close", "code": SESSION_ENDED_CLOSE_CODE},
                workspace_id=str(grant.workspace_id),
            ) as guarded:
                await forward_websocket(scope, receive, guarded, upstream, path)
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


async def _lasts(
    apps: AppBackendService, service: WorkspaceBackendService, claims: SessionClaims
) -> bool:
    """Whether an app may keep the WebSocket it opened with *claims*."""
    try:
        return await service.admits(await apps.grant(claims))
    except BackendError:
        return False


def _refusal(
    exc: BackendError | ServiceError, app_id: str, address: BackendAddress
) -> GatewayError:
    """Return the answer to a backend refusal or a failed service call."""
    if isinstance(exc, BackendError):
        log.info("app_backend_refused", app_id=app_id, host=address.host, code=exc.code)
        return GatewayError(exc.status, exc.message, exc.code, exc.retry_after)
    log.warning("app_backend_failed", app_id=app_id, host=address.host, code=exc.code)
    return GatewayError(503, exc.message, exc.code, retry_after=5)
