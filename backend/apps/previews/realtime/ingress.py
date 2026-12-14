"""ASGI ingress of web previews: a preview's own host in front of its process.

``config.routing`` hands over every request whose ``Host`` names a preview
(``<key>.<PREVIEW_DOMAIN>``, or a port of ``PREVIEW_PORTS`` on the web app's
host) before any path routing. Each request needs the preview's login
cookie. ``/__opencuria/auth?ticket=…`` redeems a single-use ticket for it;
browsers that navigate without one go to the web app for a ticket and come
back. Foreign origins are refused. Everything else reaches the process through
the gateway core with the preview's policy (``apps.previews.policy``): the
app sees ``Host: localhost:<port>`` and its own origin as localhost, never
OpenCuria's cookies, and cannot override the enforced headers.
"""

from __future__ import annotations

import functools
import html
import json
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlencode

import structlog
from asgiref.sync import sync_to_async
from django.conf import settings

from apps.gateway.addresses import ProcessAddress
from apps.gateway.proxy import (
    ASGIMessage,
    ASGIReceive,
    ASGISend,
    BodyFilter,
    GatewayError,
    Headers,
    Upstream,
    UpstreamError,
    forward_http,
    send_error,
)
from apps.gateway.services.backends import (
    BackendError,
    BackendGrant,
    BackendTarget,
    get_backend_service,
)
from apps.gateway.websocket_proxy import forward_websocket
from apps.previews.policy import (
    AUTH_PATH,
    BRIDGE_PATH,
    ENFORCED,
    OWN_PREFIX,
    ROBOTS,
    ROBOTS_PATH,
    bridge_into,
    foreign_fetch,
    frame_ancestors,
    login_url,
    response_headers,
    safe_path,
    strip_cookies,
)
from apps.previews.services import PreviewService
from apps.runners.domain.previews import PreviewSettings, preview_settings
from apps.runners.services.previews import PreviewTarget
from common.exceptions import ServiceError
from common.origins import header_value, normalize_origin, origin_allowed

log = structlog.get_logger(__name__)

#: The companion bridge, with the web app's origin filled in when served.
_BRIDGE = (Path(__file__).with_name("bridge.js")).read_text(encoding="utf-8")
_ORIGIN_PLACEHOLDER = '"__OPENCURIA_WEB_ORIGIN__"'
_HTML = frozenset({b"text/html", b"application/xhtml+xml"})
_COOKIE_BLOCKED = (
    "This browser did not keep the preview's login; it may block cookies of "
    "embedded pages. Open the preview in a new tab."
)


def is_preview_request(scope: ASGIMessage) -> bool:
    """Whether the request's ``Host`` names a preview (any path)."""
    if scope.get("type") not in ("http", "websocket"):
        return False
    host = header_value(scope.get("headers", []), b"host")
    return bool(host) and preview_settings().match(host or "") is not None


@dataclass(frozen=True)
class _Request:
    """One preview request and what the ingress knows about it."""

    scope: ASGIMessage
    headers: Headers
    config: PreviewSettings
    target: PreviewTarget
    #: Path and query as the browser sent them.
    path: str
    query: str

    @property
    def websocket(self) -> bool:
        return self.scope["type"] == "websocket"

    @property
    def origin(self) -> str:
        """The preview's own origin."""
        return self.config.origin(self.target.key, self.target.port) or ""

    @property
    def web_origin(self) -> str:
        """The web app's origin, the only one that may frame the preview."""
        return normalize_origin(settings.PUBLIC_URL) or settings.PUBLIC_URL

    @property
    def navigates(self) -> bool:
        """Whether a browser loads a page (a link, the address bar, an iframe)."""
        if self.websocket or self.scope.get("method") != "GET":
            return False
        mode = header_value(self.headers, b"sec-fetch-mode")
        if mode is not None:
            return mode == "navigate"
        return "text/html" in (header_value(self.headers, b"accept") or "")

    @property
    def full_path(self) -> str:
        return self.path + (f"?{self.query}" if self.query else "")

    def enforced(self) -> Headers:
        """Return the headers every answer of the preview carries."""
        return [
            *ENFORCED,
            (b"content-security-policy", frame_ancestors(self.web_origin)),
        ]


async def preview_ingress(
    scope: ASGIMessage, receive: ASGIReceive, send: ASGISend
) -> None:
    """Serve one request of a preview host (HTTP or WebSocket)."""
    if (
        scope["type"] == "websocket"
        and (await receive())["type"] != "websocket.connect"
    ):
        return
    config = preview_settings()
    headers: Headers = list(scope.get("headers", []))
    ref = config.match(header_value(headers, b"host") or "")
    service = PreviewService()
    target = None if ref is None else await sync_to_async(service.find)(ref)
    if target is None:
        await _refuse(
            scope,
            send,
            GatewayError(404, "There is no preview here.", "preview_not_found"),
        )
        return
    raw = scope.get("raw_path") or scope.get("path", "").encode()
    request = _Request(
        scope=scope,
        headers=headers,
        config=config,
        target=target,
        path=raw.split(b"?", 1)[0].decode("latin-1") or "/",
        query=scope.get("query_string", b"").decode("latin-1"),
    )
    if not request.websocket and request.path in (ROBOTS_PATH, BRIDGE_PATH):
        await _own_file(request, send)
    elif request.path == AUTH_PATH and not request.websocket:
        await _login(request, send, service)
    elif request.path.startswith(OWN_PREFIX):
        await _refuse_request(
            request, send, GatewayError(404, "Not found.", "preview_not_found")
        )
    else:
        await _forward(request, receive, send, service)


async def _forward(
    request: _Request, receive: ASGIReceive, send: ASGISend, service: PreviewService
) -> None:
    """Forward an authenticated request of the preview to its process."""
    user_id = service.cookie_user(request.target, request.headers)
    if user_id is None:
        if request.navigates:
            await _redirect(
                request, send, login_url(request.target.key, request.full_path)
            )
            return
        await _refuse_request(
            request,
            send,
            GatewayError(
                401, "Open the preview from OpenCuria to log in.", "preview_login"
            ),
        )
        return
    if not origin_allowed(request.headers, {request.origin}) or foreign_fetch(
        request.headers
    ):
        log.info("preview_foreign_origin", key=request.target.key)
        await _refuse_request(
            request,
            send,
            GatewayError(403, "Foreign origin.", "preview_foreign_origin"),
        )
        return
    core = get_backend_service()
    grant = BackendGrant(
        workspace_id=request.target.workspace_id,
        organization_id=request.target.organization_id,
        owner_id=user_id,
    )
    try:
        backend = await core.resolve(grant, ProcessAddress(request.target.process_name))
    except (BackendError, ServiceError) as exc:
        await _refuse_request(request, send, _refusal(exc, request.target))
        return
    upstream = _upstream(request, backend)
    forward = forward_websocket if request.websocket else forward_http
    try:
        async with core.keep_active(backend.workspace_id):
            await forward(request.scope, receive, send, upstream, request.path)
    except (BackendError, ServiceError) as exc:
        await _refuse_request(request, send, _refusal(exc, request.target))
    except UpstreamError as exc:
        core.forget(backend)
        log.info("preview_unreachable", key=request.target.key)
        message = (
            f"Process '{backend.process_name}' did not answer on port "
            f"{backend.port}: {exc}"
        )
        await _refuse_request(
            request, send, GatewayError(502, message, "backend_unreachable", 3)
        )


def _upstream(request: _Request, backend: BackendTarget) -> Upstream:
    """Return the process behind the preview, with the preview's header policy."""
    service = get_backend_service()
    local_origin = f"http://localhost:{backend.port}".encode()
    document = request.navigates or (
        header_value(request.headers, b"sec-fetch-dest") in ("document", "iframe")
    )

    def to_process(headers: Headers) -> Headers:
        out: Headers = []
        for name, value in headers:
            if name == b"accept-encoding" and document:
                continue  # The bridge goes into plain HTML.
            # Only the preview's own origin got this far (or none).
            kept = (
                strip_cookies(value, request.config)
                if name == b"cookie"
                else local_origin
                if name == b"origin"
                else value
            )
            if kept is not None:
                out.append((name, kept))
        return out

    def to_browser(status: int, headers: Headers) -> tuple[Headers, BodyFilter | None]:
        out = response_headers(headers, request.web_origin, request.config)
        if not document or not _injectable(status, out):
            return out, None
        return [(k, v) for k, v in out if k != b"content-length"], bridge_into

    return Upstream(
        open_stream=functools.partial(
            service.open_stream, backend, websocket=request.websocket
        ),
        port=backend.port,
        public_host=request.config.host(request.target.key, request.target.port) or "",
        public_scheme=request.config.scheme,
        request_filter=to_process,
        response_filter=to_browser,
    )


def _injectable(status: int, headers: Headers) -> bool:
    """Whether a response is a plain HTML page the bridge can go into."""
    if status < 200 or status in (204, 304):
        return False
    content_type = next((v for k, v in headers if k == b"content-type"), b"")
    encoding = next((v for k, v in headers if k == b"content-encoding"), b"identity")
    mime = content_type.split(b";", 1)[0].strip().lower()
    return mime in _HTML and encoding.strip().lower() in (b"", b"identity")


async def _login(request: _Request, send: ASGISend, service: PreviewService) -> None:
    """Redeem an entry ticket for the preview's cookie and go to the page.

    The login stops here once more (``checked``) before the page: a browser
    that did not keep the cookie (blocked cookies of embedded pages) is told
    so instead of being sent round through the web app again.
    """
    params = parse_qs(request.query)
    path = safe_path((params.get("path") or ["/"])[0])
    ticket = (params.get("ticket") or [""])[0]
    target = request.target
    user_id = await sync_to_async(service.redeem)(target, ticket) if ticket else None
    if user_id is None:
        if service.cookie_user(target, request.headers) is not None:
            await _redirect(request, send, path)
            return
        message, code = (
            (_COOKIE_BLOCKED, "preview_cookie_blocked")
            if params.get("checked")
            else ("This preview link has expired.", "preview_ticket_invalid")
        )
        await _refuse_request(
            request,
            send,
            GatewayError(403, message, code),
            retry_url=login_url(target.key, path),
        )
        return
    if not await sync_to_async(service.may_open)(target, user_id, None):
        await _refuse_request(
            request,
            send,
            GatewayError(404, "There is no preview here.", "preview_not_found"),
        )
        return
    log.info("preview_login", key=target.key, user_id=user_id)
    cookie = service.login_cookie(target, user_id)
    check = f"{AUTH_PATH}?{urlencode({'path': path, 'checked': '1'})}"
    await _redirect(request, send, check, cookie=cookie)


async def _redirect(
    request: _Request, send: ASGISend, location: str, *, cookie: str | None = None
) -> None:
    headers: Headers = [
        (b"location", location.encode("latin-1", "replace")),
        (b"cache-control", b"no-store"),
        *request.enforced(),
    ]
    if cookie is not None:
        headers.append((b"set-cookie", cookie.encode("latin-1")))
    if request.websocket:
        await send({"type": "websocket.close", "code": 1008})
        return
    await send({"type": "http.response.start", "status": 302, "headers": headers})
    await send({"type": "http.response.body", "body": b""})


async def _own_file(request: _Request, send: ASGISend) -> None:
    """Serve ``robots.txt`` and the bridge script, whatever the app has."""
    if request.path == ROBOTS_PATH:
        body, content_type = ROBOTS, b"text/plain; charset=utf-8"
    else:
        origin = json.dumps(request.web_origin)
        body = _BRIDGE.replace(_ORIGIN_PLACEHOLDER, origin).encode()
        content_type = b"text/javascript; charset=utf-8"
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [
                (b"content-type", content_type),
                (b"cache-control", b"no-cache"),
                (b"x-content-type-options", b"nosniff"),
                *request.enforced(),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def _refusal(exc: BackendError | ServiceError, target: PreviewTarget) -> GatewayError:
    """Return the answer to a backend refusal or a failed service call."""
    if isinstance(exc, BackendError):
        log.info("preview_refused", key=target.key, code=exc.code)
        return GatewayError(exc.status, exc.message, exc.code, exc.retry_after)
    log.warning("preview_failed", key=target.key, code=exc.code)
    return GatewayError(503, exc.message, exc.code, retry_after=5)


async def _refuse(scope: ASGIMessage, send: ASGISend, error: GatewayError) -> None:
    """Refuse a request of an unknown preview host."""
    await send_error(scope, send, error, extra_headers=list(ENFORCED))


async def _refuse_request(
    request: _Request, send: ASGISend, error: GatewayError, *, retry_url: str = ""
) -> None:
    """Refuse a preview request: an HTML page for navigations, JSON otherwise."""
    document = _error_page(error, retry_url) if request.navigates or retry_url else None
    await send_error(
        request.scope, send, error, extra_headers=request.enforced(), document=document
    )


def _error_page(error: GatewayError, retry_url: str) -> bytes:
    """Return a small page that says what is wrong and retries later."""
    refresh = (
        f'<meta http-equiv="refresh" content="{error.retry_after}">'
        if error.retry_after
        else ""
    )
    link = (
        f'<p><a href="{html.escape(retry_url)}">Open the preview again</a></p>'
        if retry_url
        else ""
    )
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"{refresh}<title>Preview</title><style>"
        "body{font:15px system-ui,sans-serif;margin:0;display:grid;"
        "place-items:center;min-height:100vh;color:#334155;background:#f8fafc}"
        "main{max-width:32rem;padding:2rem;text-align:center}"
        "</style></head><body><main>"
        f"<p>{html.escape(error.message)}</p>{link}"
        "</main></body></html>"
    ).encode()
