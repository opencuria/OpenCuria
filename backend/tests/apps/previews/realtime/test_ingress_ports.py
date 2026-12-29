"""Other app ports through a preview, as a browser in the workspace sees them.

Two real local servers play a workspace's page server (process ``web``) and
its API (process ``api``); a third port belongs to something OpenCuria did not
start. The gateway core resolves them through runner doubles, so only the
runner transport is fake.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from aiohttp import WSMsgType, web
from asgiref.sync import sync_to_async

from apps.gateway.proxy import ASGIMessage
from apps.gateway.services.backends import WorkspaceBackendService
from apps.harness.access.base import ExecResult, WorkspaceByteStream
from apps.previews.policy import bridge_tag
from apps.previews.realtime import ingress
from tests.apps.gateway.backend_fixtures import listening, process
from tests.apps.gateway.upstream_fixtures import SocketStream, close_streams
from tests.apps.previews.conftest import (
    PREVIEW_DOMAIN,
    PreviewWorld,
    build_preview_world,
)
from tests.apps.previews.realtime.test_ingress import (
    NAVIGATE,
    ROUTER,
    OwnerRunners,
    answer,
    call,
    cookie_for,
)

pytestmark = pytest.mark.django_db(transaction=True)

CORS = [(b"sec-fetch-mode", b"cors"), (b"sec-fetch-dest", b"empty")]


class Servers:
    """The page server, the API and a foreign server, and what they saw."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.page = self.api = self.foreign = 0
        self._runners: list[web.AppRunner] = []

    def seen(self, request: web.Request) -> None:
        self.requests.append(
            {
                "method": request.method,
                "path_qs": request.path_qs,
                "headers": dict(request.headers),
            }
        )

    @property
    def last(self) -> dict[str, Any]:
        return self.requests[-1]

    def last_headers(self) -> dict[str, str]:
        return {k.lower(): v for k, v in self.last["headers"].items()}

    async def home(self, request: web.Request) -> web.Response:
        self.seen(request)
        api = f"http://localhost:{self.api}"
        return web.Response(
            text=(
                "<!doctype html><html><head><title>app</title>"
                f"<script>window.API='{api}/open'</script></head><body>"
                f'<a href="{api}/admin/">admin</a></body></html>'
            ),
            content_type="text/html",
            headers={"Content-Security-Policy": f"connect-src 'self' {api}"},
        )

    def allow(self, request: web.Request, *, credentials: bool) -> dict[str, str]:
        origin = f"http://localhost:{self.page}"
        headers = {
            "Access-Control-Allow-Origin": origin,
            "X-Total": "3",
            "X-Hidden": "h",
            "Access-Control-Expose-Headers": "X-Total",
        }
        if credentials:
            headers["Access-Control-Allow-Credentials"] = "true"
        return headers

    async def open(self, request: web.Request) -> web.Response:
        self.seen(request)
        headers = self.allow(request, credentials=True)
        if request.method == "OPTIONS":
            headers |= {
                "Access-Control-Allow-Methods": "GET, PUT",
                "Access-Control-Allow-Headers": "Content-Type",
                "Access-Control-Max-Age": "60",
            }
            return web.Response(status=204, headers=headers)
        headers["Set-Cookie"] = "session=s1; Path=/"
        return web.json_response({"items": [1, 2]}, headers=headers)

    async def closed(self, request: web.Request) -> web.Response:
        self.seen(request)
        return web.json_response({"secret": True})

    async def admin(self, request: web.Request) -> web.Response:
        self.seen(request)
        return web.Response(
            text="<!doctype html><html><head><title>admin</title></head></html>",
            content_type="text/html",
        )

    async def redirects(self, request: web.Request) -> web.Response:
        self.seen(request)
        targets = {"login": "/login", "github": "https://github.com/login"}
        target = targets.get(
            request.query.get("to", ""), f"http://localhost:{self.page}/done"
        )
        raise web.HTTPFound(target, headers=self.allow(request, credentials=False))

    async def socket(self, request: web.Request) -> web.WebSocketResponse:
        self.seen(request)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for message in ws:
            if message.type == WSMsgType.TEXT:
                await ws.send_str(f"api:{message.data}")
        return ws

    async def start(self) -> None:
        page = web.Application()
        page.add_routes([web.get("/", self.home)])
        api = web.Application()
        api.add_routes(
            [
                web.route("*", "/open", self.open),
                web.route("*", "/closed", self.closed),
                web.get("/admin/", self.admin),
                web.get("/go", self.redirects),
                web.get("/socket", self.socket),
            ]
        )
        ports = []
        for app in (page, api, web.Application()):
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            self._runners.append(runner)
            ports.append(runner.addresses[0][1])
        self.page, self.api, self.foreign = ports

    async def stop(self) -> None:
        for runner in self._runners:
            await runner.cleanup()


class AppsWorkspace:
    """The workspace shell: who listens where, and real local connections."""

    def __init__(self, servers: Servers) -> None:
        self.servers = servers

    def exec_wait(self, command, workdir="/workspace", env=None, timeout=None):
        s = self.servers
        sockets = (
            f'LISTEN 0 5 127.0.0.1:{s.page} 0.0.0.0:* users:(("node",pid=1201,fd=3))\n'
            f'LISTEN 0 5 127.0.0.1:{s.api} 0.0.0.0:* users:(("py",pid=1301,fd=3))\n'
            f'LISTEN 0 5 127.0.0.1:{s.foreign} 0.0.0.0:* users:(("x",pid=900,fd=3))\n'
        )
        table = "900 1 900\n1200 1 1200\n1201 1200 1200\n1300 1 1300\n1301 1300 1300\n"
        return _ready(ExecResult(0, listening(table, sockets)))

    def open_tcp(self, host, port, timeout=None) -> Awaitable[WorkspaceByteStream]:
        async def connect() -> WorkspaceByteStream:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            return SocketStream(reader, writer)

        return connect()


async def _ready(value):
    return value


@pytest.fixture
async def servers() -> AsyncIterator[Servers]:
    running = Servers()
    await running.start()
    yield running
    await close_streams()
    await running.stop()


@pytest.fixture
async def world() -> PreviewWorld:
    return await sync_to_async(build_preview_world)()


@pytest.fixture(autouse=True)
def core(monkeypatch, world, servers) -> WorkspaceBackendService:
    runners = OwnerRunners(
        world.owner.id, process("web", pid=1200), process("api", pid=1300)
    )
    workspace = AppsWorkspace(servers)

    async def accessor(_workspace_id):
        return workspace

    service = WorkspaceBackendService(
        runners=lambda: runners, accessor_factory=accessor
    )
    monkeypatch.setattr(ingress, "get_backend_service", lambda: service)
    monkeypatch.setattr(ingress, "_PREFLIGHTS", ingress.PreflightCache())
    return service


def logged_in(world: PreviewWorld, *headers: tuple[bytes, bytes]):
    return [
        (b"cookie", b"theme=dark; " + cookie_for(world)),
        (b"origin", f"https://{world.host}".encode()),
        *headers,
    ]


async def test_pages_point_localhost_at_the_preview(world, servers):
    sent = await call(world.host, "/", headers=[*NAVIGATE, *logged_in(world)])
    status, _, body = answer(sent)
    assert status == 200
    api = f"https://{world.host}/__opencuria/port/{servers.api}"
    assert f"window.API='{api}/open'".encode() in body
    assert f'href="{api}/admin/"'.encode() in body
    assert bridge_tag(servers.page) in body
    policies = [v for k, v in sent[0]["headers"] if k == b"content-security-policy"]
    assert f"connect-src 'self' https://{world.host}".encode() in policies


async def test_the_api_sees_the_pages_local_origin_and_no_cookies(world, servers):
    path = f"/__opencuria/port/{servers.api}/open"
    status, headers, body = answer(
        await call(world.host, path, query=b"page=1", headers=logged_in(world, *CORS))
    )
    assert (status, json.loads(body)) == (200, {"items": [1, 2]})
    seen = servers.last_headers()
    assert servers.last["path_qs"] == "/open?page=1"
    assert seen["host"] == f"localhost:{servers.api}"
    assert seen["origin"] == f"http://localhost:{servers.page}"
    assert seen["x-forwarded-prefix"] == f"/__opencuria/port/{servers.api}"
    assert seen["x-forwarded-host"] == world.host
    assert "cookie" not in seen  # fetch's default: no credentials across origins
    # Scripts read exposed headers only; cookies need credentials.
    assert headers[b"x-total"] == b"3"
    assert b"x-hidden" not in headers
    assert b"set-cookie" not in headers


async def test_requests_with_credentials_take_the_apps_cookies(world, servers):
    path = f"/__opencuria/port/{servers.api}/open"
    declared = logged_in(world, *CORS, (b"x-opencuria-cors", b"include"))
    status, headers, _ = answer(await call(world.host, path, headers=declared))
    assert status == 200
    seen = servers.last_headers()
    assert seen["cookie"] == "theme=dark"  # never the preview's login
    assert "x-opencuria-cors" not in seen
    # Cookies of localhost ignore ports: the API's cookie stays host-wide.
    assert headers[b"set-cookie"] == b"session=s1; Path=/"
    query = await call(
        world.host,
        path,
        query=b"__opencuria_cors=include&x=1",
        headers=logged_in(world, *CORS),
    )
    assert answer(query)[0] == 200
    assert servers.last["path_qs"] == "/open?x=1"
    assert servers.last_headers()["cookie"] == "theme=dark"


async def test_answers_the_api_does_not_allow_are_withheld(world, servers):
    path = f"/__opencuria/port/{servers.api}/closed"
    status, headers, body = answer(
        await call(world.host, path, headers=logged_in(world, *CORS))
    )
    assert status == 403
    assert headers[b"x-opencuria-error"] == b"preview_cors_blocked"
    assert b"secret" not in body
    assert "No 'Access-Control-Allow-Origin'" in json.loads(body)["detail"]
    # Like a browser, the simple request itself went through.
    assert servers.last["path_qs"] == "/closed"
    credentials = logged_in(world, *CORS, (b"x-opencuria-cors", b"include"))
    star = await call(
        world.host, f"/__opencuria/port/{servers.api}/go", headers=credentials
    )
    assert answer(star)[0] == 403  # a redirect without Allow-Credentials


async def test_requests_that_are_not_simple_are_preflighted(world, servers):
    path = f"/__opencuria/port/{servers.api}/open"
    json_put = logged_in(world, *CORS, (b"content-type", b"application/json"))
    status, _, _ = answer(await call(world.host, path, headers=json_put, method="PUT"))
    assert status == 200
    methods = [r["method"] for r in servers.requests]
    assert methods == ["OPTIONS", "PUT"]
    preflight = {k.lower(): v for k, v in servers.requests[0]["headers"].items()}
    assert preflight["access-control-request-method"] == "PUT"
    assert preflight["access-control-request-headers"] == "content-type"
    assert preflight["origin"] == f"http://localhost:{servers.page}"
    assert "cookie" not in preflight
    # The answer is reused for its max age.
    await call(world.host, path, headers=json_put, method="PUT")
    assert [r["method"] for r in servers.requests] == ["OPTIONS", "PUT", "PUT"]
    # A refused preflight keeps the request from the API altogether.
    status, headers, body = answer(
        await call(world.host, path, headers=json_put, method="DELETE")
    )
    assert (status, headers[b"x-opencuria-error"]) == (403, b"preview_cors_blocked")
    assert "Method DELETE is not allowed" in json.loads(body)["detail"]
    closed = f"/__opencuria/port/{servers.api}/closed"
    await call(world.host, closed, headers=json_put, method="PUT")
    assert [r["method"] for r in servers.requests][-2:] == ["OPTIONS", "OPTIONS"]


async def test_redirects_of_other_ports_stay_in_the_preview(world, servers):
    base = f"/__opencuria/port/{servers.api}"
    status, headers, _ = answer(
        await call(world.host, f"{base}/go", headers=logged_in(world, *CORS))
    )
    assert (status, headers[b"location"]) == (302, b"/done")
    status, headers, _ = answer(
        await call(
            world.host, f"{base}/go", query=b"to=login", headers=logged_in(world, *CORS)
        )
    )
    assert (status, headers[b"location"]) == (302, f"{base}/login".encode())


async def test_redirects_to_other_sites_leave_the_preview(world, servers):
    path = f"/__opencuria/port/{servers.api}/go"
    status, headers, _ = answer(
        await call(
            world.host, path, query=b"to=github", headers=logged_in(world, *CORS)
        )
    )
    assert (status, headers[b"location"]) == (302, b"https://github.com/login")


async def test_ports_opencuria_did_not_start_stay_closed(world, servers):
    for port in (servers.foreign, 1):
        status, headers, body = answer(
            await call(
                world.host,
                f"/__opencuria/port/{port}/",
                headers=logged_in(world, *CORS),
            )
        )
        assert (status, headers[b"x-opencuria-error"]) == (502, b"backend_port_closed")
        assert str(port) in json.loads(body)["detail"]


async def test_workers_and_opaque_fetches_behave_as_across_origins(world, servers):
    path = f"/__opencuria/port/{servers.api}/closed"
    worker = logged_in(
        world, (b"sec-fetch-mode", b"same-origin"), (b"sec-fetch-dest", b"worker")
    )
    status, headers, _ = answer(await call(world.host, path, headers=worker))
    assert (status, headers[b"x-opencuria-error"]) == (403, b"preview_cross_origin")
    opaque = logged_in(
        world, (b"sec-fetch-mode", b"no-cors"), (b"sec-fetch-dest", b"empty")
    )
    status, _, body = answer(await call(world.host, path, headers=opaque))
    assert (status, body) == (200, b"")
    image = logged_in(
        world, (b"sec-fetch-mode", b"no-cors"), (b"sec-fetch-dest", b"image")
    )
    status, _, body = answer(await call(world.host, path, headers=image))
    assert (status, json.loads(body)) == (200, {"secret": True})
    assert servers.last_headers()["cookie"] == "theme=dark"


async def test_pages_of_other_ports_open_as_their_port_view(world, servers):
    path = f"/__opencuria/port/{servers.api}/admin/"
    status, headers, _ = answer(
        await call(
            world.host, path, query=b"tab=1", headers=[*NAVIGATE, *logged_in(world)]
        )
    )
    assert status == 302
    entry = urlsplit(headers[b"location"].decode())
    view = f"{world.key}-{servers.api}.{PREVIEW_DOMAIN}"
    assert (entry.scheme, entry.netloc, entry.path) == (
        "https",
        view,
        "/__opencuria/auth",
    )
    assert parse_qs(entry.query)["path"] == ["/admin/?tab=1"]

    # The view logs in with its own cookie and shows the API's page.
    status, headers, _ = answer(
        await call(view, entry.path, query=entry.query.encode(), headers=NAVIGATE)
    )
    assert status == 302
    cookie = headers[b"set-cookie"].split(b";")[0]
    status, headers, body = answer(
        await call(view, "/admin/", headers=[*NAVIGATE, (b"cookie", cookie)])
    )
    assert status == 200
    assert bridge_tag(servers.api) in body
    assert headers[b"content-security-policy"] == (
        f"frame-ancestors 'self' https://oc.test https://{world.host}".encode()
    )
    # The preview's own cookie does not open the view, nor the other way round.
    assert (
        answer(await call(view, "/admin/", headers=[(b"cookie", cookie_for(world))]))[0]
        == 401
    )
    assert answer(await call(world.host, "/", headers=[(b"cookie", cookie)]))[0] == 401

    # From the view, the page port is the preview's pages again.
    back = await call(
        view,
        f"/__opencuria/port/{servers.page}/",
        headers=[*NAVIGATE, (b"cookie", cookie)],
    )
    assert urlsplit(dict(back[0]["headers"])[b"location"].decode()).netloc == world.host
    # Without fetch metadata the web app issues the view's ticket instead.
    without_metadata = await call(
        world.host,
        path,
        headers=[(b"accept", b"text/html"), *logged_in(world)],
    )
    assert dict(without_metadata[0]["headers"])[b"location"] == (
        f"https://oc.test/preview/{world.key}-{servers.api}?path=%2Fadmin%2F".encode()
    )


async def test_port_mode_explains_pages_of_other_ports(settings, world, servers):
    settings.PUBLIC_URL = "http://10.0.0.5"
    settings.PREVIEW_DOMAIN = ""
    settings.PREVIEW_PORTS = "8100-8101"
    from apps.previews.services import PreviewService
    from common.tickets import PREVIEW_TICKETS

    opened = await PreviewService().open(
        world.workspace.id, "web", user=world.owner, organization_id=world.org.id
    )
    value = PREVIEW_TICKETS.issue_cookie(opened.key, world.grant())
    status, headers, body = answer(
        await call(
            "10.0.0.5:8100",
            f"/__opencuria/port/{servers.api}/admin/",
            headers=[
                *NAVIGATE,
                (b"cookie", f"opencuria_preview_8100={value}".encode()),
            ],
        )
    )
    assert (status, headers[b"x-opencuria-error"]) == (409, b"preview_port_page")
    assert headers[b"content-type"].startswith(b"text/html")
    assert f"port {servers.api}".encode() in body


async def test_websockets_to_other_ports_carry_the_local_origin(world, servers):
    inbox: asyncio.Queue[ASGIMessage] = asyncio.Queue()
    inbox.put_nowait({"type": "websocket.connect"})
    sent: list[ASGIMessage] = []

    async def send(message: ASGIMessage) -> None:
        sent.append(message)
        if message["type"] == "websocket.accept":
            inbox.put_nowait({"type": "websocket.receive", "text": "hi"})
        elif message["type"] == "websocket.send":
            inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})

    path = f"/__opencuria/port/{servers.api}/socket"
    scope: ASGIMessage = {
        "type": "websocket",
        "scheme": "wss",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [
            (b"host", world.host.encode()),
            (b"sec-fetch-mode", b"websocket"),
            *logged_in(world),
        ],
        "subprotocols": [],
        "extensions": {"websocket.http.response": {}},
    }
    await asyncio.wait_for(ROUTER(scope, inbox.get, send), 5)
    assert {"type": "websocket.send", "text": "api:hi"} in sent
    seen = servers.last_headers()
    assert seen["origin"] == f"http://localhost:{servers.page}"
    assert seen["cookie"] == "theme=dark"


async def test_the_origins_own_port_is_its_root(world, servers):
    own = f"/__opencuria/port/{servers.page}/"
    status, headers, _ = answer(
        await call(
            world.host, own, query=b"a=1", headers=[*NAVIGATE, *logged_in(world)]
        )
    )
    assert (status, headers[b"location"]) == (302, b"/?a=1")
    status, _, body = answer(
        await call(world.host, own, headers=logged_in(world, *CORS))
    )
    assert status == 200
    assert b"<title>app</title>" in body
    # Forwarded headers are the gateway's: a client cannot plant a prefix.
    spoofed = logged_in(world, *CORS, (b"x-forwarded-prefix", b"/evil"))
    await call(world.host, f"/__opencuria/port/{servers.api}/open", headers=spoofed)
    assert servers.last_headers()["x-forwarded-prefix"] == (
        f"/__opencuria/port/{servers.api}"
    )
