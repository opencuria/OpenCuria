"""Resolving a granted process name to a workspace port and connecting to it."""

from __future__ import annotations

import asyncio
import dataclasses
import uuid

import pytest

from apps.gateway.addresses import ProcessAddress
from apps.gateway.services import backends, connections
from apps.gateway.services.backends import (
    BackendError,
    BackendGrant,
    WorkspaceBackendService,
)
from common.workspace_sharing import WorkspaceAccess
from tests.apps.gateway.backend_fixtures import (
    ALIVE,
    DEAD,
    STARTING,
    FakeRunners,
    FakeWorkspace,
    IdleStream,
    listening,
    process,
    ready,
)

GRANT = BackendGrant(workspace_id=uuid.uuid4(), organization_id=uuid.uuid4(), user_id=7)
API = ProcessAddress("api")


def service_for(
    runners: FakeRunners, workspace: FakeWorkspace
) -> WorkspaceBackendService:
    async def accessor(_workspace_id):
        return workspace

    return WorkspaceBackendService(runners=lambda: runners, accessor_factory=accessor)


# -- Resolving -------------------------------------------------------------


async def test_running_process_resolves_to_its_listening_port():
    api = process()
    runners, workspace = FakeRunners(api, process("web", pid=999)), FakeWorkspace(ALIVE)
    service = service_for(runners, workspace)

    target = await service.resolve(GRANT, API)

    assert (target.process_id, target.port, target.workspace_id) == (
        api.id,
        3000,
        GRANT.workspace_id,
    )
    assert runners.touched == [GRANT.workspace_id]
    # The detected port is reused for the next requests.
    await service.resolve(GRANT, API)
    assert workspace.probes == 1
    stream = await service.open_stream(target)
    assert workspace.opened == [("localhost", 3000)]
    await stream.aclose()


async def test_stopped_process_and_workspace_are_started(monkeypatch):
    api = process(status="exited", pid=None)
    runners = FakeRunners(api, status="stopped")
    service = service_for(runners, FakeWorkspace(STARTING, ALIVE))
    monkeypatch.setattr(backends.asyncio, "sleep", _instant)

    target = await service.resolve(GRANT, API)

    assert runners.resumed == [GRANT.workspace_id]
    assert runners.restarted == [api.id]
    assert target.port == 3000


async def test_unknown_and_agent_only_processes_are_not_found():
    runners = FakeRunners(process("web"), process("api", kind="temp"))
    service = service_for(runners, FakeWorkspace(ALIVE))

    with pytest.raises(BackendError) as missing:
        await service.resolve(GRANT, API)
    assert missing.value.status == 404
    assert "process_start(name='api', for_user=true)" in missing.value.message
    assert "Available: web." in missing.value.message


async def test_crashed_process_reports_its_exit(monkeypatch):
    api = process()
    runners = FakeRunners(api)

    async def exited(workspace_id, process_id, **_):
        api.status, api.exit_code = "exited", 1
        return api

    runners.get_process = exited
    service = service_for(runners, FakeWorkspace(DEAD))

    with pytest.raises(BackendError) as crashed:
        await service.resolve(GRANT, API)
    # One more start was tried before reporting the crash.
    assert runners.restarted == [api.id]
    assert crashed.value.status == 502
    assert "exited with code 1" in crashed.value.message
    assert "/workspace/.opencuria/processes/p.log" in crashed.value.message


async def test_process_that_died_since_the_heartbeat_restarts(monkeypatch):
    api = process()  # Still "running" in the database.
    runners = FakeRunners(api)
    real_get = runners.get_process

    async def died_once(workspace_id, process_id, **_):
        current = await real_get(workspace_id, process_id)
        if not runners.restarted:
            current.status, current.exit_code = "exited", 137
        return current

    runners.get_process = died_once
    monkeypatch.setattr(backends.asyncio, "sleep", _instant)
    service = service_for(runners, FakeWorkspace(DEAD, STARTING, ALIVE))

    target = await service.resolve(GRANT, API)

    assert runners.restarted == [api.id]
    assert target.port == 3000


async def test_start_in_flight_is_awaited_not_restarted(monkeypatch):
    api = process(pid=None)  # An agent's restart: RUNNING until the pid confirms.
    runners = FakeRunners(api)
    real_get = runners.get_process
    polls = 0

    async def confirms_later(workspace_id, process_id, **_):
        nonlocal polls
        polls += 1
        current = await real_get(workspace_id, process_id)
        if polls >= 3:
            current.pid = 1200
        return current

    runners.get_process = confirms_later
    monkeypatch.setattr(backends.asyncio, "sleep", _instant)
    service = service_for(runners, FakeWorkspace(ALIVE))

    target = await service.resolve(GRANT, API)

    assert runners.restarted == []
    assert target.port == 3000


async def test_start_that_never_confirms_is_restarted(monkeypatch):
    api = process(pid=None)
    runners = FakeRunners(api)
    monkeypatch.setattr(backends, "PROCESS_START_WAIT_SECONDS", 0.0)
    service = service_for(runners, FakeWorkspace(ALIVE))

    await service.resolve(GRANT, API)

    assert runners.restarted == [api.id]


async def test_offline_runner_answers_at_once():
    runners = FakeRunners(process())
    runners.state = runners.state._replace(runner_available=False)
    service = service_for(runners, FakeWorkspace(ALIVE))

    with pytest.raises(BackendError) as offline:
        await service.resolve(GRANT, API)
    assert (offline.value.status, offline.value.retry_after) == (503, 30)
    assert "runner is offline" in offline.value.message


async def test_long_connections_keep_the_workspace_active(monkeypatch):
    monkeypatch.setattr(backends, "ACTIVITY_TOUCH_SECONDS", 0.01)
    runners = FakeRunners()
    service = service_for(runners, FakeWorkspace(ALIVE))
    workspace_id = uuid.uuid4()

    async with service.keep_active(workspace_id):
        await asyncio.sleep(0.1)
    touched = len(runners.touched)
    await asyncio.sleep(0.05)

    assert touched >= 2
    assert set(runners.touched) == {workspace_id}
    assert len(runners.touched) == touched  # Stops with the connection.


async def test_port_that_never_listens_is_retryable(monkeypatch):
    monkeypatch.setattr(backends, "PORT_WAIT_SECONDS", 0.05)
    service = service_for(FakeRunners(process()), FakeWorkspace(ALIVE))

    with pytest.raises(BackendError) as waiting:
        await service.resolve(GRANT, ProcessAddress("api", 5000))
    assert (waiting.value.status, waiting.value.retry_after) == (503, 3)
    assert "port 5000" in waiting.value.message


async def test_every_request_waits_its_own_time_for_the_port(monkeypatch):
    pause = asyncio.sleep
    monkeypatch.setattr(backends.asyncio, "sleep", lambda _seconds: pause(0))
    workspace, now = FakeWorkspace(STARTING), [100.0]

    async def accessor(_workspace_id):
        return workspace

    service = WorkspaceBackendService(
        runners=lambda: FakeRunners(process()),
        accessor_factory=accessor,
        clock=lambda: now[0],
    )
    first = asyncio.create_task(service.resolve(GRANT, API))
    while not workspace.probes:  # Its time runs once it looks for the port.
        await pause(0.001)
    now[0] += backends.PORT_WAIT_SECONDS - 1
    late = asyncio.create_task(service.resolve(GRANT, API))
    await pause(0.01)
    now[0] += 1

    with pytest.raises(BackendError, match="not listening"):
        await first
    workspace.outputs = [ALIVE]
    assert (await late).port == 3000


async def test_grants_reach_only_workspaces_their_user_still_may_reach():
    runners = FakeRunners(process(), access=None)
    service = service_for(runners, FakeWorkspace(ALIVE))
    with pytest.raises(BackendError) as foreign:
        await service.resolve(GRANT, API)
    assert foreign.value.status == 404
    assert foreign.value.code == "backend_workspace_not_found"
    assert runners.access_checks == [
        (
            GRANT.user_id,
            GRANT.workspace_id,
            GRANT.organization_id,
            WorkspaceAccess.PREVIEWS,
        )
    ]


async def test_grants_reach_workspaces_shared_with_their_user_for_previews():
    api = process()
    runners = FakeRunners(api, access=WorkspaceAccess.PREVIEWS)
    service = service_for(runners, FakeWorkspace(ALIVE))

    target = await service.resolve(GRANT, API)

    assert (target.process_id, target.workspace_id) == (api.id, GRANT.workspace_id)
    assert [check[0] for check in runners.access_checks] == [GRANT.user_id]


async def test_websocket_budget_refuses_instead_of_queueing(monkeypatch):
    monkeypatch.setattr(backends, "WEBSOCKETS_PER_WORKSPACE", 1)
    workspace = FakeWorkspace(ALIVE)
    service = service_for(FakeRunners(), workspace)
    target = _target()
    first = await service.open_websocket(target)
    with pytest.raises(BackendError) as busy:
        await service.open_websocket(target)
    assert busy.value.status == 503
    await first.aclose()
    await (await service.open_websocket(target)).aclose()


async def _instant(_seconds):
    return None


# -- Pages and the other app ports -------------------------------------------

#: web (pid 1200) serves an API on 3001 and its pages on 5173; api (pid 1300)
#: listens on 8000; the desktop's VNC (700) and a hand-started server (900)
#: are no apps.
APPS = listening(
    "1 0 1\n700 1 700\n900 1 900\n1200 1 1200\n1201 1200 1200\n"
    "1300 1 1300\n1301 1300 1300\n",
    sockets=(
        'LISTEN 0 5 127.0.0.1:5900 0.0.0.0:* users:(("x11vnc",pid=700,fd=5))\n'
        'LISTEN 0 5 127.0.0.1:4000 0.0.0.0:* users:(("python3",pid=900,fd=3))\n'
        'LISTEN 0 5 127.0.0.1:3001 0.0.0.0:* users:(("node",pid=1201,fd=20))\n'
        'LISTEN 0 5 127.0.0.1:5173 0.0.0.0:* users:(("node",pid=1201,fd=21))\n'
        'LISTEN 0 5 127.0.0.1:8000 0.0.0.0:* users:(("uvicorn",pid=1301,fd=7))\n'
    ),
)


class PagesWorkspace(FakeWorkspace):
    """Answers the page probe of each port with a canned HTTP head."""

    def __init__(self, heads: dict[int, bytes], *outputs: str) -> None:
        super().__init__(*outputs)
        self.heads = heads

    def open_tcp(self, host, port, timeout=None):
        self.opened.append((host, port))
        if port not in self.heads:
            raise RuntimeError("connection refused")
        return ready(CannedStream(self.heads[port]))


class CannedStream(IdleStream):
    def __init__(self, head: bytes) -> None:
        super().__init__()
        self.chunks = [head[:10], head[10:], b""]
        self.sent: list[bytes] = []

    async def receive(self) -> bytes:
        return self.chunks.pop(0) if self.chunks else b""

    async def send(self, data: bytes) -> None:
        self.sent.append(data)


async def test_previews_show_the_port_that_serves_pages():
    web = process("web", pid=1200)
    workspace = PagesWorkspace(
        {
            3001: b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{}",
            5173: b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n<!doctype",
        },
        APPS,
    )
    service = service_for(FakeRunners(web), workspace)

    pages = await service.resolve(GRANT, ProcessAddress("web", pages=True))
    assert pages.port == 5173
    # Published apps' backends keep the lowest port; the choice is cached.
    lowest = await service.resolve(GRANT, ProcessAddress("web"))
    assert lowest.port == 3001
    await service.resolve(GRANT, ProcessAddress("web", pages=True))
    assert sorted(port for _, port in workspace.opened) == [3001, 5173]


async def test_a_port_that_does_not_answer_http_loses():
    web = process("web", pid=1200)
    json_api = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{}"
    # 5173 refuses the probe's connection.
    workspace = PagesWorkspace({3001: json_api}, APPS)
    service = service_for(FakeRunners(web), workspace)
    target = await service.resolve(GRANT, ProcessAddress("web", pages=True))
    assert target.port == 3001


async def test_app_ports_are_ports_of_processes_opencuria_started():
    web, api = process("web", pid=1200), process("api", pid=1300)
    stopped = process("old", status="exited", pid=4000)
    runners = FakeRunners(web, api, stopped, process("t", kind="temp", pid=None))
    workspace = FakeWorkspace(APPS)
    now = [100.0]

    async def accessor(_workspace_id):
        return workspace

    service = WorkspaceBackendService(
        runners=lambda: runners, accessor_factory=accessor, clock=lambda: now[0]
    )

    target = await service.resolve_port(GRANT, 8000)
    assert (target.port, target.process_name, target.pid) == (8000, "api", 1300)
    assert (await service.resolve_port(GRANT, 3001)).process_name == "web"
    assert workspace.probes == 1  # Known app ports are reused for a moment.
    for port in (5900, 4000, 9999):
        with pytest.raises(BackendError) as refused:
            await service.resolve_port(GRANT, port)
        assert (refused.value.status, refused.value.code) == (
            502,
            "backend_port_closed",
        )
    # A closed port is looked up again, but not more than once a second.
    assert workspace.probes == 1
    now[0] += 1.5
    with pytest.raises(BackendError):
        await service.resolve_port(GRANT, 9999)
    assert workspace.probes == 2
    now[0] += 6
    await service.resolve_port(GRANT, 8000)
    assert workspace.probes == 3
    service.forget(target)
    await service.resolve_port(GRANT, 8000)
    assert workspace.probes == 4


async def test_app_ports_need_the_grant_and_a_running_process():
    service = service_for(FakeRunners(access=None), FakeWorkspace(APPS))
    with pytest.raises(BackendError) as foreign:
        await service.resolve_port(GRANT, 8000)
    assert foreign.value.status == 404
    nothing = service_for(
        FakeRunners(process("web", status="exited")), FakeWorkspace(APPS)
    )
    with pytest.raises(BackendError) as closed:
        await nothing.resolve_port(GRANT, 8000)
    assert closed.value.code == "backend_port_closed"


async def test_app_ports_of_a_restarted_process_are_found_at_once():
    web = process("web", pid=1200)
    now = [100.0]

    async def accessor(_workspace_id):
        return FakeWorkspace(APPS)

    service = WorkspaceBackendService(
        runners=lambda: FakeRunners(web),
        accessor_factory=accessor,
        clock=lambda: now[0],
    )
    await service.resolve_port(GRANT, 3001)
    now[0] += backends.APP_PORTS_REFRESH_SECONDS
    web.status = "exited"
    await service.resolve_port(GRANT, 3001)
    # The renewal in the background saw nothing run ...
    await asyncio.gather(*service._apps._running.values())
    web.status = "running"
    # ... which holds for nobody who asks after the start.
    assert (await service.resolve_port(GRANT, 3001)).pid == 1200


def _target() -> backends.BackendTarget:
    return backends.BackendTarget(
        user_id=7,
        workspace_id=uuid.uuid4(),
        process_id=uuid.uuid4(),
        process_name="api",
        pid=1200,
        port=3000,
        address=API,
    )


async def test_http_connections_wait_for_a_free_slot_then_refuse(monkeypatch):
    monkeypatch.setattr(connections, "RELAYED_CONNECTIONS", 1)
    monkeypatch.setattr(connections, "CONNECTION_WAIT_SECONDS", 0.01)
    service = service_for(FakeRunners(), FakeWorkspace(ALIVE))
    target = _target()
    first = await service.open_stream(target)

    with pytest.raises(BackendError) as busy:
        await service.open_stream(target)

    assert (busy.value.status, busy.value.retry_after) == (503, 2)
    await first.aclose()
    await (await service.open_stream(target)).aclose()


async def test_a_connection_relays_its_stream_and_returns_its_slot_once(monkeypatch):
    monkeypatch.setattr(connections, "RELAYED_CONNECTIONS", 1)
    monkeypatch.setattr(connections, "CONNECTION_WAIT_SECONDS", 0.01)
    service = service_for(FakeRunners(), FakeWorkspace(ALIVE))
    target = _target()
    stream = await service.open_stream(target)

    await stream.send(b"GET / HTTP/1.1\r\n\r\n")
    await stream.send_eof()
    assert await stream.receive() == b""
    assert await stream.wait_closed() is None
    await stream.aclose()
    await stream.aclose()

    # The one slot came back once: one more connection, then a refusal.
    second = await service.open_stream(target)
    with pytest.raises(BackendError):
        await service.open_stream(target)
    await second.aclose()


async def test_a_connection_that_cannot_open_returns_its_slot(monkeypatch):
    monkeypatch.setattr(connections, "RELAYED_CONNECTIONS", 1)
    monkeypatch.setattr(connections, "CONNECTION_WAIT_SECONDS", 0.01)

    class Refusing(FakeWorkspace):
        def open_tcp(self, host, port, timeout=None):
            raise OSError("connection refused")

    service = service_for(FakeRunners(), Refusing(ALIVE))
    target = _target()

    for _ in range(2):
        with pytest.raises(OSError, match="connection refused"):
            await service.open_stream(target)
    monkeypatch.setattr(backends, "WEBSOCKETS_PER_WORKSPACE", 1)
    for _ in range(2):
        with pytest.raises(OSError, match="connection refused"):
            await service.open_websocket(target)


async def test_reads_share_a_connection_of_their_user_only():
    workspace = FakeWorkspace(ALIVE)
    service = service_for(FakeRunners(process()), workspace)
    target = await service.resolve(GRANT, API)
    first = await service.reuse_stream(target)
    first.keep()

    foreign = await service.reuse_stream(dataclasses.replace(target, user_id=8))
    assert not foreign.reused
    assert await service.reuse_stream(target) is first
    assert first.reused
    await foreign.aclose()
    await first.aclose()
    assert len(workspace.opened) == 2


async def test_a_burst_of_requests_shares_its_checks():
    runners = FakeRunners(process())
    service = service_for(runners, FakeWorkspace(ALIVE))
    await service.resolve(GRANT, API)
    runners.access_checks.clear()

    targets = await asyncio.gather(*(service.resolve(GRANT, API) for _ in range(20)))

    assert {target.port for target in targets} == {3000}
    assert len(runners.access_checks) == 2


async def test_ports_are_renewed_without_making_requests_wait():
    web = process("web", pid=1200)
    workspace = FakeWorkspace(APPS)
    now = [100.0]

    async def accessor(_workspace_id):
        return workspace

    service = WorkspaceBackendService(
        runners=lambda: FakeRunners(web),
        accessor_factory=accessor,
        clock=lambda: now[0],
    )
    address = ProcessAddress("web")
    first = await asyncio.gather(*(service.resolve(GRANT, address) for _ in range(9)))
    assert {target.port for target in first} == {3001}
    assert workspace.probes == 1

    # The process now listens elsewhere: known at the latest after a renewal.
    workspace.outputs = [APPS.replace(":3001 ", ":3002 ")]
    now[0] += backends.PORT_REFRESH_SECONDS
    assert (await service.resolve(GRANT, address)).port == 3001
    await asyncio.gather(*service._ports._running.values())
    assert workspace.probes == 2
    assert (await service.resolve(GRANT, address)).port == 3002
    assert workspace.probes == 2


async def test_a_withdrawn_share_counts_for_the_next_request_of_a_burst():
    runners = FakeRunners(process())
    service = service_for(runners, FakeWorkspace(ALIVE))
    burst = [asyncio.create_task(service.resolve(GRANT, API)) for _ in range(5)]
    await asyncio.gather(*burst)
    runners.access = None

    with pytest.raises(BackendError) as refused:
        await service.resolve(GRANT, API)
    assert refused.value.code == "backend_workspace_not_found"


async def test_a_workspace_waiting_for_its_runners_state_is_not_served(monkeypatch):
    runners = FakeRunners(process())
    runners.state = runners.state._replace(current_task_id=uuid.uuid4())
    monkeypatch.setattr(backends, "WORKSPACE_WAIT_SECONDS", 0.0)
    service = service_for(runners, FakeWorkspace(ALIVE))

    with pytest.raises(BackendError) as busy:
        await service.resolve(GRANT, API)
    assert (busy.value.status, busy.value.code) == (503, "backend_unavailable")
