"""ASGI reverse proxy for KasmVNC desktop sessions.

Routes ``/ws/desktop/{workspace_id}/`` to the KasmVNC server running
inside the workspace VM. HTTP requests serve the pinned KasmVNC web client
(``kasmvnc_client``): the viewer runs on the platform origin, so a workspace
can supply only byte-identical copies of its files, never its own HTML,
scripts, headers or redirects. WebSocket connections carry the VNC stream.

The viewer opens ``/ws/desktop/{workspace_id}/?ticket=…`` with a single-use
ticket (``desktop_tickets``). Redeeming it sets the path-scoped HttpOnly
``desktop_auth`` cookie that authenticates every later request. Access
tokens are never accepted in URLs, and query strings never reach the guest.
"""

from __future__ import annotations

import base64
import logging
import re
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlencode

from asgiref.sync import sync_to_async
from django.conf import settings
from socketio.exceptions import TimeoutError as SocketIOTimeoutError

from apps.runners.realtime.desktop_stream import (
    desktop_workspace_available,
    proxy_websocket,
    reject_unavailable_desktop,
    viewer_query,
)
from apps.runners.realtime.kasmvnc_client import (
    KASMVNC,
    ClientFile,
    accept_client_file,
    cached_client_file,
    client_for_guest,
    lookup_client_file,
)
from apps.runners.realtime.voice_viewer_bridge import VOICE_VIEWER_BRIDGE
from apps.runners.services.composition import get_runner_service
from apps.runners.services.desktop_tickets import (
    DESKTOP_COOKIE_MAX_AGE_SECONDS,
    issue_desktop_cookie,
    read_desktop_cookie,
    redeem_desktop_ticket,
)
from common import realtime
from common.generated import realtime_runner as runner_events

logger = logging.getLogger(__name__)

# Match /ws/desktop/<uuid>/<rest>
_PATH_RE = re.compile(r"^/ws/desktop/(?P<workspace_id>[0-9a-f\-]{36})(?P<rest>/.*)$")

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
    association = {}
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


def client_file_response(file: ClientFile, body: bytes) -> tuple[list, bytes]:
    """Return headers and body for a verified client file, never upstream's.

    Only vnc.html is patched (idle guard and voice bridge) and never cached,
    so a reload always picks up the current bridge.
    """
    if file.path == "vnc.html":
        body = inject_kasm_idle_guard(body)
        cache_control = b"no-store"
    else:
        cache_control = b"private, max-age=3600"
    headers = [
        [b"content-type", file.content_type.encode()],
        [b"content-length", str(len(body)).encode()],
        [b"cache-control", cache_control],
        [b"x-content-type-options", b"nosniff"],
    ]
    return headers, body


@sync_to_async
def _user_can_access_workspace(user_id: str, workspace_id: str) -> bool:
    """Return whether the user owns the workspace as an active member."""
    return get_runner_service().workspace_access.can_user_access_workspace(
        user_id, workspace_id
    )


async def desktop_proxy_app(scope, receive, send) -> None:
    """ASGI application that proxies HTTP and WebSocket traffic to KasmVNC."""
    path = scope.get("path", "")
    match = _PATH_RE.match(path)
    if not match:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4004})
        else:
            await send({"type": "http.response.start", "status": 404, "headers": []})
            await send({"type": "http.response.body", "body": b"Not Found"})
        return

    workspace_id = match.group("workspace_id")
    rest_path = match.group("rest")

    # --- Authenticate via a single-use ticket (entry page) OR signed cookie ---
    query_string = scope.get("query_string", b"").decode("utf-8", errors="replace")
    params = parse_qs(query_string)
    ticket = (params.get("ticket") or [None])[0]

    user_id_str = ""
    set_cookie = False  # Whether we need to set the auth cookie

    if ticket and scope["type"] == "http" and rest_path == "/":
        user_id = await _redeem_ticket(ticket, workspace_id)
        if user_id is not None:
            user_id_str = str(user_id)
            set_cookie = True
    if not user_id_str:
        # A reloaded entry page keeps working while its cookie is valid.
        cookie_value = _get_cookie_from_scope(scope, _COOKIE_NAME)
        if cookie_value:
            cookie_user_id = read_desktop_cookie(cookie_value, workspace_id)
            if cookie_user_id is not None:
                user_id_str = str(cookie_user_id)

    if not user_id_str:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4001})
        else:
            await send({"type": "http.response.start", "status": 401, "headers": []})
            await send({"type": "http.response.body", "body": b"Unauthorized"})
        return

    # --- Check workspace access and desktop availability ---
    if not await _user_can_access_workspace(user_id_str, workspace_id):
        logger.warning(
            "Desktop proxy denied workspace access (user=%s, workspace=%s)",
            user_id_str,
            workspace_id,
        )
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4004})
        else:
            await send({"type": "http.response.start", "status": 404, "headers": []})
            await send({"type": "http.response.body", "body": b"Not Found"})
        return

    if not await desktop_workspace_available(workspace_id):
        await reject_unavailable_desktop(scope, send)
        return

    proxy_target = await _get_desktop_proxy_target(workspace_id)
    if proxy_target is None:
        logger.warning(
            "Desktop proxy: no active session for workspace %s", workspace_id
        )
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4004})
        else:
            await send({"type": "http.response.start", "status": 404, "headers": []})
            await send(
                {
                    "type": "http.response.body",
                    "body": b"No active desktop session",
                }
            )
        return

    cookie_header = None
    if set_cookie:
        cookie_value = issue_desktop_cookie(workspace_id, int(user_id_str))
        cookie_path = f"/ws/desktop/{workspace_id}/"
        # The proxy in front decides the scheme, not this request's scope.
        secure = "; Secure" if settings.DESKTOP_COOKIE_SECURE else ""
        cookie_header = (
            f"{_COOKIE_NAME}={cookie_value}; "
            f"Path={cookie_path}; "
            f"Max-Age={DESKTOP_COOKIE_MAX_AGE_SECONDS}; "
            f"HttpOnly; SameSite=Lax{secure}"
        )

    if scope["type"] == "websocket":
        await proxy_websocket(
            scope,
            receive,
            send,
            workspace_id,
            proxy_target["runner_sid"],
            proxy_target["runner_id"],
            query_string,
            user_id=user_id_str,
        )
    elif scope["type"] == "http":
        await _proxy_http(
            scope,
            receive,
            send,
            proxy_target["runner_sid"],
            rest_path,
            workspace_id,
            query_string,
            cookie_header,
            client_for_guest(proxy_target.get("guest_os")),
        )
    else:
        await send({"type": "http.response.start", "status": 400, "headers": []})
        await send({"type": "http.response.body", "body": b"Bad Request"})


async def _send_plain(send, status: int, body: bytes) -> None:
    """Send a short text response."""
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [[b"content-type", b"text/plain"]],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _proxy_http(
    scope,
    receive,
    send,
    runner_sid,
    rest_path,
    workspace_id,
    query_string,
    cookie_header,
    viewer_client=KASMVNC,
) -> None:
    """Serve the entry redirect and the pinned desktop client files."""
    if not await desktop_workspace_available(workspace_id):
        await reject_unavailable_desktop(scope, send)
        return

    # If rest_path is just "/" redirect to the vnc.html page
    if rest_path == "/":
        # Always scale locally. ``resize=remote`` asks KasmVNC to send
        # SetDesktopSize and would shrink/grow the real X11 framebuffer
        # when switching between the chat mini viewer and fullscreen.
        association = viewer_query(query_string)
        redirect_url = build_vnc_redirect_url(workspace_id, **association)
        resp_headers = [[b"location", redirect_url.encode()]]
        if cookie_header:
            resp_headers.append([b"set-cookie", cookie_header.encode()])
        await send(
            {
                "type": "http.response.start",
                "status": 302,
                "headers": resp_headers,
            }
        )
        await send({"type": "http.response.body", "body": b""})
        return

    if scope.get("method", "GET") != "GET":
        await _send_plain(send, 405, b"Method Not Allowed")
        return
    file = lookup_client_file(rest_path, viewer_client)
    if file is None:
        await _send_plain(send, 404, b"Not Found")
        return

    body = cached_client_file(file)
    if body is None:
        try:
            body = await _fetch_client_file(runner_sid, workspace_id, file)
        except SocketIOTimeoutError:
            logger.error("Desktop HTTP proxy via runner timed out")
            await _send_plain(send, 504, b"Gateway Timeout")
            return
        except Exception:
            logger.error("Desktop HTTP proxy via runner failed")
            await _send_plain(send, 502, b"Bad Gateway")
            return
        if body is None:
            logger.warning(
                "Desktop viewer file failed its integrity check "
                "(workspace=%s, file=%s)",
                workspace_id,
                file.path,
            )
            await _send_plain(send, 502, b"Bad Gateway")
            return

    headers, body = client_file_response(file, body)
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    await send({"type": "http.response.body", "body": body})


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
    if not isinstance(response, dict) or response.get("status") != 200:
        return None
    body = response.get("body", "")
    if response.get("body_encoding") == "base64":
        body_bytes = base64.b64decode(body)
    elif isinstance(body, str):
        body_bytes = body.encode()
    else:
        body_bytes = bytes(body)
    return body_bytes if accept_client_file(file, body_bytes) else None


def _get_cookie_from_scope(scope: dict, name: str) -> str | None:
    """Extract a cookie value from ASGI scope headers."""
    for header_name, header_value in scope.get("headers", []):
        if header_name == b"cookie":
            cookie = SimpleCookie()
            cookie.load(header_value.decode("utf-8", errors="replace"))
            if name in cookie:
                return cookie[name].value
    return None


@sync_to_async
def _redeem_ticket(ticket: str, workspace_id: str) -> int | None:
    """Redeem a single-use desktop ticket and return its user ID."""
    return redeem_desktop_ticket(ticket, workspace_id)


@sync_to_async
def _get_desktop_proxy_target(workspace_id: str) -> dict | None:
    """Resolve the active desktop state and online runner socket for a workspace."""
    try:
        return get_runner_service().desktop_sessions.get_desktop_proxy_target(
            workspace_id
        )
    except Exception:
        return None
