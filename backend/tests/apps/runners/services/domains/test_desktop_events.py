"""Runner desktop events: owner-only, generation-fenced, published to the frontend."""

import uuid
from unittest.mock import AsyncMock

import pytest
import socketio

from apps.runners.enums import TaskStatus, TaskType
from apps.runners.models.workspaces import Task
from apps.runners.realtime import sio_server
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.desktop_events import DesktopEventsService
from tests.apps.runners.factories import create_runner, create_workspace
from tests.apps.runners.services.domains.desktop_fixtures import (
    desktop_service,
    desktop_state,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def state():
    return desktop_state()


@pytest.fixture
def service(runner, monkeypatch):
    return desktop_service(runner, monkeypatch)


@pytest.fixture
def events(service: RunnerService) -> DesktopEventsService:
    """The domain the runner's desktop events reach through Socket.IO."""
    return service.desktop_events


@pytest.fixture
def emit(monkeypatch):
    emit = AsyncMock()
    monkeypatch.setattr("common.realtime.emit_to_frontend", emit)
    return emit


@pytest.fixture
def send(service, runner, workspace, state, monkeypatch):
    server = socketio.AsyncServer(async_mode="asgi")
    sio_server._register_event_handlers(server)

    async def send(event, *, sender=None, **payload):
        monkeypatch.setattr(
            sio_server,
            "_require_runner_id",
            AsyncMock(return_value=sender or str(runner.id)),
        )
        data = {
            **state,
            "workspace_id": str(workspace.id),
            "task_id": str(uuid.uuid4()),
            **payload,
        }
        if data["task_id"] is None:
            del data["task_id"]  # Runner announcements without a task.
        await server.handlers["/"][f"desktop:{event}"]("sid", data)

    return send


@pytest.mark.parametrize("event", ["started", "process"])
async def test_active_events_publish_complete_state(
    service, events, runner, workspace, state, send, emit, event
):
    task = Task.objects.create(
        runner=runner,
        workspace=workspace,
        type=TaskType.START_DESKTOP,
        status=TaskStatus.IN_PROGRESS,
    )
    for _ in range(2):
        await send(event, task_id=str(task.id))
        assert events.session_store.get_desktop_info(str(workspace.id)) == state
        summary = emit.await_args.args[1]
        assert summary["proxy_url"] == f"/ws/desktop/{workspace.id}/"
        assert summary["computer_use_active"] is True
        assert summary["mcp_active"] is True
        assert summary["viewer_held"] is True
        assert summary["holder_count"] == 3
        assert summary["generation"] == 5
        assert summary["epoch"] == state["epoch"]
    assert emit.await_count == 2
    task.refresh_from_db()
    assert task.status == (
        TaskStatus.COMPLETED if event == "started" else TaskStatus.IN_PROGRESS
    )


async def test_viewer_release_keeps_remaining_holders(
    service, events, runner, workspace, send, emit
):
    await send("process")
    task = Task.objects.create(
        runner=runner,
        workspace=workspace,
        type=TaskType.STOP_DESKTOP,
        status=TaskStatus.IN_PROGRESS,
    )
    await send("viewer_released", task_id=str(task.id), holder_count=2)
    assert events.session_store.get_desktop_info(str(workspace.id))["holder_count"] == 2
    assert emit.await_args.args[1]["viewer_held"] is True
    await send(
        "viewer_released",
        task_id=str(task.id),
        viewer=False,
        computer_use=False,
        mcp=True,
        holder_count=1,
    )
    assert events.session_store.get_desktop_info(str(workspace.id))["viewer"] is False
    assert emit.await_args.args[1]["computer_use_active"] is False
    assert emit.await_args.args[1]["mcp_active"] is True
    task.refresh_from_db()
    assert task.status == TaskStatus.COMPLETED


@pytest.mark.parametrize("with_task", [False, True])
async def test_stop_clears_route_and_fences_late_active_events(
    service, events, runner, workspace, state, send, emit, with_task
):
    await send("process")
    task = (
        Task.objects.create(
            runner=runner,
            workspace=workspace,
            type=TaskType.STOP_DESKTOP,
            status=TaskStatus.IN_PROGRESS,
        )
        if with_task
        else None
    )
    await send("stopped", task_id=str(task.id) if task else None)
    assert events.session_store.get_desktop_info(str(workspace.id)) is None
    assert events.session_store.state.desktop_versions[str(workspace.id)] == (
        str(runner.id),
        state["epoch"],
        5,
        False,
    )
    assert emit.await_args.args[0] == "desktop:stopped"
    if task:
        task.refresh_from_db()
        assert task.status == TaskStatus.COMPLETED
    emit.reset_mock()
    await send("process")
    assert events.session_store.get_desktop_info(str(workspace.id)) is None
    emit.assert_not_awaited()
    await send("process", generation=6)
    assert events.session_store.get_desktop_info(str(workspace.id))["generation"] == 6


@pytest.mark.parametrize("event", ["started", "stopped"])
@pytest.mark.parametrize(
    "metadata", [{"generation": 4}, {"epoch": "old-epoch"}, {"generation": None}]
)
async def test_stale_or_unversioned_events_cannot_change_state(
    service, events, workspace, state, send, emit, event, metadata
):
    await send("process")
    emit.reset_mock()
    await send(event, guest_ip="wrong-ip", **metadata)
    assert events.session_store.get_desktop_info(str(workspace.id)) == state
    emit.assert_not_awaited()


async def test_a_restarted_runner_counts_its_desktops_from_the_start(
    events, workspace, state, send
):
    """The desktop epoch is kept over a runner restart, its generations are not."""
    await send("process")
    runner_id = events.session_store.state.desktop_runners[str(workspace.id)]
    await send("process", generation=1)
    assert events.session_store.get_desktop_info(str(workspace.id)) == state

    events.session_store.set_runner_epochs(
        runner_id, desktop=state["epoch"], process="process-2"
    )
    await send("process", generation=1)
    assert events.session_store.get_desktop_info(str(workspace.id)) == {
        **state,
        "generation": 1,
    }


async def test_registered_epoch_replaces_previous_runner_process(
    service, events, workspace, send
):
    await send("process")
    runner_id = events.session_store.state.desktop_runners[str(workspace.id)]
    events.session_store.set_runner_epochs(
        runner_id, desktop="new-epoch", process="process-2"
    )
    await send("process", epoch="new-epoch", generation=1)
    await send("stopped")
    assert (
        events.session_store.get_desktop_info(str(workspace.id))["epoch"] == "new-epoch"
    )


@pytest.mark.parametrize("event", ["stopped", "viewer_released"])
async def test_delayed_task_completion_cannot_overwrite_a_newer_desktop(
    service, events, runner, workspace, state, send, emit, monkeypatch, event
):
    await send("process")
    task = Task.objects.create(
        runner=runner,
        workspace=workspace,
        type=TaskType.STOP_DESKTOP,
        status=TaskStatus.IN_PROGRESS,
    )
    newer = {**state, "generation": 6}

    def complete(_task):
        events.session_store.record_active_desktop(
            str(workspace.id), newer, runner_id=str(runner.id)
        )

    monkeypatch.setattr(service.tasks, "complete", complete)
    emit.reset_mock()
    await send(event, task_id=str(task.id), viewer=False)
    assert events.session_store.get_desktop_info(str(workspace.id)) == newer
    emit.assert_not_awaited()


@pytest.mark.parametrize("event", ["process", "stopped"])
@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("missing_workspace", [False, True])
async def test_events_require_real_workspace_ownership(
    service, events, workspace, state, send, emit, event, cached, missing_workspace
):
    if cached:
        await send("process")
        # Force ownership validation against the database with an empty owner cache.
        events.session_store.state.desktop_runners.pop(str(workspace.id))
    emit.reset_mock()
    foreign_runner = str(uuid.uuid4())
    events.session_store.set_runner_epochs(
        foreign_runner, desktop=state["epoch"], process="foreign"
    )
    await send(
        event,
        sender=foreign_runner,
        workspace_id=str(uuid.uuid4()) if missing_workspace else str(workspace.id),
    )
    assert events.session_store.get_desktop_info(str(workspace.id)) == (
        state if cached else None
    )
    emit.assert_not_awaited()


async def test_foreign_desktop_started_cannot_poison_the_owner_cache(
    service, events, runner, workspace, state, send, emit
):
    """A self-registered runner of another tenant cannot claim this desktop."""
    foreign_runner = str(uuid.uuid4())
    events.session_store.set_runner_epochs(
        foreign_runner, desktop=state["epoch"], process="foreign"
    )
    await send("started", sender=foreign_runner)

    assert events.session_store.get_desktop_info(str(workspace.id)) is None
    assert str(workspace.id) not in events.session_store.state.desktop_runners
    emit.assert_not_awaited()
    await send("process")
    assert events.session_store.get_desktop_info(str(workspace.id)) == state


@pytest.mark.parametrize("task_of", ["unknown", "other-workspace", "other-runner"])
async def test_desktop_started_requires_the_runners_task_for_the_workspace(
    service, events, runner, workspace, organization, send, emit, task_of
):
    task_id = str(uuid.uuid4())
    if task_of != "unknown":
        other_runner = (
            runner if task_of == "other-workspace" else create_runner(organization)
        )
        other_workspace = (
            create_workspace(runner=runner, created_by=workspace.created_by)
            if task_of == "other-workspace"
            else workspace
        )
        task = Task.objects.create(
            runner=other_runner,
            workspace=other_workspace,
            type=TaskType.START_DESKTOP,
            status=TaskStatus.IN_PROGRESS,
        )
        task_id = str(task.id)

    await send("started", task_id=task_id)

    assert events.session_store.get_desktop_info(str(workspace.id)) is None
    emit.assert_not_awaited()


async def test_a_started_announcement_without_task_records_but_stays_quiet(
    service, events, workspace, state, send, emit
):
    await send("started", task_id="")  # a reconnect announcement names no task
    assert events.session_store.get_desktop_info(str(workspace.id)) == state
    emit.assert_not_awaited()


async def test_a_stop_with_a_malformed_task_id_changes_nothing(
    service, events, workspace, state, send, emit
):
    await send("process")
    emit.reset_mock()
    await send("stopped", task_id="not-a-task")
    assert events.session_store.get_desktop_info(str(workspace.id)) == state
    emit.assert_not_awaited()


async def test_a_release_of_an_unknown_task_still_updates_the_holders(
    service, events, workspace, send, emit
):
    await send("process")
    await send("viewer_released", viewer=False, holder_count=1)
    info = events.session_store.get_desktop_info(str(workspace.id))
    assert info is not None
    assert (info["viewer"], info["holder_count"]) == (False, 1)
    assert emit.await_args.args[0] == "desktop:viewer_released"
    assert emit.await_args.args[1]["viewer_held"] is False


async def test_a_release_by_another_runners_task_is_refused(
    service, events, runner, organization, workspace, send, emit
):
    await send("process")
    task = Task.objects.create(
        runner=create_runner(organization),
        workspace=workspace,
        type=TaskType.STOP_DESKTOP,
        status=TaskStatus.IN_PROGRESS,
    )
    emit.reset_mock()
    await send("viewer_released", task_id=str(task.id), viewer=False)
    task.refresh_from_db()
    assert task.status == TaskStatus.IN_PROGRESS
    assert events.session_store.get_desktop_info(str(workspace.id))["viewer"] is True
    emit.assert_not_awaited()
