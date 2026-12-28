"""Gateway sessions over REST, the app gateway ingress and publish-time hints."""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid

import pytest
from asgiref.sync import async_to_sync

from apps.accounts.models import APIKeyPermission
from apps.accounts.services.sessions import LoginSessionService
from apps.gateway.addresses import ProcessAddress
from apps.gateway.proxy import ASGIMessage
from apps.gateway.services.backends import BackendError, BackendGrant, BackendTarget
from apps.mobile_apps.gateway_protocol import SESSION_HEADER
from apps.mobile_apps.realtime import gateway
from apps.mobile_apps.services.backends import AppBackendService
from apps.mobile_apps.services.export import backend_labels
from apps.mobile_apps.services.published_apps import AppService, PublishRequest
from common.session_watch import announce_changed_sharing, announce_ended_session
from tests.apps.accounts.factories import login_grant
from tests.apps.gateway.backend_fixtures import FakeRunners, process
from tests.apps.gateway.upstream_fixtures import KeptSocketStream, SocketStream
from tests.apps.mobile_apps.conftest import FakeReader, build_files
from tests.apps.mobile_apps.services.test_backends import make_app

RUN = APIKeyPermission.WORKSPACES_PROCESSES_RUN.value


def session_url(app_id) -> str:
    return f"/api/v1/apps/{app_id}/gateway-session/"


def test_owner_gets_a_gateway_session(app_world):
    app = make_app(app_world)
    response = app_world.client(permissions=[RUN]).post(session_url(app.id))
    assert response.status_code == 200
    body = response.json()
    assert body["path"] == f"/ws/app-backends/{app.id}"
    assert body["domain"] == "opencuria.local"
    claims = AppBackendService.verify_session(body["token"], str(app.id))
    assert claims.entry.user_id == app_world.owner.id


def test_gateway_sessions_need_permission_ownership_and_a_workspace(app_world):
    app = make_app(app_world)
    denied = app_world.client(permissions=[APIKeyPermission.HARNESS_READ.value]).post(
        session_url(app.id)
    )
    assert denied.status_code == 403
    foreign = app_world.client(app_world.stranger, permissions=[RUN]).post(
        session_url(app.id)
    )
    assert foreign.status_code == 404
    orphan = make_app(app_world, workspace=False)
    gone = app_world.client(permissions=[RUN]).post(session_url(orphan.id))
    assert gone.status_code == 409


# -- ASGI gateway ------------------------------------------------------------


class StubService:
    """Gateway backend service double for the app ingress."""

    def __init__(self, port: int, *, error: BackendError | None = None) -> None:
        self.port = port
        self.error = error
        self.admitted = True
        self.forgotten: list[BackendTarget] = []
        self.resolved: list[tuple[BackendGrant, ProcessAddress]] = []

    async def resolve(self, grant: BackendGrant, address: ProcessAddress):
        self.resolved.append((grant, address))
        if self.error:
            raise self.error
        return BackendTarget(
            user_id=grant.user_id,
            workspace_id=uuid.uuid4(),
            process_id=uuid.uuid4(),
            process_name="api",
            pid=1,
            port=self.port,
            address=address,
        )

    async def admits(self, grant: BackendGrant) -> bool:
        return self.admitted

    async def open_stream(self, target):
        reader, writer = await asyncio.open_connection("127.0.0.1", target.port)
        return SocketStream(reader, writer)

    open_websocket = open_stream

    async def reuse_stream(self, target):
        stream = await self.open_stream(target)
        return KeptSocketStream(stream.reader, stream.writer)

    def forget(self, target):
        self.forgotten.append(target)

    @contextlib.asynccontextmanager
    async def keep_active(self, workspace_id):
        yield


async def call_gateway(
    path: str, token: str = "", method: str = "GET"
) -> list[ASGIMessage]:
    inbox: asyncio.Queue[ASGIMessage] = asyncio.Queue()
    inbox.put_nowait({"type": "http.request", "body": b"", "more_body": False})
    sent: list[ASGIMessage] = []

    async def send(message: ASGIMessage) -> None:
        sent.append(message)

    headers = [(SESSION_HEADER.encode(), token.encode())] if token else []
    scope: ASGIMessage = {
        "type": "http",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": headers,
    }
    await gateway.app_backend_gateway(scope, inbox.get, send)
    return sent


def token_for(world, app) -> str:
    return (
        AppBackendService(runners=FakeRunners)
        .issue_session(
            app.id, organization_id=world.org.id, entry=login_grant(world.owner)
        )
        .token
    )


@pytest.mark.django_db(transaction=True)
async def test_gateway_forwards_authorized_requests(workspace_process, monkeypatch):
    from asgiref.sync import sync_to_async

    from tests.apps.mobile_apps.conftest import build_world

    world = await sync_to_async(build_world)()
    app = await sync_to_async(make_app)(world)
    token = await sync_to_async(token_for)(world, app)
    stub = StubService(workspace_process.port)
    monkeypatch.setattr(gateway, "get_backend_service", lambda: stub)

    sent = await call_gateway(f"/ws/app-backends/{app.id}/api/80/echo", token)
    assert sent[0]["status"] == 200
    seen = workspace_process.requests[0]
    assert seen["path_qs"] == "/echo"
    # The app session token stays with the gateway.
    assert SESSION_HEADER not in {name.lower() for name in seen["headers"]}
    assert stub.resolved == [
        (
            BackendGrant(world.workspace.id, world.org.id, world.owner.id),
            ProcessAddress("api", None),
        )
    ]

    refused = await call_gateway(f"/ws/app-backends/{app.id}/api/80/echo")
    assert refused[0]["status"] == 401
    assert json.loads(refused[1]["body"])["code"] == "backend_session_invalid"

    invalid = await call_gateway(f"/ws/app-backends/{app.id}/Bad_Name/80/", token)
    assert invalid[0]["status"] == 404


@pytest.mark.django_db(transaction=True)
async def test_gateway_reports_backend_errors_and_unreachable_ports(monkeypatch):
    from asgiref.sync import sync_to_async

    from tests.apps.mobile_apps.conftest import build_world

    world = await sync_to_async(build_world)()
    app = await sync_to_async(make_app)(world)
    token = await sync_to_async(token_for)(world, app)
    starting = BackendError("Starting", status=503, code="busy", retry_after=3)
    monkeypatch.setattr(
        gateway, "get_backend_service", lambda: StubService(1, error=starting)
    )
    sent = await call_gateway(f"/ws/app-backends/{app.id}/api/80/", token)
    assert sent[0]["status"] == 503
    assert (b"retry-after", b"3") in sent[0]["headers"]

    # Nothing listens on the resolved port: 502 and the port is re-detected.
    stub = StubService(_free_port())
    monkeypatch.setattr(gateway, "get_backend_service", lambda: stub)
    sent = await call_gateway(f"/ws/app-backends/{app.id}/api/80/", token)
    assert sent[0]["status"] == 502
    assert len(stub.forgotten) == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("ends", ["sign-out", "sharing", "deleted app"])
async def test_an_open_websocket_closes_with_its_login_or_access(
    workspace_process, monkeypatch, ends
):
    from asgiref.sync import sync_to_async

    from tests.apps.mobile_apps.conftest import build_world

    world = await sync_to_async(build_world)()
    app = await sync_to_async(make_app)(world)
    token = await sync_to_async(token_for)(world, app)
    stub = StubService(workspace_process.port)
    monkeypatch.setattr(gateway, "get_backend_service", lambda: stub)
    path = f"/ws/app-backends/{app.id}/api/80/socket"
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
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(SESSION_HEADER.encode(), token.encode())],
        "subprotocols": [],
        "extensions": {"websocket.http.response": {}},
    }

    async def serve() -> None:
        await gateway.app_backend_gateway(scope, inbox.get, send)

    socket = asyncio.create_task(serve())
    await asyncio.wait_for(accepted.wait(), 5)

    if ends == "sign-out":
        await sync_to_async(LoginSessionService().end_all)(world.owner)
    elif ends == "sharing":
        stub.admitted = False
        announce_changed_sharing(str(world.workspace.id))
    else:
        await sync_to_async(app.delete)()
        announce_ended_session(world.owner.id)

    await asyncio.wait_for(socket, 5)
    assert sent[-1] == {"type": "websocket.close", "code": 4401}


def _free_port() -> int:
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ("http://localhost:3000/x", "{app}/api/80/x"),
        ("http://localhost:9229/x", "{app}/api/9229/x"),
        ("http://chat.opencuria.local:81/ws", "{app}/chat/81/ws"),
        ("https://example.com/", "https://example.com/"),
    ],
)
def test_redirects_reach_the_other_backends_of_the_app(location, expected):
    app_id = str(uuid.uuid4())
    locate = gateway.backend_locator(
        app_id, gateway.parse_address("api", "80"), own_port=3000
    )
    from apps.gateway.proxy import Upstream, rewrite_location

    async def never_opened() -> SocketStream:
        raise AssertionError("redirects map without a connection")

    upstream = Upstream(
        open_stream=never_opened,
        port=3000,
        public_host="api.opencuria.local",
        base_path=f"/ws/app-backends/{app_id}/api/80",
        locate=locate,
    )
    app = f"/ws/app-backends/{app_id}"
    assert rewrite_location(location, upstream) == expected.format(app=app)


# -- Publishing -------------------------------------------------------------


def test_bundle_backend_hosts_are_detected():
    bundle = b'x="http://api.opencuria.local/todos";y="ws://Chat.opencuria.local:81"'
    assert backend_labels([bundle, b"v2.api.opencuria.local opencuria.local"]) == (
        "api",
        "chat",
    )


def test_publish_warns_about_backends_the_workspace_lacks(app_world):
    files, package = build_files(
        bundle=b'fetch("http://api.opencuria.local/x");'
        b'new WebSocket("ws://chat.opencuria.local");'
        b'fetch("http://store.opencuria.local")'
    )
    runners = FakeRunners(process("api"), process("chat", kind="temp"))
    result = async_to_sync(
        AppService(reader=FakeReader(files, package), runners=lambda: runners).publish
    )(
        PublishRequest(
            owner_id=app_world.owner.id,
            organization_id=app_world.org.id,
            workspace_id=app_world.workspace.id,
            project_path="/workspace/todo",
        )
    )
    warnings = " ".join(result.warnings)
    assert "api.opencuria.local" not in warnings
    assert "process 'chat' stops when your run ends" in warnings
    assert "has no process named 'store'" in warnings
