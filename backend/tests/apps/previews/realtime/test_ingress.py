"""The preview ingress end to end: login, origin checks, forwarding, policy.

A real local aiohttp server plays the workspace process; the gateway core
resolves it through runner doubles, so only the runner transport is fake.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from asgiref.sync import sync_to_async
from typing_extensions import override

from apps.accounts.services.sessions import LoginSessionService
from apps.gateway.proxy import ASGIMessage
from apps.gateway.services.backends import WorkspaceBackendService
from apps.harness.access.base import ExecResult, WorkspaceByteStream
from apps.previews.policy import bridge_tag
from apps.previews.realtime import ingress
from apps.previews.services import PreviewService
from common.session_watch import announce_changed_sharing
from common.tickets import PREVIEW_TICKETS, EntryGrant
from common.workspace_sharing import WorkspaceAccess, WorkspaceSharing
from config import routing
from tests.apps.accounts.factories import login_grant
from tests.apps.gateway.backend_fixtures import FakeRunners, listening, process
from tests.apps.gateway.upstream_fixtures import SocketStream
from tests.apps.previews.conftest import (
    PUBLIC_URL,
    PreviewWorld,
    build_preview_world,
    share,
)
from tests.support.database_outage import take_database_away

pytestmark = pytest.mark.django_db(transaction=True)

#: The backend's ASGI router, typed as the apps it mounts are.
ROUTER: routing.ASGIApp = routing.application


class LocalWorkspace:
    """The workspace shell: the process listens on a real local port."""

    def __init__(self, port: int) -> None:
        self.port = port

    def exec_wait(self, command, workdir="/workspace", env=None, timeout=None):
        sockets = f'LISTEN 0 511 *:{self.port} *:* users:(("node",pid=1201,fd=19))\n'
        return _ready(ExecResult(0, listening("1200 1200\n1201 1200\n", sockets)))

    def open_tcp(self, host, port, timeout=None) -> Awaitable[WorkspaceByteStream]:
        async def connect() -> WorkspaceByteStream:
            reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
            return SocketStream(reader, writer)

        return connect()


async def _ready(value):
    return value


class OwnerRunners(FakeRunners):
    """Runner doubles where *owner* owns the workspace.

    Other members get *shared* (None: the workspace is private).
    """

    def __init__(
        self, owner_id: int, *processes: Any, shared: WorkspaceAccess | None = None
    ) -> None:
        super().__init__(*processes)
        self.owner_id = owner_id
        self.shared = shared

    @override
    def has_active_access(
        self,
        user_id: int,
        workspace_id: uuid.UUID,
        /,
        *,
        organization_id: uuid.UUID,
        access: WorkspaceAccess,
    ) -> bool:
        self.access_checks.append((user_id, workspace_id, organization_id, access))
        level = WorkspaceAccess.OWNER if user_id == self.owner_id else self.shared
        return level is not None and level.allows(access)


@pytest.fixture
async def world() -> PreviewWorld:
    return await sync_to_async(build_preview_world)()


@pytest.fixture
def runners(world) -> OwnerRunners:
    """The runner doubles the gateway core checks every request with."""
    return OwnerRunners(world.owner.id, process("web"))


@pytest.fixture
def core(monkeypatch, runners, workspace_process) -> WorkspaceBackendService:
    """The real gateway core over runner doubles and the local process."""
    workspace = LocalWorkspace(workspace_process.port)

    async def accessor(_workspace_id):
        return workspace

    service = WorkspaceBackendService(
        runners=lambda: runners, accessor_factory=accessor
    )
    monkeypatch.setattr(ingress, "get_backend_service", lambda: service)
    return service


def cookie_for(world: PreviewWorld, user=None) -> bytes:
    value = PREVIEW_TICKETS.issue_cookie(world.key, world.grant(user))
    return f"__Host-opencuria_preview={value}".encode()


async def call(
    host: str,
    path: str = "/",
    *,
    query: bytes = b"",
    headers: list[tuple[bytes, bytes]] | None = None,
    method: str = "GET",
) -> list[ASGIMessage]:
    inbox: asyncio.Queue[ASGIMessage] = asyncio.Queue()
    inbox.put_nowait({"type": "http.request", "body": b"", "more_body": False})
    sent: list[ASGIMessage] = []

    async def send(message: ASGIMessage) -> None:
        sent.append(message)

    scope: ASGIMessage = {
        "type": "http",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query,
        "headers": [(b"host", host.encode()), *(headers or [])],
    }
    await ROUTER(scope, inbox.get, send)
    return sent


def answer(sent: list[ASGIMessage]) -> tuple[int, dict[bytes, bytes], bytes]:
    start = sent[0]
    body = b"".join(m.get("body", b"") for m in sent[1:])
    return start["status"], dict(start["headers"]), body


NAVIGATE = [(b"sec-fetch-mode", b"navigate"), (b"sec-fetch-dest", b"document")]
ENFORCED = {
    b"x-robots-tag": b"noindex, nofollow, noarchive, nosnippet",
    b"referrer-policy": b"no-referrer",
}


def assert_enforced(headers: dict[bytes, bytes]) -> None:
    for name, value in ENFORCED.items():
        assert headers[name] == value
    assert headers[b"content-security-policy"] == (
        f"frame-ancestors 'self' {PUBLIC_URL}".encode()
    )


async def test_unknown_preview_hosts_answer_not_found(world):
    status, headers, body = answer(await call("unknownkey234567.preview.oc.test"))
    assert status == 404
    assert json.loads(body)["code"] == "preview_not_found"
    assert headers[b"x-robots-tag"] == ENFORCED[b"x-robots-tag"]


async def test_a_page_loads_by_itself_once_the_database_is_back(world, monkeypatch):
    """A browser never repeats a navigation, so the page asks for it."""
    take_database_away(monkeypatch)

    status, headers, body = answer(await call(world.host, "/todos", headers=NAVIGATE))
    assert (status, headers[b"retry-after"]) == (503, b"5")
    assert headers[b"content-type"].startswith(b"text/html")
    assert b'<meta http-equiv="refresh" content="5">' in body
    assert b"The database is not available. Try again." in body

    status, headers, body = answer(await call(world.host, "/api/todos"))
    assert (status, headers[b"retry-after"]) == (503, b"5")
    assert json.loads(body)["code"] == "database_unavailable"


async def test_preview_hosts_never_reach_opencuria_paths(world):
    """/api on a preview host is the workspace app's path, never OpenCuria's."""
    status, _, body = answer(await call(world.host, "/api/v1/health/"))
    assert status == 401
    assert json.loads(body)["code"] == "preview_login"


async def test_robots_and_the_bridge_are_served_by_the_ingress(world):
    status, headers, body = answer(await call(world.host, "/robots.txt"))
    assert (status, body) == (200, b"User-agent: *\nDisallow: /\n")
    assert_enforced(headers)
    status, headers, body = answer(await call(world.host, "/__opencuria/bridge.js"))
    assert status == 200
    assert headers[b"content-type"].startswith(b"text/javascript")
    assert f'var WEB_ORIGIN = "{PUBLIC_URL}";'.encode() in body
    status, _, _ = answer(await call(world.host, "/__opencuria/other"))
    assert status == 404


async def test_navigations_without_login_go_to_the_web_app_and_back(world):
    sent = await call(world.host, "/todos", query=b"filter=open", headers=NAVIGATE)
    status, headers, _ = answer(sent)
    assert status == 302
    assert headers[b"location"] == (
        f"{PUBLIC_URL}/preview/{world.key}?path=%2Ftodos%3Ffilter%3Dopen".encode()
    )
    fetch = await call(world.host, "/api/todos", headers=[(b"sec-fetch-mode", b"cors")])
    status, headers, body = answer(fetch)
    assert status == 401
    assert json.loads(body)["code"] == "preview_login"
    assert_enforced(headers)


async def test_a_ticket_logs_in_once_with_a_host_only_cookie(world):
    entry = await sync_to_async(PreviewService().entry)(
        world.key, "/todos", grant=world.grant(), organization_id=world.org.id
    )
    url = urlsplit(entry.url)
    status, headers, _ = answer(
        await call(world.host, url.path, query=url.query.encode(), headers=NAVIGATE)
    )
    assert status == 302
    assert headers[b"location"] == b"/__opencuria/auth?path=%2Ftodos&checked=1"
    cookie = headers[b"set-cookie"].decode()
    assert cookie.startswith("__Host-opencuria_preview=")
    assert "; Path=/;" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie
    assert "Secure" in cookie
    assert "Domain" not in cookie
    assert_enforced(headers)

    # The same ticket again: expired, with a way back through the web app.
    status, headers, body = answer(
        await call(world.host, url.path, query=url.query.encode(), headers=NAVIGATE)
    )
    assert status == 403
    assert headers[b"content-type"].startswith(b"text/html")
    assert b"This preview link has expired." in body
    assert f"{PUBLIC_URL}/preview/{world.key}?path=%2Ftodos".encode() in body
    # A browser that is logged in already just goes on.
    logged_in = [*NAVIGATE, (b"cookie", cookie.split(";")[0].encode())]
    status, headers, _ = answer(
        await call(world.host, url.path, query=url.query.encode(), headers=logged_in)
    )
    assert (status, headers[b"location"]) == (302, b"/todos")
    check = b"path=%2Ftodos&checked=1"
    status, headers, _ = answer(
        await call(world.host, "/__opencuria/auth", query=check, headers=logged_in)
    )
    assert (status, headers[b"location"]) == (302, b"/todos")
    # A browser that dropped the cookie gets told, not sent round again.
    status, _, body = answer(
        await call(world.host, "/__opencuria/auth", query=check, headers=NAVIGATE)
    )
    assert status == 403
    assert b"did not keep the preview&#x27;s login" in body


async def test_tickets_of_others_and_foreign_redirects_get_nowhere(world):
    stranger = PREVIEW_TICKETS.issue_ticket(world.key, world.grant(world.stranger))
    status, _, _ = answer(
        await call(
            world.host,
            "/__opencuria/auth",
            query=f"ticket={stranger}".encode(),
            headers=NAVIGATE,
        )
    )
    assert status == 404
    ticket = PREVIEW_TICKETS.issue_ticket(world.key, world.grant())
    status, headers, _ = answer(
        await call(
            world.host,
            "/__opencuria/auth",
            query=f"ticket={ticket}&path=//evil.example".encode(),
        )
    )
    assert (status, headers[b"location"]) == (
        302,
        b"/__opencuria/auth?path=%2F&checked=1",
    )


async def test_requests_reach_the_process_as_its_own_local_calls(
    world, core, workspace_process
):
    status, headers, body = answer(
        await call(
            world.host,
            "/echo",
            query=b"page=2",
            headers=[
                (b"origin", f"https://{world.host}".encode()),
                (b"cookie", b"theme=dark; " + cookie_for(world) + b"; csrftoken=c"),
                (b"x-forwarded-host", b"spoofed.example"),
            ],
        )
    )
    assert status == 200
    assert json.loads(body) == {"ok": True}
    assert_enforced(headers)
    seen = {k.lower(): v for k, v in workspace_process.requests[-1]["headers"].items()}
    assert workspace_process.requests[-1]["path_qs"] == "/echo?page=2"
    port = workspace_process.port
    assert seen["host"] == f"localhost:{port}"
    assert seen["origin"] == f"http://localhost:{port}"
    # Only the preview login goes: the app's own CSRF cookie stays.
    assert seen["cookie"] == "theme=dark; csrftoken=c"
    assert seen["x-forwarded-host"] == world.host
    assert seen["x-forwarded-proto"] == "https"


async def test_foreign_origins_and_other_users_are_refused(world, core):
    foreign = await call(
        world.host,
        "/echo",
        headers=[(b"origin", b"https://evil.example"), (b"cookie", cookie_for(world))],
        method="POST",
    )
    assert answer(foreign)[0] == 403
    sibling = await call(
        world.host,
        "/echo",
        headers=[
            (b"origin", b"https://otherkey23456789.preview.oc.test"),
            (b"cookie", cookie_for(world)),
        ],
    )
    assert answer(sibling)[0] == 403
    embedded = await call(
        world.host,
        "/echo",
        headers=[
            (b"cookie", cookie_for(world)),
            (b"sec-fetch-site", b"same-site"),
            (b"sec-fetch-mode", b"no-cors"),
        ],
    )
    assert answer(embedded)[0] == 403
    stranger = await call(
        world.host, "/echo", headers=[(b"cookie", cookie_for(world, world.stranger))]
    )
    assert answer(stranger)[0] == 404


async def test_members_open_previews_shared_with_them_until_unshared(
    world, runners, core
):
    member = world.stranger
    await sync_to_async(share)(world, WorkspaceSharing.PREVIEWS)
    runners.shared = WorkspaceAccess.PREVIEWS
    ticket = PREVIEW_TICKETS.issue_ticket(world.key, world.grant(member))
    status, headers, _ = answer(
        await call(
            world.host,
            "/__opencuria/auth",
            query=f"ticket={ticket}".encode(),
            headers=NAVIGATE,
        )
    )
    assert status == 302
    assert headers[b"set-cookie"].startswith(b"__Host-opencuria_preview=")

    requests = [(b"cookie", cookie_for(world, member))]
    status, _, body = answer(await call(world.host, "/echo", headers=requests))
    assert (status, json.loads(body)) == (200, {"ok": True})
    assert runners.access_checks[-1] == (
        member.id,
        world.workspace.id,
        world.org.id,
        WorkspaceAccess.PREVIEWS,
    )

    # Revoking the share ends the login at the next request and ticket.
    await sync_to_async(share)(world, WorkspaceSharing.PRIVATE)
    runners.shared = None
    assert answer(await call(world.host, "/echo", headers=requests))[0] == 404
    ticket = PREVIEW_TICKETS.issue_ticket(world.key, world.grant(member))
    status, _, _ = answer(
        await call(
            world.host,
            "/__opencuria/auth",
            query=f"ticket={ticket}".encode(),
            headers=NAVIGATE,
        )
    )
    assert status == 404


async def test_pages_get_the_bridge_and_the_previews_framing_rules(
    world, core, workspace_process
):
    status, headers, body = answer(
        await call(
            world.host,
            "/page",
            headers=[
                *NAVIGATE,
                (b"cookie", cookie_for(world)),
                (b"accept-encoding", b"gzip, br"),
            ],
        )
    )
    assert status == 200
    assert b"<head>" + bridge_tag(workspace_process.port) + b"<title>" in body
    assert b"x-frame-options" not in headers
    assert headers[b"set-cookie"] == b"app=1; Path=/"
    assert b"content-length" not in headers
    assert_enforced(headers)
    seen = {k.lower() for k in workspace_process.requests[-1]["headers"]}
    assert "accept-encoding" not in seen


async def test_websockets_need_the_cookie_and_the_previews_origin(
    world, core, workspace_process
):
    async def socket(headers):
        inbox: asyncio.Queue[ASGIMessage] = asyncio.Queue()
        inbox.put_nowait({"type": "websocket.connect"})
        sent: list[ASGIMessage] = []

        async def send(message: ASGIMessage) -> None:
            sent.append(message)
            if message["type"] == "websocket.accept":
                inbox.put_nowait({"type": "websocket.receive", "text": "hi"})
            elif message["type"] == "websocket.send":
                inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})

        scope: ASGIMessage = {
            "type": "websocket",
            "scheme": "wss",
            "path": "/socket",
            "raw_path": b"/socket",
            "query_string": b"",
            "headers": [(b"host", world.host.encode()), *headers],
            "subprotocols": ["chat"],
            "extensions": {"websocket.http.response": {}},
        }
        await asyncio.wait_for(ROUTER(scope, inbox.get, send), 5)
        return sent

    own = [
        (b"origin", f"https://{world.host}".encode()),
        (b"cookie", cookie_for(world)),
    ]
    sent = await socket(own)
    assert sent[0]["type"] == "websocket.accept"
    assert {"type": "websocket.send", "text": "echo:hi"} in sent
    seen = {k.lower(): v for k, v in workspace_process.requests[-1]["headers"].items()}
    assert seen["origin"] == f"http://localhost:{workspace_process.port}"

    for headers in (
        [(b"origin", f"https://{world.host}".encode())],
        [(b"origin", b"https://evil.example"), (b"cookie", cookie_for(world))],
    ):
        refused = await socket(headers)
        assert refused[0]["type"] == "websocket.http.response.start"
        assert refused[0]["status"] in (401, 403)


async def test_signing_out_ends_the_previews_login_on_this_device_only(world, core):
    other_device = await sync_to_async(login_grant)(world.owner)
    other_cookie = PREVIEW_TICKETS.issue_cookie(world.key, other_device)
    requests = [(b"cookie", cookie_for(world))]
    assert answer(await call(world.host, "/echo", headers=requests))[0] == 200

    await sync_to_async(LoginSessionService().end)(world.owner, _id(world.grant()))

    status, headers, _ = answer(
        await call(world.host, "/todos", headers=[*NAVIGATE, *requests])
    )
    assert status == 302
    assert headers[b"location"].startswith(PUBLIC_URL.encode())
    status, _, body = answer(await call(world.host, "/echo", headers=requests))
    assert (status, json.loads(body)["code"]) == (401, "preview_login")
    other = [(b"cookie", f"__Host-opencuria_preview={other_cookie}".encode())]
    assert answer(await call(world.host, "/echo", headers=other))[0] == 200


@pytest.mark.parametrize("ends", ["session", "access"])
async def test_open_websockets_close_when_their_session_or_access_ends(
    world, core, runners, ends
):
    inbox: asyncio.Queue[ASGIMessage] = asyncio.Queue()
    inbox.put_nowait({"type": "websocket.connect"})
    sent: list[ASGIMessage] = []
    accepted = asyncio.Event()

    async def send(message: ASGIMessage) -> None:
        sent.append(message)
        if message["type"] == "websocket.accept":
            accepted.set()
        elif message["type"] == "websocket.close":
            inbox.put_nowait({"type": "websocket.disconnect", "code": 4401})

    scope: ASGIMessage = {
        "type": "websocket",
        "scheme": "wss",
        "path": "/socket",
        "raw_path": b"/socket",
        "query_string": b"",
        "headers": [
            (b"host", world.host.encode()),
            (b"origin", f"https://{world.host}".encode()),
            (b"cookie", cookie_for(world)),
        ],
        "subprotocols": [],
        "extensions": {"websocket.http.response": {}},
    }

    async def serve() -> None:
        await ROUTER(scope, inbox.get, send)

    proxy = asyncio.create_task(serve())
    await asyncio.wait_for(accepted.wait(), 5)

    if ends == "session":
        await sync_to_async(LoginSessionService().end)(world.owner, _id(world.grant()))
    else:
        runners.owner_id = -1
        announce_changed_sharing(str(world.workspace.id))

    await asyncio.wait_for(proxy, 5)
    assert {"type": "websocket.close", "code": 4401} in sent


def _id(grant: EntryGrant) -> uuid.UUID:
    """The login session a grant names."""
    return uuid.UUID(grant.session.removeprefix("s:"))


async def test_port_mode_previews_live_on_their_own_port(settings, world, core):
    settings.PUBLIC_URL = "http://10.0.0.5"
    settings.PREVIEW_DOMAIN = ""
    settings.PREVIEW_PORTS = "8100-8101"
    opened = await PreviewService().open(
        world.workspace.id, "web", user=world.owner, organization_id=world.org.id
    )
    assert opened.url == "http://10.0.0.5:8100/"
    value = PREVIEW_TICKETS.issue_cookie(opened.key, world.grant())
    sent = await call(
        "10.0.0.5:8100",
        "/echo",
        headers=[(b"cookie", f"opencuria_preview_8100={value}".encode())],
    )
    assert answer(sent)[0] == 200
    # The cookie of another port's preview does not open this one.
    other = await call(
        "10.0.0.5:8100",
        "/echo",
        headers=[(b"cookie", f"opencuria_preview_8101={value}".encode())],
    )
    assert answer(other)[0] == 401
    assert answer(await call("10.0.0.5:8101", "/echo"))[0] == 404


async def test_the_web_app_frames_its_previews_on_a_loopback_host(
    settings, world, core
):
    """The web app's address in the policy is not one of the workspace's ports."""
    settings.PUBLIC_URL = "http://127.0.0.1:5173"
    settings.PREVIEW_DOMAIN = ""
    settings.PREVIEW_PORTS = "8100"
    opened = await PreviewService().open(
        world.workspace.id, "web", user=world.owner, organization_id=world.org.id
    )
    value = PREVIEW_TICKETS.issue_cookie(opened.key, world.grant())
    cookie = (b"cookie", f"opencuria_preview_8100={value}".encode())
    sent = await call("127.0.0.1:8100", "/page", headers=[*NAVIGATE, cookie])
    assert answer(sent)[0] == 200
    policies = [v for k, v in sent[0]["headers"] if k == b"content-security-policy"]
    assert policies == [
        b"default-src 'self'",
        b"frame-ancestors 'self' http://127.0.0.1:5173",
    ]


async def test_unreachable_processes_answer_a_retrying_page(world, monkeypatch):
    runners = OwnerRunners(world.owner.id, process("web"))
    closed = LocalWorkspace(_free_port())

    async def accessor(_workspace_id):
        return closed

    service = WorkspaceBackendService(
        runners=lambda: runners, accessor_factory=accessor
    )
    monkeypatch.setattr(ingress, "get_backend_service", lambda: service)
    status, headers, body = answer(
        await call(world.host, "/", headers=[*NAVIGATE, (b"cookie", cookie_for(world))])
    )
    assert status == 502
    assert b'http-equiv="refresh"' in body
    assert_enforced(headers)


def _free_port() -> int:
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_login_query_survives_round_trips():
    """The entry URL's path parameter is the one the auth page decodes."""
    query = parse_qs("ticket=a%2Bb&path=%2Fa%20b%3Fx%3D1")
    assert query["path"] == ["/a b?x=1"]
