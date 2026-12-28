"""Regression tests for the desktop ASGI proxy."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from asgiref.sync import sync_to_async
from django.db import OperationalError

from apps.accounts.auth_backends import get_auth_backend
from apps.organizations.models import MembershipRole
from apps.runners.realtime import kasmvnc_client
from apps.runners.realtime.desktop_proxy import (
    _get_desktop_proxy_target,
    _user_can_access_workspace,
    desktop_proxy_app,
    inject_kasm_idle_guard,
)
from apps.runners.realtime.desktop_stream import (
    ClientMessage,
    DesktopScope,
    ServerEvent,
)
from common.exceptions import ServiceUnavailableError
from common.session_watch import announce_changed_sharing, announce_ended_session
from common.tickets import DESKTOP_TICKETS, EntryGrant
from tests.apps.accounts.factories import login_grant
from tests.apps.runners.factories import create_member, create_user, take_away
from tests.support.rendered_logs import SECRET, rendered_logs

#: The viewer of the isolated proxy tests, whose session lasts (``_authorize``).
GRANT = EntryGrant(user_id=1, session="s:viewer")


@pytest.fixture(autouse=True)
def available_desktop_workspace(monkeypatch):
    """Existing isolated proxy tests model an available workspace."""
    for module in ("desktop_proxy", "desktop_stream"):
        monkeypatch.setattr(
            f"apps.runners.realtime.{module}.desktop_workspace_available",
            AsyncMock(return_value=True),
        )


TARGET = {
    "runner_sid": "runner-sid",
    "runner_id": "runner-id",
    "desktop_info": {"port": 6901},
}


@pytest.fixture(autouse=True)
def fresh_client_cache(monkeypatch):
    """Verified client files are cached per process; isolate each test."""
    monkeypatch.setattr(kasmvnc_client, "_VERIFIED", {})


@pytest.fixture
def pinned_client(monkeypatch) -> dict[str, bytes]:
    """A tiny pinned client; the proxy rules do not depend on real Kasm bytes."""
    files = {
        "vnc.html": b"<html><head></head><body>kasm</body></html>",
        "dist/main.bundle.js": b"/* kasm bundle */",
    }
    digests = {path: hashlib.sha256(body).hexdigest() for path, body in files.items()}
    monkeypatch.setattr(
        kasmvnc_client, "client_files", lambda client=kasmvnc_client.KASMVNC: digests
    )
    return files


@dataclass(frozen=True)
class _Admission:
    """Whether the viewer's session lasts and its user may use the workspace."""

    session: AsyncMock
    access: AsyncMock


def _authorize(monkeypatch) -> _Admission:
    """Admit the viewer; return what may end that."""
    admission = _Admission(AsyncMock(return_value=True), AsyncMock(return_value=True))
    monkeypatch.setattr(
        "apps.runners.realtime.desktop_proxy.grant_lasts", admission.session
    )
    monkeypatch.setattr(
        "apps.runners.realtime.desktop_proxy._user_can_access_workspace",
        admission.access,
    )
    monkeypatch.setattr(
        "apps.runners.realtime.desktop_proxy._get_desktop_proxy_target",
        AsyncMock(return_value=TARGET),
    )
    return admission


def _runner_sio(monkeypatch, answer) -> AsyncMock:
    sio = AsyncMock()
    sio.call = AsyncMock(return_value=answer)
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio)
    return sio


def _runner_answer(
    body: bytes, status: int = 200, headers: Sequence[tuple[str, str]] = ()
) -> dict[str, object]:
    return {
        "status": status,
        "headers": [list(header) for header in headers],
        "body": base64.b64encode(body).decode("ascii"),
        "body_encoding": "base64",
    }


def _scope(
    workspace_id: str,
    rest: str,
    *,
    query: bytes = b"",
    cookie: bool = True,
    method: str = "GET",
    kind: str = "http",
) -> DesktopScope:
    headers: list[tuple[bytes, bytes]] = []
    if cookie:
        value = DESKTOP_TICKETS.issue_cookie(str(workspace_id), GRANT)
        headers.append((b"cookie", f"desktop_auth={value}".encode()))
    return {
        "type": kind,
        "method": method,
        "path": f"/ws/desktop/{workspace_id}{rest}",
        "query_string": query,
        "headers": headers,
        "subprotocols": [],
    }


@dataclass(frozen=True)
class HttpAnswer:
    """The response an HTTP request of the proxy received."""

    kind: str
    status: int
    headers: dict[bytes, bytes]
    body: bytes


async def _call_http(scope: DesktopScope) -> HttpAnswer:
    """Execute the proxy app for a single HTTP request and collect its response."""
    events: list[ServerEvent] = []

    async def send(message: ServerEvent) -> None:
        events.append(message)

    await desktop_proxy_app(scope, AsyncMock(), send)
    start, body = events
    assert start["type"] == "http.response.start"
    assert body["type"] == "http.response.body"
    return HttpAnswer(
        start["type"],
        start["status"],
        dict(start["headers"]),
        body["body"],
    )


@pytest.mark.django_db(transaction=True)
async def test_proxy_access_is_limited_to_the_workspace_owner(
    workspace, organization, monkeypatch
):
    owner = create_member(organization, workspace.created_by)
    admin = create_member(organization, role=MembershipRole.ADMIN)
    member = create_member(organization)
    workspace_id = str(workspace.id)

    assert await _user_can_access_workspace(str(owner.id), workspace_id) is True
    for user_id, target in (
        (str(admin.id), workspace_id),
        (str(member.id), workspace_id),
        (str(create_user().id), workspace_id),
        ("not-a-user", workspace_id),
        (str(owner.id), "not-a-uuid"),
        (str(owner.id), str(uuid.uuid4())),
    ):
        assert await _user_can_access_workspace(user_id, target) is False
    proxy_http = AsyncMock()
    monkeypatch.setattr(
        "apps.runners.realtime.desktop_proxy._get_desktop_proxy_target",
        AsyncMock(return_value=TARGET),
    )
    monkeypatch.setattr("apps.runners.realtime.desktop_proxy._proxy_http", proxy_http)
    grant = await sync_to_async(login_grant)(member)
    ticket = DESKTOP_TICKETS.issue_ticket(str(workspace.id), grant)

    events = await _call_http(
        _scope(workspace_id, "/", cookie=False, query=f"ticket={ticket}".encode())
    )

    assert (events.status, events.body) == (404, b"Not Found")
    proxy_http.assert_not_awaited()


@pytest.mark.django_db(transaction=True)
async def test_proxy_target_needs_an_active_desktop_and_a_connected_runner(
    workspace, monkeypatch, settings
):
    from apps.runners.services.composition import get_runner_service

    workspace_id = str(workspace.id)
    state = get_runner_service().session_store.state
    monkeypatch.setattr(state, "desktop_reports", {})
    with pytest.raises(ServiceUnavailableError):
        await _get_desktop_proxy_target(workspace_id)
    state.desktop_reports[str(workspace.runner_id)] = workspace.runner.sid
    assert await _get_desktop_proxy_target(workspace_id) is None

    desktops = dict(state.desktops)
    desktops[workspace_id] = {"port": 6901}
    monkeypatch.setattr(state, "desktops", desktops)
    assert await _get_desktop_proxy_target(workspace_id) == {
        "runner_id": str(workspace.runner_id),
        "runner_sid": workspace.runner.sid,
        "desktop_info": {"port": 6901},
        "guest_os": "linux",
    }

    take_away(workspace.runner)
    with pytest.raises(ServiceUnavailableError):
        await _get_desktop_proxy_target(workspace_id)
    take_away(workspace.runner, seconds=settings.RUNNER_RECONNECT_GRACE_SECONDS)
    assert await _get_desktop_proxy_target(workspace_id) is None
    assert await _get_desktop_proxy_target("not-a-uuid") is None


@pytest.mark.parametrize(
    "failure", [ServiceUnavailableError("not told yet"), OperationalError("away")]
)
async def test_a_desktop_that_cannot_be_told_yet_is_refused_for_the_moment_only(
    monkeypatch, failure
):
    """Unlike a stopped desktop (404), so that a viewer goes on trying."""
    workspace_id = str(uuid.uuid4())
    _authorize(monkeypatch)
    monkeypatch.setattr(
        "apps.runners.realtime.desktop_proxy._get_desktop_proxy_target",
        AsyncMock(side_effect=failure),
    )

    page = await _call_http(_scope(workspace_id, "/vnc.html"))
    send = AsyncMock()
    await desktop_proxy_app(
        _scope(workspace_id, "/websockify", kind="websocket"), AsyncMock(), send
    )

    assert page.status == 503
    send.assert_awaited_once_with({"type": "websocket.close", "code": 4009})


async def test_proxy_target_lookup_bugs_are_not_reported_as_missing_sessions(
    monkeypatch,
):
    """Only an invalid id means "no session"; bugs surface."""
    from apps.runners.services.composition import get_runner_service

    monkeypatch.setattr(
        get_runner_service().desktop_sessions,
        "get_desktop_proxy_target",
        Mock(side_effect=KeyError("desktop_info")),
    )
    with pytest.raises(KeyError):
        await _get_desktop_proxy_target(str(uuid.uuid4()))


async def test_proxy_serves_only_verified_pinned_files_with_own_headers(
    monkeypatch, pinned_client
):
    """Workspace bytes reach the platform origin only as the pinned Kasm files."""
    workspace_id = str(uuid.uuid4())
    _authorize(monkeypatch)
    bundle = pinned_client["dist/main.bundle.js"]
    sio = _runner_sio(
        monkeypatch,
        _runner_answer(
            bundle,
            headers=[
                ("Set-Cookie", "desktop_auth=forged"),
                ("Content-Type", "text/html"),
                ("Location", "https://evil.example/"),
            ],
        ),
    )

    events = await _call_http(
        _scope(workspace_id, "/dist/main.bundle.js", query=b"ticket=x&token=y")
    )

    sio.call.assert_awaited_once_with(
        "desktop:proxy_http_request",
        {"workspace_id": workspace_id, "path": "/dist/main.bundle.js"},
        to="runner-sid",
        timeout=15,
    )
    assert events.status == 200
    headers = events.headers
    assert headers[b"content-type"] == b"text/javascript; charset=utf-8"
    assert headers[b"x-content-type-options"] == b"nosniff"
    assert headers[b"content-length"] == str(len(bundle)).encode()
    assert not {b"set-cookie", b"location"} & headers.keys()
    assert events.body == bundle

    # Verified bytes are cached by digest; other viewers never read them again.
    other = await _call_http(_scope(str(uuid.uuid4()), "/dist/main.bundle.js"))
    assert (other.status, other.body) == (200, bundle)
    sio.call.assert_awaited_once()


@pytest.mark.parametrize(
    "answer",
    [
        _runner_answer(b"<script>parent.localStorage</script>"),
        _runner_answer(b"/* kasm bundle */", status=302),
        _runner_answer(b"/* kasm bundle */", status=404),
        {"error": "Desktop connection unavailable"},
        None,
        # The contract's body is text; byte lists are never decoded.
        {"status": 200, "headers": [], "body": list(b"/* kasm bundle */")},
    ],
    ids=["tampered", "redirect", "missing", "error", "no-answer", "non-text-body"],
)
async def test_proxy_refuses_workspace_bytes_other_than_the_pinned_file(
    monkeypatch, pinned_client, answer
):
    _authorize(monkeypatch)
    _runner_sio(monkeypatch, answer)

    events = await _call_http(_scope(str(uuid.uuid4()), "/dist/main.bundle.js"))

    assert events.status == 502
    assert events.body == b"Bad Gateway"
    assert kasmvnc_client._VERIFIED == {}


async def test_a_failed_file_fetch_answers_502_and_logs_no_text(
    monkeypatch, pinned_client
):
    _authorize(monkeypatch)
    sio = _runner_sio(monkeypatch, None)
    sio.call.side_effect = OSError(f"runner answered {SECRET}")

    with rendered_logs() as logs:
        events = await _call_http(_scope(str(uuid.uuid4()), "/dist/main.bundle.js"))

    assert events.status == 502
    logs.assert_secret_safe("desktop_http_proxy_failed", error="OSError")


@pytest.mark.parametrize(
    ("rest", "method", "status"),
    [
        ("/evil.html", "GET", 404),
        ("/vnc.html.bak", "GET", 404),
        ("/api/get_frame_stats", "GET", 404),
        ("/vnc.html", "POST", 405),
    ],
)
async def test_proxy_never_asks_the_workspace_for_unpinned_requests(
    monkeypatch, pinned_client, rest, method, status
):
    _authorize(monkeypatch)
    sio = _runner_sio(monkeypatch, _runner_answer(b"anything"))

    events = await _call_http(_scope(str(uuid.uuid4()), rest, method=method))

    assert events.status == status
    sio.call.assert_not_awaited()


async def test_proxy_entry_redeems_ticket_into_cookie_and_credential_free_redirect(
    monkeypatch, settings
):
    """Mini and fullscreen viewers must never ask KasmVNC to resize X11."""
    settings.DESKTOP_COOKIE_SECURE = True
    workspace_id = str(uuid.uuid4())
    client_id = str(uuid.uuid4())
    _authorize(monkeypatch)
    ticket = DESKTOP_TICKETS.issue_ticket(str(workspace_id), GRANT)
    scope = _scope(
        workspace_id,
        "/",
        cookie=False,
        query=(
            f"ticket={ticket}&resize=remote&viewer_client_id={client_id}"
            "&intent_revision=3"
        ).encode(),
    )
    scope["scheme"] = "https"

    events = await _call_http(scope)

    assert events.kind == "http.response.start"
    assert events.status == 302
    headers = events.headers
    location = headers[b"location"].decode()
    assert "vnc.html" in location
    assert "ticket" not in location
    assert "token" not in location
    assert "resize=scale" in location
    assert "resize=remote" not in location
    assert "autoconnect=true" in location
    redirect_query = parse_qs(urlsplit(location).query)
    assert redirect_query["clipboard_up"] == ["true"]
    assert redirect_query["clipboard_down"] == ["true"]
    assert redirect_query["clipboard_seamless"] == ["false"]
    assert redirect_query["enable_webrtc"] == ["false"]
    assert "reconnect=false" in location
    assert redirect_query["path"] == [
        f"ws/desktop/{workspace_id}/?viewer_client_id={client_id}&intent_revision=3"
    ]
    cookie = headers[b"set-cookie"].decode()
    value = cookie.split(";", 1)[0].removeprefix("desktop_auth=")
    assert DESKTOP_TICKETS.read_cookie(value, workspace_id) == GRANT
    assert f"Path=/ws/desktop/{workspace_id}/" in cookie
    assert "HttpOnly" in cookie
    assert "Secure" in cookie

    replay = await _call_http(scope)
    assert replay.status == 401


@pytest.mark.parametrize(("secure", "scheme"), [(True, "http"), (False, "https")])
async def test_cookie_secure_flag_follows_the_public_url_not_the_request(
    monkeypatch, settings, secure, scheme
):
    """Behind the bundled proxy the request scope says http even for https."""
    settings.DESKTOP_COOKIE_SECURE = secure
    workspace_id = str(uuid.uuid4())
    _authorize(monkeypatch)
    _runner_sio(monkeypatch, _runner_answer(b"<html></html>"))
    ticket = DESKTOP_TICKETS.issue_ticket(str(workspace_id), GRANT)
    scope = _scope(workspace_id, "/", cookie=False, query=f"ticket={ticket}".encode())
    scope["scheme"] = scheme

    events = await _call_http(scope)

    cookie = events.headers[b"set-cookie"].decode()
    assert ("Secure" in cookie) is secure


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("credential", "rest", "kind"),
    [
        ("ticket", "/vnc.html", "http"),
        ("ticket", "/", "websocket"),
        ("token", "/", "http"),
        ("token", "/", "websocket"),
    ],
)
async def test_urls_carry_only_a_ticket_and_only_to_the_entry_page(
    request, monkeypatch, pinned_client, credential, rest, kind
):
    """Platform access tokens are never accepted where URLs leak them."""
    workspace_id = str(uuid.uuid4())
    _authorize(monkeypatch)
    if credential == "ticket":
        query = f"ticket={DESKTOP_TICKETS.issue_ticket(str(workspace_id), GRANT)}"
    else:
        user = request.getfixturevalue("user")
        tokens = await sync_to_async(get_auth_backend().generate_tokens)(user)
        query = f"token={tokens.access_token}"
    sent: list[Mapping[str, object]] = []

    async def send(message: ServerEvent) -> None:
        sent.append(message)

    await desktop_proxy_app(
        _scope(workspace_id, rest, cookie=False, kind=kind, query=query.encode()),
        AsyncMock(),
        send,
    )

    if kind == "http":
        assert sent[0]["status"] == 401
    else:
        assert sent == [{"type": "websocket.close", "code": 4001}]


@pytest.mark.parametrize(
    ("origin", "host", "allowed"),
    [
        (None, b"opencuria.test", True),
        (b"https://opencuria.test", b"opencuria.test", True),
        # The web app's origin (PUBLIC_URL) behind a proxy that rewrote Host.
        (b"http://127.0.0.1:5173", b"127.0.0.1:8000", True),
        # A web preview on the same site, a foreign site, an opaque origin.
        (b"https://k3x7.opencuria.test", b"opencuria.test", False),
        (b"http://opencuria.test:8101", b"opencuria.test", False),
        (b"https://evil.example", b"opencuria.test", False),
        (b"null", b"opencuria.test", False),
    ],
)
async def test_websockets_with_the_cookie_only_come_from_the_viewer_or_web_app(
    monkeypatch, settings, origin, host, allowed
):
    """SameSite=Lax sends desktop_auth from same-site previews: Origin decides."""
    settings.PUBLIC_URL = "http://127.0.0.1:5173"
    workspace_id = str(uuid.uuid4())
    _authorize(monkeypatch)
    proxied = AsyncMock()
    monkeypatch.setattr("apps.runners.realtime.desktop_proxy.proxy_websocket", proxied)
    scope = _scope(workspace_id, "/", kind="websocket")
    headers = list(scope.get("headers", []))
    headers += [(b"host", host), (b"x-forwarded-proto", b"https")]
    if origin is not None:
        headers.append((b"origin", origin))
    scope["headers"] = headers
    sent: list[Mapping[str, object]] = []

    async def send(message: ServerEvent) -> None:
        sent.append(message)

    await desktop_proxy_app(scope, AsyncMock(), send)

    assert proxied.await_count == (1 if allowed else 0)
    if not allowed:
        assert sent == [{"type": "websocket.close", "code": 4003}]


def test_viewer_guard_is_injected_once_before_the_kasm_bundle():
    """The guard also disables public STUN before KasmVNC loads."""
    original = (
        b"<html><head lang='en'><script src=\"dist/main.bundle.js\"></script>"
        b"</head></html>"
    )
    patched = inject_kasm_idle_guard(original)

    assert patched.startswith(b"<html><head lang='en'>")
    assert inject_kasm_idle_guard(patched) == patched
    assert patched.index(b"window.RTCPeerConnection=undefined;") < patched.index(
        b'<script src="dist/main.bundle.js"'
    )
    headless = inject_kasm_idle_guard(b"<!doctype html><html><body>vnc</body></html>")
    guard = headless.index(b"data-opencuria-kasm-idle-guard")
    assert headless.index(b"<!doctype html>") < guard < headless.index(b"<body>")


async def test_proxy_vnc_html_injects_idle_guard(monkeypatch, pinned_client):
    _authorize(monkeypatch)
    _runner_sio(monkeypatch, _runner_answer(pinned_client["vnc.html"]))

    events = await _call_http(_scope(str(uuid.uuid4()), "/vnc.html"))

    body = events.body
    header_map = events.headers
    assert events.status == 200
    assert b"data-opencuria-kasm-idle-guard" in body
    assert header_map[b"content-length"] == str(len(body)).encode()
    assert header_map[b"content-type"] == b"text/html; charset=utf-8"
    assert header_map[b"cache-control"] == b"no-store"


@pytest.mark.parametrize("path", ["/vnc.html", "/index.html"])
async def test_only_the_scripts_of_a_viewer_page_run(monkeypatch, settings, path):
    """The clients write what a workspace sends as HTML, on the web app's origin."""
    settings.PUBLIC_URL = "https://app.test"
    settings.CSRF_TRUSTED_ORIGINS = []
    page = b"<html><head><script src=a.js></script></head><body>kasm</body></html>"
    digest = hashlib.sha256(page).hexdigest()
    monkeypatch.setattr(
        kasmvnc_client,
        "client_files",
        lambda client=kasmvnc_client.KASMVNC: {path[1:]: digest},
    )
    _authorize(monkeypatch)
    _runner_sio(monkeypatch, _runner_answer(page))

    first, second = [
        await _call_http(_scope(str(uuid.uuid4()), path)) for _ in range(2)
    ]

    policy = first.headers[b"content-security-policy"].decode()
    directives = dict(
        directive.strip().split(" ", 1) for directive in policy.split(";")
    )
    sources = directives["script-src"].split()
    nonce = sources[0].removeprefix("'nonce-").removesuffix("'")
    # Neither inline handlers nor scripts of the platform's own origin run.
    assert sources[1:] == ["'strict-dynamic'", "'wasm-unsafe-eval'"]
    assert first.body.count(b"<script") == 2
    assert first.body.count(f'<script nonce="{nonce}"'.encode()) == 2
    assert policy != second.headers[b"content-security-policy"].decode()
    assert first.headers[b"cache-control"] == b"no-store"
    for name in ("object-src", "frame-src", "base-uri", "form-action"):
        assert directives[name] == "'none'"
    assert directives["frame-ancestors"] == "'self' https://app.test"


async def test_windows_desktops_serve_only_the_pinned_novnc_client(monkeypatch):
    """QEMU displays (Windows) use upstream noVNC; Kasm files are never served."""
    novnc = {
        "vnc.html": b"<html><head></head><body>novnc</body></html>",
        "core/rfb.js": b"/* novnc rfb */",
    }
    kasm = {"dist/main.bundle.js": b"/* kasm bundle */"}

    def files(client=kasmvnc_client.KASMVNC):
        source = novnc if client == kasmvnc_client.NOVNC else kasm
        return {path: hashlib.sha256(body).hexdigest() for path, body in source.items()}

    monkeypatch.setattr(kasmvnc_client, "client_files", files)
    _authorize(monkeypatch)
    monkeypatch.setattr(
        "apps.runners.realtime.desktop_proxy._get_desktop_proxy_target",
        AsyncMock(return_value={**TARGET, "guest_os": "windows"}),
    )
    sio = _runner_sio(monkeypatch, _runner_answer(novnc["core/rfb.js"]))

    events = await _call_http(_scope(str(uuid.uuid4()), "/core/rfb.js"))
    assert (events.status, events.body) == (200, novnc["core/rfb.js"])

    sio.call.reset_mock()
    refused = await _call_http(_scope(str(uuid.uuid4()), "/dist/main.bundle.js"))
    assert refused.status == 404
    sio.call.assert_not_awaited()


@pytest.mark.django_db(transaction=True)
async def test_tickets_and_cookies_end_with_their_login_session(monkeypatch, user):
    """Signing out locks the viewer at once; the user's other devices stay in."""
    from apps.accounts.services.sessions import LoginSessionService

    workspace_id = str(uuid.uuid4())
    monkeypatch.setattr(
        "apps.runners.realtime.desktop_proxy._user_can_access_workspace",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        "apps.runners.realtime.desktop_proxy._get_desktop_proxy_target",
        AsyncMock(return_value=TARGET),
    )
    proxy_http = AsyncMock()
    monkeypatch.setattr("apps.runners.realtime.desktop_proxy._proxy_http", proxy_http)
    grant = await sync_to_async(login_grant)(user)
    other_device = await sync_to_async(login_grant)(user)
    ticket = DESKTOP_TICKETS.issue_ticket(workspace_id, grant)

    async def status(scope: DesktopScope) -> int | None:
        """The refusal's status, None when the request reached the desktop."""
        sent: list[ServerEvent] = []

        async def send(message: ServerEvent) -> None:
            sent.append(message)

        before = proxy_http.await_count
        await desktop_proxy_app(scope, AsyncMock(), send)
        if proxy_http.await_count > before:
            return None
        start = sent[0]
        assert start["type"] == "http.response.start"
        return start["status"]

    def with_cookie(viewer: EntryGrant) -> DesktopScope:
        scope = _scope(workspace_id, "/vnc.html", cookie=False)
        value = DESKTOP_TICKETS.issue_cookie(workspace_id, viewer)
        scope["headers"] = [(b"cookie", f"desktop_auth={value}".encode())]
        return scope

    assert await status(with_cookie(grant)) is None
    session_id = uuid.UUID(grant.session.removeprefix("s:"))
    await sync_to_async(LoginSessionService().end)(user, session_id)

    assert await status(with_cookie(grant)) == 401
    entry = _scope(workspace_id, "/", cookie=False, query=f"ticket={ticket}".encode())
    assert await status(entry) == 401
    assert await status(with_cookie(other_device)) is None


@pytest.mark.parametrize("ends", ["session", "access"])
async def test_the_vnc_stream_closes_when_its_session_or_access_ends(monkeypatch, ends):
    """The stream also goes without the viewer parameters that renew a lease."""
    workspace_id = str(uuid.uuid4())
    admission = _authorize(monkeypatch)
    accepted = asyncio.Event()

    async def proxy_websocket(scope, receive, send, target) -> None:
        await send({"type": "websocket.accept"})
        accepted.set()
        while (await receive())["type"] != "websocket.disconnect":
            continue
        await send({"type": "websocket.send", "text": "late frame"})

    monkeypatch.setattr(
        "apps.runners.realtime.desktop_proxy.proxy_websocket", proxy_websocket
    )
    inbox: asyncio.Queue[ClientMessage] = asyncio.Queue()
    sent: list[Mapping[str, object]] = []

    async def send(message: ServerEvent) -> None:
        sent.append(message)
        if message["type"] == "websocket.close":
            inbox.put_nowait({"type": "websocket.disconnect", "code": 4401})

    viewer = asyncio.create_task(
        desktop_proxy_app(_scope(workspace_id, "/", kind="websocket"), inbox.get, send)
    )
    await asyncio.wait_for(accepted.wait(), 5)

    if ends == "session":
        admission.session.return_value = False
        announce_ended_session(GRANT.user_id)
    else:
        admission.access.return_value = False
        announce_changed_sharing(workspace_id)
    await asyncio.wait_for(viewer, 5)

    assert sent == [
        {"type": "websocket.accept"},
        {"type": "websocket.close", "code": 4401},
    ]
