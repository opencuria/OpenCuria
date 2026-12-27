"""ASGI ingress of web previews: a preview's own host in front of its process.

``config.routing`` hands over every request whose ``Host`` names a preview
(``<key>.<PREVIEW_DOMAIN>``, or a port of ``PREVIEW_PORTS`` on the web app's
host) before any path routing. Each request needs the preview's login
cookie of a live login session; WebSockets close when it ends.
``/__opencuria/auth?ticket=…`` redeems a single-use ticket for it;
browsers that navigate without one go to the web app for a ticket and come
back. Foreign origins are refused.

A preview origin stands for one local origin of the workspace: the port that
serves the process's pages (``http://localhost:5173``), or the port of a port
view (``<key>-<port>.<domain>``). The workspace's other app ports live under
``/__opencuria/port/<port>/`` of the same origin, so a page reaches its API on
``localhost:8000`` like a browser in the workspace would: the ingress sends
the local ``Origin`` and plays the browser's cross-origin rules
(``apps.previews.cors``). Pages of other ports open as their port view, an
origin of their own. Everything reaches the processes through the gateway
core with the preview's policy (``apps.previews.policy``): apps see
``Host: localhost:<port>``, never OpenCuria's cookies, and cannot override
the enforced headers; loopback addresses in pages and headers point at the
preview (``apps.previews.localhost``).
"""

from __future__ import annotations

import dataclasses
import functools
import html
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple
from urllib.parse import parse_qs, urlencode

import structlog
from asgiref.sync import sync_to_async
from django.conf import settings

from apps.accounts.services.sessions import grant_lasts
from apps.gateway.addresses import ProcessAddress
from apps.gateway.proxy import (
    ASGIMessage,
    ASGIReceive,
    ASGISend,
    BodyFilter,
    GatewayError,
    Headers,
    ResponseRefusedError,
    Upstream,
    UpstreamError,
    fetch_head,
    forward_http,
    send_error,
)
from apps.gateway.services.backends import (
    BackendError,
    BackendGrant,
    BackendTarget,
    WorkspaceBackendService,
    get_backend_service,
)
from apps.gateway.websocket_proxy import forward_websocket
from apps.harness.browser.login import LOGIN_KIT
from apps.previews.cors import (
    CORS_HEADER,
    CrossRequest,
    PreflightCache,
    answer_blocked,
    classify,
    declared_credentials,
    preflight_answer,
    preflight_headers,
    readable_headers,
    without_declaration,
)
from apps.previews.localhost import LocalAddresses, port_base, port_path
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
from apps.runners.domain.previews import PreviewRef, PreviewSettings, preview_settings
from apps.runners.services.previews import PreviewTarget
from common.exceptions import ServiceError
from common.origins import header_value, normalize_origin, origin_allowed
from common.session_watch import SESSION_ENDED_CLOSE_CODE, closed_when_ended
from common.shared_reads import SharedReads
from common.tickets import EntryGrant

log = structlog.get_logger(__name__)

#: The preview's script: the workspace's localhost, then the companion bridge
#: with the login kit of the workspace browser (and the web app's origin
#: filled in when served).
_BRIDGE = "\n".join(
    Path(__file__).with_name(name).read_text(encoding="utf-8")
    for name in ("localhost.js", "bridge.js")
).replace("__OPENCURIA_LOGIN_KIT__", LOGIN_KIT.strip())
_ORIGIN_PLACEHOLDER = '"__OPENCURIA_WEB_ORIGIN__"'
_HTML = frozenset({b"text/html", b"application/xhtml+xml"})
_CSP = frozenset({b"content-security-policy", b"content-security-policy-report-only"})
#: A page another port answered to a form: no access to the preview's origin.
_SANDBOX = (
    b"sandbox allow-scripts allow-forms allow-popups allow-modals allow-downloads"
)
_COOKIE_BLOCKED = (
    "This browser did not keep the preview's login; it may block cookies of "
    "embedded pages. Open the preview in a new tab."
)
#: Preflight answers per workspace port, origin and URL (like a browser's).
_PREFLIGHTS = PreflightCache()


class _Visit(NamedTuple):
    """What a request's host and cookies name: a preview and its login."""

    target: PreviewTarget
    entry: EntryGrant | None


async def _read_visit(key: tuple[PreviewRef, tuple[bytes, ...]]) -> _Visit | None:
    ref, cookies = key
    service = PreviewService()

    def read() -> _Visit | None:
        target = service.find(ref)
        if target is None:
            return None
        headers = [(b"cookie", value) for value in cookies]
        return _Visit(target, service.cookie_grant(target, headers))

    return await sync_to_async(read)()


#: A page loads many files at once: equal checks share their reads. Every
#: request is still checked against the state after it arrived.
_VISITS = SharedReads(_read_visit)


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
    def method(self) -> str:
        return "GET" if self.websocket else str(self.scope.get("method", "GET"))

    @property
    def host(self) -> str:
        """The preview's own host (with port)."""
        target = self.target
        return self.config.host(target.key, target.port, target.view) or ""

    @property
    def origin(self) -> str:
        """The preview's own origin."""
        target = self.target
        return self.config.origin(target.key, target.port, target.view) or ""

    @property
    def framers(self) -> tuple[str, ...]:
        """Preview origins that may frame this one: a port view's pages."""
        if self.target.view is None:
            return ()
        return (self.config.origin(self.target.key, self.target.port) or "",)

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
    def document(self) -> bool:
        """Whether the answer is a page (the bridge goes into it)."""
        dest = header_value(self.headers, b"sec-fetch-dest")
        return self.navigates or dest in ("document", "iframe")

    @property
    def full_path(self) -> str:
        return self.path + (f"?{self.query}" if self.query else "")

    def enforced(self) -> Headers:
        """Return the headers every answer of the preview carries."""
        ancestors = frame_ancestors(self.web_origin, *self.framers)
        return [*ENFORCED, (b"content-security-policy", ancestors)]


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
    cookies = tuple(value for name, value in headers if name == b"cookie")
    visit = None if ref is None else await _VISITS((ref, cookies))
    if visit is None:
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
        target=visit.target,
        path=raw.split(b"?", 1)[0].decode("latin-1") or "/",
        query=scope.get("query_string", b"").decode("latin-1"),
    )
    if not request.websocket and request.path in (ROBOTS_PATH, BRIDGE_PATH):
        await _own_file(request, send)
    elif request.path == AUTH_PATH and not request.websocket:
        await _login(request, send, service)
    elif request.path.startswith(OWN_PREFIX) and port_path(request.path) is None:
        await _refuse_request(
            request, send, GatewayError(404, "Not found.", "preview_not_found")
        )
    else:
        await _forward(request, receive, send, service, visit.entry)


async def _forward(
    request: _Request,
    receive: ASGIReceive,
    send: ASGISend,
    service: PreviewService,
    entry: EntryGrant | None,
) -> None:
    """Forward an authenticated request of the preview to its workspace.

    A WebSocket closes as soon as its login session ends.
    """
    if entry is None:
        if request.navigates:
            await _redirect(
                request, send, login_url(request.target.label, request.full_path)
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
    grant = BackendGrant(
        workspace_id=request.target.workspace_id,
        organization_id=request.target.organization_id,
        user_id=entry.user_id,
    )
    core = get_backend_service()
    if not request.websocket:
        await _Exchange(request, receive, send, service, core, grant, entry).run()
        return
    close: ASGIMessage = {"type": "websocket.close", "code": SESSION_ENDED_CLOSE_CODE}
    lasts = functools.partial(grant_lasts, entry.session, entry.user_id)
    async with closed_when_ended(entry.user_id, lasts, send, close) as guarded:
        await _Exchange(request, receive, guarded, service, core, grant, entry).run()


@dataclass(frozen=True)
class _Exchange:
    """An authenticated preview request on its way to the workspace."""

    request: _Request
    receive: ASGIReceive
    send: ASGISend
    service: PreviewService
    core: WorkspaceBackendService
    grant: BackendGrant
    #: The browser's login: port views it opens log in with the same session.
    entry: EntryGrant

    async def run(self) -> None:
        """Forward the request to the port it names, as a browser would."""
        request = self.request
        try:
            view = await self._view_backend(request.target)
        except (BackendError, ServiceError) as exc:
            await self._refuse(_refusal(exc, request.target))
            return
        addresses = LocalAddresses(request.config.scheme, request.host, view.port)
        prefixed = port_path(request.path)
        if prefixed is not None and prefixed[0] == view.port and request.navigates:
            # The origin's own port is its root: pages load there.
            query = without_declaration(request.query)
            target = prefixed[1] + (f"?{query}" if query else "")
            await _redirect(request, self.send, target)
            return
        if prefixed is None or prefixed[0] == view.port:
            path = request.path if prefixed is None else prefixed[1]
            upstream = _own_upstream(request, self.core, view, addresses)
            await self._relay(view, upstream, path)
            return
        port, rest = prefixed
        cross = classify(
            request.method,
            request.headers,
            request.query,
            websocket=request.websocket,
        )
        if cross.refused:
            await self._refuse(_cross_refusal(addresses, port))
        elif cross.document and request.method in ("GET", "HEAD"):
            await self._open_view(port, rest)
        else:
            await self._cross_port(addresses, cross, port, rest)

    async def _view_backend(self, target: PreviewTarget) -> BackendTarget:
        """Return the backend a preview origin shows: its pages or its port."""
        if target.view is not None:
            return await self.core.resolve_port(self.grant, target.view)
        address = ProcessAddress(target.process_name, pages=True)
        return await self.core.resolve(self.grant, address)

    async def _refuse(self, error: GatewayError) -> None:
        await _refuse_request(self.request, self.send, error)

    async def _relay(
        self, backend: BackendTarget, upstream: Upstream, path: str
    ) -> None:
        """Forward the request to *upstream* and answer failures for the browser."""
        request = self.request
        query = without_declaration(request.query)
        scope = {**request.scope, "query_string": query.encode("latin-1")}
        forward = forward_websocket if request.websocket else forward_http
        try:
            async with self.core.keep_active(backend.workspace_id):
                await forward(scope, self.receive, self.send, upstream, path)
        except ResponseRefusedError as exc:
            await self._refuse(exc.error)
        except (BackendError, ServiceError) as exc:
            await self._refuse(_refusal(exc, request.target))
        except UpstreamError as exc:
            self.core.forget(backend)
            log.info("preview_unreachable", key=request.target.key, port=backend.port)
            message = (
                f"Process '{backend.process_name}' did not answer on port "
                f"{backend.port}: {exc}"
            )
            await self._refuse(GatewayError(502, message, "backend_unreachable", 3))

    async def _cross_port(
        self, addresses: LocalAddresses, cross: CrossRequest, port: int, rest: str
    ) -> None:
        """Forward a request of the page to another app port, as a browser would."""
        request = self.request
        try:
            backend = await self.core.resolve_port(self.grant, port)
        except (BackendError, ServiceError) as exc:
            await self._refuse(_refusal(exc, request.target))
            return
        upstream = _cross_upstream(request, self.core, backend, addresses, cross)
        if cross.preflight and not request.websocket:
            query = without_declaration(request.query)
            target = rest + (f"?{query}" if query else "")
            blocked = await _preflight(request, upstream, addresses, cross, target)
            if blocked is not None:
                log.info("preview_preflight_blocked", key=request.target.key, port=port)
                await self._refuse(_cors_refusal(blocked))
                return
        await self._relay(backend, upstream, rest)

    async def _open_view(self, port: int, rest: str) -> None:
        """Open a page of another port as its own origin (its port view).

        In the workspace that page is another origin too: under the preview's
        origin its scripts could read the preview's pages and the other way
        round. Real navigations get a login ticket for the view right away;
        anything else asks the web app for one.
        """
        request = self.request
        pages_port: int | None = None
        if request.target.view is not None:
            pages = dataclasses.replace(request.target, view=None)
            try:
                pages_port = (await self._view_backend(pages)).port
            except (BackendError, ServiceError):
                pages_port = None
        view = self.service.view_of(
            request.target, None if port == pages_port else port
        )
        if view is None:
            await self._refuse(
                GatewayError(
                    409,
                    f"This page is served on port {port} of the workspace. "
                    "Previews on this server show one port per app: start that "
                    "server as an app of its own (process_start with "
                    "for_user=true) to open it.",
                    "preview_port_page",
                )
            )
            return
        query = without_declaration(request.query)
        path = rest + (f"?{query}" if query else "")
        mode = header_value(request.headers, b"sec-fetch-mode")
        entry = (
            self.service.entry_url(view, path, self.entry)
            if mode == "navigate"
            else None
        )
        await _redirect(request, self.send, entry or login_url(view.label, path))


def _own_upstream(
    request: _Request,
    core: WorkspaceBackendService,
    backend: BackendTarget,
    addresses: LocalAddresses,
) -> Upstream:
    """Return the port the preview origin shows, with the preview's policy."""
    local_origin = addresses.local_origin.encode()
    document = request.document
    omit = declared_credentials(request.headers, request.query) == "omit"

    def to_process(headers: Headers) -> Headers:
        out: Headers = []
        for name, value in headers:
            if (name == b"accept-encoding" and document) or name == CORS_HEADER:
                continue  # The bridge goes into plain HTML.
            if name == b"cookie":
                kept = None if omit else strip_cookies(value, request.config)
            else:
                # Only the preview's own origin got this far (or none).
                kept = local_origin if name == b"origin" else value
            if kept is not None:
                out.append((name, kept))
        return out

    def to_browser(status: int, headers: Headers) -> tuple[Headers, BodyFilter | None]:
        out = _browser_headers(request, headers, addresses)
        if not document or not _injectable(status, out):
            return out, None
        out = [(k, v) for k, v in out if k != b"content-length"]
        rewrite, inject = addresses.page_filter(), bridge_into(addresses.port)
        return out, lambda chunks: inject(rewrite(chunks))

    return Upstream(
        open_stream=functools.partial(
            core.open_websocket if request.websocket else core.open_stream, backend
        ),
        reuse_stream=functools.partial(core.reuse_stream, backend),
        port=backend.port,
        public_host=request.host,
        public_scheme=request.config.scheme,
        locate=addresses.locate,
        request_filter=to_process,
        response_filter=to_browser,
    )


def _browser_headers(
    request: _Request, headers: Headers, addresses: LocalAddresses
) -> Headers:
    """Return an answer's headers with the policy and loopback sources mapped.

    Only the app's own sources: the web app the preview's policy names may be
    on a loopback host too, and is no port of the workspace.
    """
    mapped = [
        (name, addresses.rewrite_policy(value) if name in _CSP else value)
        for name, value in headers
    ]
    return response_headers(
        mapped, request.web_origin, request.config, *request.framers
    )


# -- Other ports of the workspace -------------------------------------------


def _cross_request_headers(
    headers: Headers, request: _Request, cross: CrossRequest, origin: bytes
) -> Headers:
    """Return the headers a browser sends to another port of the workspace.

    The local origin goes with CORS and WebSocket requests (and wherever the
    browser sent one); cookies only when the request includes credentials.
    """
    out: Headers = []
    sent_origin = False
    for name, value in headers:
        if name in (CORS_HEADER, b"origin"):
            sent_origin = sent_origin or name == b"origin"
            continue
        kept: bytes | None = value
        if name == b"cookie":
            kept = strip_cookies(value, request.config) if cross.credentials else None
        elif name == b"sec-fetch-site" and value == b"same-origin":
            kept = b"same-site"  # Another port of the same host.
        if kept is not None:
            out.append((name, kept))
    if sent_origin or cross.mode in ("cors", "websocket"):
        out.append((b"origin", origin))
    return out


def _cross_upstream(
    request: _Request,
    core: WorkspaceBackendService,
    backend: BackendTarget,
    addresses: LocalAddresses,
    cross: CrossRequest,
) -> Upstream:
    """Return another app port as a page of the preview origin reaches it."""
    base = port_base(backend.port)

    def to_process(headers: Headers) -> Headers:
        out = _cross_request_headers(
            headers, request, cross, addresses.local_origin.encode()
        )
        return [*out, (b"x-forwarded-prefix", base.encode())]

    def to_browser(status: int, headers: Headers) -> tuple[Headers, BodyFilter | None]:
        if cross.cors:
            blocked = answer_blocked(
                headers, addresses.local_origin, credentials=cross.credentials
            )
            if blocked is not None:
                log.info("preview_cors_blocked", key=request.target.key)
                raise ResponseRefusedError(_cors_refusal(blocked))
            headers = readable_headers(headers, credentials=cross.credentials)
        out = _browser_headers(request, headers, addresses)
        if cross.opaque:
            # fetch(…, {mode: "no-cors"}): the page gets an opaque answer.
            return [(k, v) for k, v in out if k != b"content-length"], _nothing
        if cross.document and _injectable(status, out):
            out.append((b"content-security-policy", _SANDBOX))
        return out, None

    return Upstream(
        open_stream=functools.partial(
            core.open_websocket if request.websocket else core.open_stream, backend
        ),
        reuse_stream=functools.partial(core.reuse_stream, backend),
        port=backend.port,
        public_host=request.host,
        base_path=base,
        public_scheme=request.config.scheme,
        locate=addresses.locate,
        request_filter=to_process,
        response_filter=to_browser,
        cookie_path="",
    )


async def _nothing(chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """Drop a body (the process still sends it): one empty chunk."""
    async for _ in chunks:
        continue
    yield b""


async def _preflight(
    request: _Request,
    upstream: Upstream,
    addresses: LocalAddresses,
    cross: CrossRequest,
    target: str,
) -> str | None:
    """Ask the port like a browser would (or reuse its answer); return a refusal."""
    origin = addresses.local_origin
    key = (request.target.workspace_id, upstream.port, origin, target)
    if _PREFLIGHTS.allows(key, cross):
        return None
    headers = preflight_headers(cross, origin, request.headers)
    try:
        status, answer = await fetch_head(upstream, "OPTIONS", target, headers)
    except UpstreamError as exc:
        return f"The preflight request failed: {exc}"
    result = preflight_answer(status, answer, origin, cross)
    if isinstance(result, str):
        return result
    _PREFLIGHTS.store(key, result)
    return None


def _cross_refusal(addresses: LocalAddresses, port: int) -> GatewayError:
    return GatewayError(
        403,
        f"Browsers load workers and same-origin requests only from the page's "
        f"own origin ({addresses.local_origin}), not from port {port}.",
        "preview_cross_origin",
    )


def _cors_refusal(reason: str) -> GatewayError:
    """Return the answer a browser's CORS failure becomes (the bridge reads it)."""
    return GatewayError(403, reason, "preview_cors_blocked")


def _injectable(status: int, headers: Headers) -> bool:
    """Whether a response is a plain HTML page the bridge can go into."""
    if status < 200 or status in (204, 304):
        return False
    content_type = next((v for k, v in headers if k == b"content-type"), b"")
    encoding = next((v for k, v in headers if k == b"content-encoding"), b"identity")
    mime = content_type.split(b";", 1)[0].strip().lower()
    return mime in _HTML and encoding.strip().lower() in (b"", b"identity")


# -- Login and the ingress's own answers -------------------------------------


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
    entry = await sync_to_async(service.redeem)(target, ticket) if ticket else None
    if entry is None:
        if await sync_to_async(service.cookie_grant)(target, request.headers):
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
            retry_url=login_url(target.label, path),
        )
        return
    if not await sync_to_async(service.may_open)(target, entry.user_id, None):
        await _refuse_request(
            request,
            send,
            GatewayError(404, "There is no preview here.", "preview_not_found"),
        )
        return
    log.info("preview_login", key=target.key, view=target.view, user_id=entry.user_id)
    cookie = service.login_cookie(target, entry)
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
