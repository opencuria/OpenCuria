"""Tests for projecting workspace and process changes onto the frontend bus."""

from __future__ import annotations

import asyncio
import gc
from collections.abc import Mapping
from typing import Any
from unittest.mock import AsyncMock

import pytest
from structlog.testing import capture_logs

from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from apps.runners.repositories.workspaces import WorkspaceRepository
from apps.runners.services.infra.frontend_bus import (
    FrontendBusService,
    ProcessStatusUpdate,
)
from common.generated import realtime_frontend as events
from tests.apps.runners.factories import create_workspace

pytestmark = pytest.mark.django_db


@pytest.fixture
def bus() -> FrontendBusService:
    return FrontendBusService(workspaces=WorkspaceRepository)


def _calls(emit: AsyncMock) -> list[tuple[str, Any, Any, Mapping[str, Any]]]:
    return [
        (str(call.args[0]), call.args[1], call.args[2], call.kwargs)
        for call in emit.await_args_list
    ]


def test_events_outside_a_loop_wait_for_the_commit(
    bus: FrontendBusService,
    frontend: AsyncMock,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Nothing is sent before the originating transaction committed."""
    payload: events.ProcessRemoved = {"workspace_id": "ws-1", "process_id": "p-1"}

    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        bus.forward_to_frontend(events.PROCESS_REMOVED, payload, "ws-1")
    assert frontend.await_count == 0

    for callback in callbacks:
        callback()

    assert _calls(frontend) == [
        (
            "process:removed",
            {"workspace_id": "ws-1", "process_id": "p-1"},
            "ws-1",
            {},
        )
    ]


def test_named_users_clients_receive_the_event_too(
    bus: FrontendBusService,
    frontend: AsyncMock,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """With user ids the event reaches every client of those users."""
    with django_capture_on_commit_callbacks(execute=True):
        bus.forward_to_frontend(
            events.PROCESS_REMOVED,
            {"workspace_id": "ws-1", "process_id": "p-1"},
            "ws-1",
            user_ids=("42", "43"),
        )

    assert _calls(frontend)[0][3] == {"user_ids": ("42", "43")}


def test_events_for_users_reach_only_their_clients(
    bus: FrontendBusService,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: Any,
) -> None:
    emit = AsyncMock()
    monkeypatch.setattr("common.realtime.emit_to_rooms", emit)
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        bus.forward_to_users(
            events.RUNNER_UPDATE_CHANGED, {"runner_id": "r"}, ["42", "43"]
        )
    emit.assert_not_awaited()
    for callback in callbacks:
        callback()
    emit.assert_awaited_once_with(
        "runner:update_changed", {"runner_id": "r"}, ["user:42", "user:43"]
    )


def test_deliveries_on_a_loop_stay_referenced_until_they_finish(
    bus: FrontendBusService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (BE-4 f3458efdf): the bus holds each scheduled delivery.

    The event loop keeps only weak references to tasks; an unreferenced
    delivery could be collected before it ran.
    """
    release = asyncio.Event()
    delivered: list[str] = []

    async def emit(event: object, data: object, workspace_id: str) -> None:
        await release.wait()
        delivered.append(workspace_id)

    monkeypatch.setattr("common.realtime.emit_to_frontend", emit)

    async def scenario() -> None:
        bus.forward_to_frontend(
            events.PROCESS_REMOVED, {"workspace_id": "w", "process_id": "p"}, "w"
        )
        await asyncio.sleep(0)
        gc.collect()
        assert len(bus._deliveries) == 1
        release.set()
        for _ in range(3):
            await asyncio.sleep(0)

    asyncio.run(scenario())

    assert delivered == ["w"]
    assert bus._deliveries == set()


def test_a_failing_emit_is_logged_not_raised(
    bus: FrontendBusService,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Frontend fan-out never fails the caller's work."""
    monkeypatch.setattr(
        "common.realtime.emit_to_frontend",
        AsyncMock(side_effect=ConnectionError("redis down")),
    )

    with (
        capture_logs() as logs,
        django_capture_on_commit_callbacks(execute=True),
    ):
        bus.forward_to_frontend(
            events.PROCESS_REMOVED, {"workspace_id": "w", "process_id": "p"}, "w"
        )

    assert [log["event"] for log in logs] == ["frontend_forward_failed"]
    assert logs[0]["workspace_id"] == "w"


def test_runner_status_reaches_every_live_workspace_of_the_runner(
    bus: FrontendBusService,
    frontend: AsyncMock,
    runner: Runner,
    user: Any,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Deleted and failed workspaces get no runner events."""
    live = create_workspace(runner=runner, name="live", created_by=user)
    create_workspace(runner=runner, name="gone", created_by=user, status="deleted")
    create_workspace(runner=runner, name="broken", created_by=user, status="failed")

    with django_capture_on_commit_callbacks(execute=True):
        bus.forward_runner_status_to_frontend(runner, "offline")
        bus.forward_runner_status_to_frontend(runner, "online")

    assert [(name, data) for name, data, _, _ in _calls(frontend)] == [
        ("runner:offline", {"workspace_id": str(live.id), "runner_id": str(runner.id)}),
        ("runner:online", {"workspace_id": str(live.id), "runner_id": str(runner.id)}),
    ]


def test_workspace_status_goes_to_subscribers_and_the_owner(
    bus: FrontendBusService,
    frontend: AsyncMock,
    workspace: Workspace,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """The payload names status, credential presence and the task."""
    with django_capture_on_commit_callbacks(execute=True):
        bus.forward_workspace_status(workspace, task_id="t-1", status="stopped")
        bus.forward_workspace_status(workspace)

    (_, first, room, recipients), (_, second, _, _) = _calls(frontend)
    assert first == {
        "workspace_id": str(workspace.id),
        "status": "stopped",
        "credentials_present": bool(workspace.credentials_present),
        "task_id": "t-1",
    }
    assert room == str(workspace.id)
    assert recipients == {"user_ids": (str(workspace.created_by_id),)}
    assert second["status"] == workspace.status
    assert "task_id" not in second


def test_process_status_carries_only_the_known_fields(
    bus: FrontendBusService,
    frontend: AsyncMock,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Optional log path and run count are sent only when known."""
    with django_capture_on_commit_callbacks(execute=True):
        bus.push_process_status(ProcessStatusUpdate("w", "p", "running", pid=7))
        bus.push_process_status(
            ProcessStatusUpdate(
                "w",
                "p",
                "exited",
                exit_code=0,
                log_path="/workspace/.logs/p.log",
                run_count=2,
            )
        )

    running, exited = (data for _, data, _, _ in _calls(frontend))
    assert running == {
        "workspace_id": "w",
        "process_id": "p",
        "status": "running",
        "exit_code": None,
        "pid": 7,
    }
    assert exited["log_path"] == "/workspace/.logs/p.log"
    assert exited["run_count"] == 2


def test_unknown_process_statuses_are_refused(
    bus: FrontendBusService, frontend: AsyncMock
) -> None:
    """The frontend only knows four process states."""
    with pytest.raises(ValueError, match="Unknown background process status"):
        bus.push_process_status(ProcessStatusUpdate("w", "p", "paused"))

    assert frontend.await_count == 0


def test_workspace_operations_are_projected_after_the_commit(
    bus: FrontendBusService,
    frontend: AsyncMock,
    workspace: Workspace,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """The committed lifecycle projection is sent, not the caller's guess."""
    with django_capture_on_commit_callbacks(execute=True):
        bus.forward_workspace_operation(str(workspace.id), None)

    [(name, data, room, _)] = _calls(frontend)
    assert name == "workspace:operation_changed"
    assert room == str(workspace.id)
    assert data["workspace_id"] == str(workspace.id)
    assert data["intervention_required"] == workspace.intervention_required
    assert "active_operation" in data
