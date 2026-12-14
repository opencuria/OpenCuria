"""Resolving a granted process name to a workspace port and connecting to it."""

from __future__ import annotations

import asyncio
import uuid

import pytest

from apps.gateway.addresses import ProcessAddress
from apps.gateway.services import backends
from apps.gateway.services.backends import (
    BackendError,
    BackendGrant,
    WorkspaceBackendService,
)
from tests.apps.gateway.backend_fixtures import (
    ALIVE,
    DEAD,
    STARTING,
    FakeRunners,
    FakeWorkspace,
    process,
)

GRANT = BackendGrant(
    workspace_id=uuid.uuid4(), organization_id=uuid.uuid4(), owner_id=7
)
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
    runners.state = runners.state._replace(runner_status="offline")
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


async def test_grants_reach_only_workspaces_their_user_still_owns():
    service = service_for(FakeRunners(process(), owner=False), FakeWorkspace(ALIVE))
    with pytest.raises(BackendError) as foreign:
        await service.resolve(GRANT, API)
    assert foreign.value.status == 404
    assert foreign.value.code == "backend_workspace_not_found"


async def test_websocket_budget_refuses_instead_of_queueing(monkeypatch):
    monkeypatch.setattr(backends, "WEBSOCKETS_PER_WORKSPACE", 1)
    workspace = FakeWorkspace(ALIVE)
    service = service_for(FakeRunners(), workspace)
    target = backends.BackendTarget(
        workspace_id=uuid.uuid4(),
        process_id=uuid.uuid4(),
        process_name="api",
        pid=1200,
        port=3000,
        address=API,
    )
    first = await service.open_stream(target, websocket=True)
    with pytest.raises(BackendError) as busy:
        await service.open_stream(target, websocket=True)
    assert busy.value.status == 503
    await first.aclose()
    await (await service.open_stream(target, websocket=True)).aclose()


async def _instant(_seconds):
    return None
