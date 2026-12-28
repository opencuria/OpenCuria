"""ASGI reverse proxy for KasmVNC desktop sessions.

Routes ``/ws/desktop/{workspace_id}/`` to the KasmVNC server running
inside the workspace VM. HTTP requests serve the pinned KasmVNC web client
(``kasmvnc_client``): the viewer runs on the platform origin, so a workspace
can supply only byte-identical copies of its files, never its own HTML,
scripts, headers or redirects. WebSocket connections carry the VNC stream.

The viewer opens ``/ws/desktop/{workspace_id}/?ticket=…`` with a single-use
ticket (``common.tickets.DESKTOP_TICKETS``). Redeeming it sets the path-scoped
HttpOnly ``desktop_auth`` cookie that authenticates every later request while
the login session that asked for the ticket lasts; signing out or losing the
access to the workspace also closes the viewer's open VNC stream.
Access tokens are never accepted in URLs, and query strings never reach the
guest. The cookie is SameSite=Lax, so pages of the same site (web previews on
the server's host or domain) would send it too: requests from any origin but
the viewer's own or the web app's are refused (``common.origins``).
"""

from __future__ import annotations

import base64
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from functools import partial
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlencode

import structlog
from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import DatabaseError
from socketio.exceptions import SocketIOError
from socketio.exceptions import TimeoutError as SocketIOTimeoutError

from apps.accounts.services.sessions import grant_lasts
from apps.runners.domain.json_guards import is_object
from apps.runners.realtime.desktop_stream import (
    CLOSE_UNAVAILABLE,
    DesktopScope,
    DesktopTarget,
    Receive,
    Send,
    ServerEvent,
    desktop_workspace_available,
    proxy_websocket,
    reject,
    reject_unavailable_desktop,
    viewer_query,
)
from apps.runners.realtime.kasmvnc_client import (
    ClientFile,
    accept_client_file,
    cached_client_file,
    client_for_guest,
    lookup_client_file,
)
from apps.runners.realtime.voice_viewer_bridge import VOICE_VIEWER_BRIDGE
from apps.runners.services.composition import get_runner_service
from apps.runners.services.domains.desktop_sessions import DesktopProxyTarget
from common import realtime
from common.exceptions import ServiceUnavailableError
from common.generated import realtime_runner as runner_events
from common.origins import host_origin, origin_allowed, web_app_origins
from common.session_watch import SESSION_ENDED_CLOSE_CODE, closed_when_ended
from common.tickets import DESKTOP_TICKETS, EntryGrant
from common.workspace_sharing import WorkspaceAccess

logger = structlog.get_logger(__name__)

# Match /ws/desktop/<uuid>/<rest>
_PATH_RE = re.compile(r"^/ws/desktop/(?P<workspace_id>[0-9a-f\-]{36})(?P<rest>/.*)$")

#: Every script tag of a (pinned) viewer page.
_SCRIPT_TAG_RE = re.compile(rb"<script(?=[\s>])", re.IGNORECASE)

_COOKIE_NAME = "desktop_auth"

# KasmVNC 1.3.3 treats any iframe as Kasm VDI and starts a 5s idle timer
# that reads ``UI.rfb.lastActiveAt`` with no null check. After a websocket
# drop the RFB object is cleared but the interval keeps running, which
# surfaces as the "KasmVNC encountered an error" overlay. This script
# wraps ``setInterval`` before the client bundle runs.
_KASM_IDLE_GUARD_SCRIPT = (
    b"<script data-opencuria-kasm-idle-guard>"
    # The viewer uses our WebSocket proxy exclusively. KasmVNC 1.3.3 otherwise
    # creates a WebRTC peer with a hardcoded public Google STUN server on connect.
    # Disable that optional transport in this document before its bundle loads.
    b"window.RTCPeerConnection=undefined;"
    b"window.webkitRTCPeerConnection=undefined;"
    b"(function(){"
    b"var n=window.setInterval.bind(window);"
    b"window.setInterval=function(handler,timeout){"
    b"if(typeof handler!=='function'){return n.apply(this,arguments);}"
    b"var wrapped=function(){try{return handler.apply(this,arguments);}"
    b"catch(err){var msg=String((err&&err.message)||err);"
    b"if(msg.indexOf('lastActiveAt')!==-1){return;}"
    b"throw err;}};"
    b"var args=Array.prototype.slice.call(arguments);args[0]=wrapped;"
    b"return n.apply(this,args);};"
    b"})();" + VOICE_VIEWER_BRIDGE + b"</script>"
)


def build_vnc_redirect_url(
    workspace_id: str,
    viewer_client_id: str | None = None,
    intent_revision: int | None = None,
) -> str:
    """Return the Location for the KasmVNC client, with a safe WebSocket path.

    The URL carries no credentials; the ``desktop_auth`` cookie does. ``path``
    is query-encoded so the viewer association stays inside the KasmVNC
    WebSocket path instead of being parsed as another ``vnc.html``
    parameter. ``reconnect=false`` disables KasmVNC's iframe VDI
    auto-reconnect, which races the idle timer against a torn-down
    ``UI.rfb``.
    """
    ws_path = f"ws/desktop/{workspace_id}/"
    association: dict[str, str | int] = {}
    if viewer_client_id is not None and intent_revision is not None:
        association = {
            "viewer_client_id": viewer_client_id,
            "intent_revision": intent_revision,
        }
        ws_path += "?" + urlencode(association)
    query = urlencode(
        {
            "autoconnect": "true",
            "resize": "scale",
            "reconnect": "false",
            "enable_webrtc": "false",
            "clipboard_up": "true",
            "clipboard_down": "true",
            # OpenCuria owns trusted copy/paste, not Kasm's background reads.
            "clipboard_seamless": "false",
            "path": ws_path,
            **association,
        }
    )
    return f"/ws/desktop/{workspace_id}/vnc.html?{query}"


def inject_kasm_idle_guard(html: bytes) -> bytes:
    """Enforce WebSocket-only transport and guard the iframe's idle timer."""
    if b"data-opencuria-kasm-idle-guard" in html:
        return html
    lower = html.lower()
    head_idx = lower.find(b"<head")
    if head_idx != -1:
        gt = html.find(b">", head_idx)
        if gt != -1:
            insert_at = gt + 1
            return html[:insert_at] + _KASM_IDLE_GUARD_SCRIPT + html[insert_at:]
    close_idx = lower.find(b"</head>")
    if close_idx != -1:
        return html[:close_idx] + _KASM_IDLE_GUARD_SCRIPT + html[close_idx:]

    # vnc.html may omit an explicit head. Keep any standards-mode doctype
    # first, and place the script inside the root element when available.
    html_idx = lower.find(b"<html")
    if html_idx != -1:
        gt = html.find(b">", html_idx)
        if gt != -1:
            insert_at = gt + 1
            return html[:insert_at] + _KASM_IDLE_GUARD_SCRIPT + html[insert_at:]
    doctype_idx = lower.find(b"<!doctype")
    if doctype_idx != -1:
        gt = html.find(b">", doctype_idx)
        if gt != -1:
            insert_at = gt + 1
            return html[:insert_at] + _KASM_IDLE_GUARD_SCRIPT + html[insert_at:]
    return _KASM_IDLE_GUARD_SCRIPT + html


def _page_policy(nonce: str) -> bytes:
    """Return the policy of a viewer page: only its own scripts run.

    The page has the web app's origin, but shows what the workspace sends. The
    clients write some of it as HTML, so markup must never run as script there.
    """
    framed_by = " ".join(["'self'", *sorted(web_app_origins())])
    directives = (
        # The clients load modules, a worker and WebAssembly from their scripts.
        f"script-src 'nonce-{nonce}' 'strict-dynamic' 'wasm-unsafe-eval'",
        "worker-src 'self'",
        "object-src 'none'",
        "frame-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
        f"frame-ancestors {framed_by}",
    )
    return "; ".join(directives).encode()


def client_file_response(
    file: ClientFile, body: bytes
) -> tuple[list[list[bytes]], bytes]:
    """Return headers and body for a verified client file, never upstream's.

    Only pages are patched (idle guard, voice bridge and script nonces) and never
    cached, so a reload always picks up the current bridge.
    """
    policy: list[list[bytes]] = []
    if file.path.endswith(".html"):
        nonce = secrets.token_urlsafe(16)
        body = _SCRIPT_TAG_RE.sub(
            rb'<script nonce="%s"' % nonce.encode(), inject_kasm_idle_guard(body)
        )
        policy = [[b"content-security-policy", _page_policy(nonce)]]
        cache_control = b"no-store"
    else:
        cache_control = b"private, max-age=3600"
    headers = [
        [b"content-type", file.content_type.encode()],
        [b"content-length", str(len(body)).encode()],
        [b"cache-control", cache_control],
        [b"x-content-type-options", b"nosniff"],
        *policy,
    ]
    return headers, body


#: Failures of a client file read through the runner (besides its timeout).
_FETCH_ERRORS = (SocketIOError, OSError, ValueError, TypeError)


@dataclass(frozen=True)
class _Viewer:
    """An authenticated desktop viewer; ``fresh`` when a ticket was redeemed."""

    grant: EntryGrant
    fresh: bool

    @property
    def user_id(self) -> str:
        """The viewer's user, as the workspace access checks take it."""
        return str(self.grant.user_id)


@dataclass(frozen=True)
class _ClientRequest:
    """An HTTP request of the desktop client, after authorization."""

    scope: DesktopScope
    workspace_id: str
    rest_path: str
    query_string: str
    runner_sid: str
    cookie_header: str | None
    viewer_client: str


@sync_to_async
def _user_can_access_workspace(user_id: str, workspace_id: str) -> bool:
    """Return whether the user may use the workspace as an active member."""
    return get_runner_service().workspace_access.can_user_access_workspace(
        user_id, workspace_id, access=WorkspaceAccess.USE
    )


async def _viewer_lasts(grant: EntryGrant, workspace_id: str) -> bool:
    """Whether an open VNC stream's session lasts and may still use the workspace."""
    return await grant_lasts(
        grant.session, grant.user_id
    ) and await _user_can_access_workspace(str(grant.user_id), workspace_id)


async def _authenticate(
    scope: DesktopScope, workspace_id: str, rest_path: str, query_string: str
) -> _Viewer | None:
    """Return the viewer of a single-use ticket (entry page) or signed cookie.

    Both name the login session that asked for the ticket; once it ended,
    neither admits the viewer.
    """
    ticket = (parse_qs(query_string).get("ticket") or [None])[0]
    if ticket and scope["type"] == "http" and rest_path == "/":
        grant = await _redeem_ticket(ticket, workspace_id)
        if grant is not None and await grant_lasts(grant.session, grant.user_id):
            return _Viewer(grant, fresh=True)
    # A reloaded entry page keeps working while its cookie is valid.
    cookie_value = _get_cookie_from_scope(scope, _COOKIE_NAME)
    if cookie_value:
        grant = DESKTOP_TICKETS.read_cookie(cookie_value, workspace_id)
        if grant is not None and await grant_lasts(grant.session, grant.user_id):
            return _Viewer(grant, fresh=False)
    return None


def _auth_cookie(workspace_id: str, grant: EntryGrant) -> str:
    """Return the path-scoped HttpOnly cookie that authenticates later requests."""
    cookie_value = DESKTOP_TICKETS.issue_cookie(workspace_id, grant)
    # The proxy in front decides the scheme, not this request's scope.
    secure = "; Secure" if settings.DESKTOP_COOKIE_SECURE else ""
    return (
        f"{_COOKIE_NAME}={cookie_value}; "
        f"Path=/ws/desktop/{workspace_id}/; "
        f"Max-Age={DESKTOP_TICKETS.cookie_max_age}; "
        f"HttpOnly; SameSite=Lax{secure}"
    )


def _trusted_origin(scope: DesktopScope) -> bool:
    """Whether the viewer itself or the web app started the request."""
    headers = list(scope.get("headers", []))
    own = host_origin(dict(scope), headers)
    allowed = web_app_origins() | ({own} if own else set[str]())
    return origin_allowed(headers, allowed)


async def _authorized_target(
    scope: DesktopScope, send: Send, workspace_id: str, viewer: _Viewer
) -> DesktopProxyTarget | None:
    """Return the runner serving the viewer's desktop, or answer why not."""
    if not await _user_can_access_workspace(viewer.user_id, workspace_id):
        logger.warning(
            "desktop_proxy_access_denied",
            user_id=viewer.user_id,
            workspace_id=workspace_id,
        )
        await reject(scope, send, close_code=4004, status=404, body=b"Not Found")
        return None
    if not await desktop_workspace_available(workspace_id):
        await reject_unavailable_desktop(scope, send)
        return None
    try:
        target = await _get_desktop_proxy_target(workspace_id)
    except (ServiceUnavailableError, DatabaseError):
        await reject(
            scope,
            send,
            close_code=CLOSE_UNAVAILABLE,
            status=503,
            body=b"Desktop not reachable for a moment",
        )
        return None
    if target is None:
        logger.warning("desktop_proxy_no_session", workspace_id=workspace_id)
        await reject(
            scope, send, close_code=4004, status=404, body=b"No active desktop session"
        )
    return target


def _session_ended() -> ServerEvent:
    """Return the close message of a viewer whose session or access ended."""
    return {"type": "websocket.close", "code": SESSION_ENDED_CLOSE_CODE}


async def desktop_proxy_app(scope: DesktopScope, receive: Receive, send: Send) -> None:
    """ASGI application that proxies HTTP and WebSocket traffic to KasmVNC."""
    match = _PATH_RE.match(scope.get("path", ""))
    if not match:
        await reject(scope, send, close_code=4004, status=404, body=b"Not Found")
        return
    workspace_id = match.group("workspace_id")
    rest_path = match.group("rest")
    if not _trusted_origin(scope):
        logger.warning("desktop_proxy_foreign_origin", workspace_id=workspace_id)
        await reject(scope, send, close_code=4003, status=403, body=b"Forbidden")
        return
    query_string = scope.get("query_string", b"").decode("utf-8", errors="replace")
    viewer = await _authenticate(scope, workspace_id, rest_path, query_string)
    if viewer is None:
        await reject(scope, send, close_code=4001, status=401, body=b"Unauthorized")
        return
    target = await _authorized_target(scope, send, workspace_id, viewer)
    if target is None:
        return
    if scope["type"] == "websocket":
        grant, close = viewer.grant, _session_ended()
        lasts = partial(_viewer_lasts, grant, workspace_id)
        async with closed_when_ended(
            grant.user_id, lasts, send, close, workspace_id=workspace_id
        ) as guarded:
            await proxy_websocket(
                scope,
                receive,
                guarded,
                DesktopTarget(
                    workspace_id=workspace_id,
                    runner_sid=target["runner_sid"],
                    runner_id=target["runner_id"],
                    query_string=query_string,
                    user_id=viewer.user_id,
                ),
            )
    elif scope["type"] == "http":
        await _proxy_http(
            _ClientRequest(
                scope=scope,
                workspace_id=workspace_id,
                rest_path=rest_path,
                query_string=query_string,
                runner_sid=target["runner_sid"],
                cookie_header=(
                    _auth_cookie(workspace_id, viewer.grant) if viewer.fresh else None
                ),
                viewer_client=client_for_guest(target.get("guest_os")),
            ),
            send,
        )
    else:
        await send({"type": "http.response.start", "status": 400, "headers": []})
        await send({"type": "http.response.body", "body": b"Bad Request"})


async def _send_plain(send: Send, status: int, body: bytes) -> None:
    """Send a short text response."""
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [[b"content-type", b"text/plain"]],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _redirect_to_client(request: _ClientRequest, send: Send) -> None:
    """Send the entry redirect to vnc.html (and the auth cookie of a ticket).

    Always scale locally: ``resize=remote`` asks KasmVNC to send
    SetDesktopSize and would shrink/grow the real X11 framebuffer when
    switching between the chat mini viewer and fullscreen.
    """
    association = viewer_query(request.query_string)
    redirect_url = (
        build_vnc_redirect_url(request.workspace_id)
        if association is None
        else build_vnc_redirect_url(
            request.workspace_id,
            association["viewer_client_id"],
            association["intent_revision"],
        )
    )
    headers = [[b"location", redirect_url.encode()]]
    if request.cookie_header:
        headers.append([b"set-cookie", request.cookie_header.encode()])
    await send({"type": "http.response.start", "status": 302, "headers": headers})
    await send({"type": "http.response.body", "body": b""})


async def _client_file_body(request: _ClientRequest, file: ClientFile) -> bytes | int:
    """Return a pinned client file's bytes, or the gateway status of a failure.

    Failures are logged without their text: it may carry proxied request details.
    """
    body = cached_client_file(file)
    if body is not None:
        return body
    try:
        fetched = await _fetch_client_file(
            request.runner_sid, request.workspace_id, file
        )
    except SocketIOTimeoutError:
        logger.warning("desktop_http_proxy_timed_out")
        return 504
    except _FETCH_ERRORS:
        logger.warning("desktop_http_proxy_failed", exc_info=True, secret_safe=True)
        return 502
    if fetched is None:
        logger.warning(
            "desktop_client_file_integrity_failed",
            workspace_id=request.workspace_id,
            file=file.path,
        )
        return 502
    return fetched


async def _proxy_http(request: _ClientRequest, send: Send) -> None:
    """Serve the entry redirect and the pinned desktop client files."""
    if not await desktop_workspace_available(request.workspace_id):
        await reject_unavailable_desktop(request.scope, send)
        return
    if request.rest_path == "/":
        await _redirect_to_client(request, send)
        return
    if request.scope.get("method", "GET") != "GET":
        await _send_plain(send, 405, b"Method Not Allowed")
        return
    file = lookup_client_file(request.rest_path, request.viewer_client)
    if file is None:
        await _send_plain(send, 404, b"Not Found")
        return
    body = await _client_file_body(request, file)
    if isinstance(body, int):
        await _send_plain(send, body, _GATEWAY_BODIES[body])
        return
    headers, body = client_file_response(file, body)
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    await send({"type": "http.response.body", "body": body})


#: Bodies of the gateway failures a client file read answers.
_GATEWAY_BODIES = {502: b"Bad Gateway", 504: b"Gateway Timeout"}


async def _fetch_client_file(
    runner_sid: str, workspace_id: str, file: ClientFile
) -> bytes | None:
    """Read *file* from the workspace; None unless it is the pinned file."""
    request: runner_events.DesktopProxyHttpRequest = {
        "workspace_id": workspace_id,
        "path": f"/{file.path}",
    }
    response = await realtime.get_sio_server().call(
        runner_events.DESKTOP_PROXY_HTTP_REQUEST, request, to=runner_sid, timeout=15
    )
    if not is_object(response) or response.get("status") != 200:
        return None
    body = response.get("body", "")
    if not isinstance(body, str):
        return None
    if response.get("body_encoding") == "base64":
        body_bytes = base64.b64decode(body)
    else:
        body_bytes = body.encode()
    return body_bytes if accept_client_file(file, body_bytes) else None


def _get_cookie_from_scope(scope: DesktopScope, name: str) -> str | None:
    """Extract a cookie value from ASGI scope headers."""
    headers: Iterable[tuple[bytes, bytes]] = scope.get("headers", [])
    for header_name, header_value in headers:
        if header_name == b"cookie":
            cookie: SimpleCookie = SimpleCookie()
            cookie.load(header_value.decode("utf-8", errors="replace"))
            if name in cookie:
                return cookie[name].value
    return None


@sync_to_async
def _redeem_ticket(ticket: str, workspace_id: str) -> EntryGrant | None:
    """Redeem a single-use desktop ticket and return its grant."""
    return DESKTOP_TICKETS.redeem_ticket(ticket, workspace_id)


@sync_to_async
def _get_desktop_proxy_target(workspace_id: str) -> DesktopProxyTarget | None:
    """Resolve the active desktop state and online runner socket for a workspace.

    An invalid workspace id means no session.
    """
    try:
        return get_runner_service().desktop_sessions.get_desktop_proxy_target(
            workspace_id
        )
    except ValueError:
        return None
