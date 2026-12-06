"""Desktop sessions: runner events, viewer leases and clipboard selection."""

import asyncio
import time
import uuid
from datetime import datetime
from types import SimpleNamespace
from typing import TypedDict
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlparse

import pytest
import socketio
from pydantic import ValidationError
from typing_extensions import override

from apps.accounts.models import User
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.runners.enums import RunnerStatus, TaskStatus, TaskType
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Task, Workspace
from apps.runners.realtime import sio_server
from apps.runners.realtime.desktop_proxy import build_vnc_redirect_url
from apps.runners.realtime.desktop_stream import viewer_query
from apps.runners.repositories.workspaces import WorkspaceRepository
from apps.runners.schemas.workspaces import DesktopViewerIntentIn
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.desktop_sessions import DesktopSessionsService
from apps.runners.services.ports import RunnerRepositories
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import create_member, create_runner, create_workspace

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def state():
    return {
        "port": 6901,
        "guest_ip": "10.100.0.2",
        "viewer": True,
        "computer_use": True,
        "mcp": True,
        "holder_count": 3,
        "generation": 5,
        "epoch": "desktop-epoch",
    }


@pytest.fixture
def service(runner, monkeypatch):
    service = RunnerService(sio_server=AsyncMock())
    service.session_store.set_runner_desktop_epoch(str(runner.id), "desktop-epoch")
    monkeypatch.setattr("apps.runners.services.composition._root.service", service)
    return service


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
    service, runner, workspace, state, send, emit, event
):
    task = Task.objects.create(
        runner=runner,
        workspace=workspace,
        type=TaskType.START_DESKTOP,
        status=TaskStatus.IN_PROGRESS,
    )
    for _ in range(2):
        await send(event, task_id=str(task.id))
        assert service.session_store.get_desktop_info(str(workspace.id)) == state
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
    service, runner, workspace, send, emit
):
    await send("process")
    task = Task.objects.create(
        runner=runner,
        workspace=workspace,
        type=TaskType.STOP_DESKTOP,
        status=TaskStatus.IN_PROGRESS,
    )
    await send("viewer_released", task_id=str(task.id), holder_count=2)
    assert (
        service.session_store.get_desktop_info(str(workspace.id))["holder_count"] == 2
    )
    assert emit.await_args.args[1]["viewer_held"] is True
    await send(
        "viewer_released",
        task_id=str(task.id),
        viewer=False,
        computer_use=False,
        mcp=True,
        holder_count=1,
    )
    assert service.session_store.get_desktop_info(str(workspace.id))["viewer"] is False
    assert emit.await_args.args[1]["computer_use_active"] is False
    assert emit.await_args.args[1]["mcp_active"] is True
    task.refresh_from_db()
    assert task.status == TaskStatus.COMPLETED


@pytest.mark.parametrize("with_task", [False, True])
async def test_stop_clears_route_and_fences_late_active_events(
    service, runner, workspace, state, send, emit, with_task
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
    assert service.session_store.get_desktop_info(str(workspace.id)) is None
    assert service.session_store.state.desktop_versions[str(workspace.id)] == (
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
    assert service.session_store.get_desktop_info(str(workspace.id)) is None
    emit.assert_not_awaited()
    await send("process", generation=6)
    assert service.session_store.get_desktop_info(str(workspace.id))["generation"] == 6


@pytest.mark.parametrize("event", ["started", "stopped"])
@pytest.mark.parametrize(
    "metadata", [{"generation": 4}, {"epoch": "old-epoch"}, {"generation": None}]
)
async def test_stale_or_unversioned_events_cannot_change_state(
    service, workspace, state, send, emit, event, metadata
):
    await send("process")
    emit.reset_mock()
    await send(event, guest_ip="wrong-ip", **metadata)
    assert service.session_store.get_desktop_info(str(workspace.id)) == state
    emit.assert_not_awaited()


async def test_registered_epoch_replaces_previous_runner_process(
    service, workspace, send
):
    await send("process")
    runner_id = service.session_store.state.desktop_runners[str(workspace.id)]
    service.session_store.set_runner_desktop_epoch(runner_id, "new-epoch")
    await send("process", epoch="new-epoch", generation=1)
    await send("stopped")
    assert (
        service.session_store.get_desktop_info(str(workspace.id))["epoch"]
        == "new-epoch"
    )


@pytest.mark.parametrize("event", ["stopped", "viewer_released"])
async def test_delayed_task_completion_cannot_overwrite_a_newer_desktop(
    service, runner, workspace, state, send, emit, monkeypatch, event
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
        service.session_store.record_active_desktop(
            str(workspace.id), newer, runner_id=str(runner.id)
        )

    monkeypatch.setattr(service.tasks, "complete", complete)
    emit.reset_mock()
    await send(event, task_id=str(task.id), viewer=False)
    assert service.session_store.get_desktop_info(str(workspace.id)) == newer
    emit.assert_not_awaited()


@pytest.mark.parametrize("event", ["process", "stopped"])
@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("missing_workspace", [False, True])
async def test_events_require_real_workspace_ownership(
    service, workspace, state, send, emit, event, cached, missing_workspace
):
    if cached:
        await send("process")
        # Force ownership validation against the database with an empty owner cache.
        service.session_store.state.desktop_runners.pop(str(workspace.id))
    emit.reset_mock()
    foreign_runner = str(uuid.uuid4())
    service.session_store.set_runner_desktop_epoch(foreign_runner, state["epoch"])
    await send(
        event,
        sender=foreign_runner,
        workspace_id=str(uuid.uuid4()) if missing_workspace else str(workspace.id),
    )
    assert service.session_store.get_desktop_info(str(workspace.id)) == (
        state if cached else None
    )
    emit.assert_not_awaited()


async def test_foreign_desktop_started_cannot_poison_the_owner_cache(
    service, runner, workspace, state, send, emit
):
    """A self-registered runner of another tenant cannot claim this desktop."""
    foreign_runner = str(uuid.uuid4())
    service.session_store.set_runner_desktop_epoch(foreign_runner, state["epoch"])
    await send("started", sender=foreign_runner)

    assert service.session_store.get_desktop_info(str(workspace.id)) is None
    assert str(workspace.id) not in service.session_store.state.desktop_runners
    emit.assert_not_awaited()
    await send("process")
    assert service.session_store.get_desktop_info(str(workspace.id)) == state


@pytest.mark.parametrize("task_of", ["unknown", "other-workspace", "other-runner"])
async def test_desktop_started_requires_the_runners_task_for_the_workspace(
    service, runner, workspace, organization, send, emit, task_of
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

    assert service.session_store.get_desktop_info(str(workspace.id)) is None
    emit.assert_not_awaited()


@pytest.mark.parametrize(
    ("desktop", "tracked", "generation", "epoch", "active"),
    [
        (True, True, 5, "desktop-epoch", True),
        (False, True, 5, "desktop-epoch", True),
        (False, False, 5, "desktop-epoch", False),
        (False, False, 4, "desktop-epoch", True),
        (True, True, 4, "desktop-epoch", True),
        (False, False, 5, "old-epoch", True),
    ],
)
def test_heartbeat_recovery_and_liveness_fencing(
    service, runner, workspace, state, desktop, tracked, generation, epoch, active
):
    ws_id = str(workspace.id)
    if desktop and generation == 5:
        assert service.session_store.get_desktop_info(ws_id) is None
    else:
        service.session_store.record_active_desktop(
            ws_id, state, runner_id=str(runner.id)
        )
    service.heartbeat_reconciler.handle_heartbeat(
        runner,
        [
            {
                "workspace_id": ws_id,
                "status": "running",
                "desktop": {**state, "generation": generation, "guest_ip": "changed-ip"}
                if desktop
                else None,
                "desktop_epoch": epoch,
                "desktop_generation": generation,
                "desktop_session_tracked": tracked,
            }
        ],
    )
    assert service.session_store.is_desktop_active(ws_id) is active
    if active:
        assert service.session_store.get_desktop_info(ws_id) == (
            {**state, "guest_ip": "changed-ip"}
            if desktop and generation == 5
            else state
        )


@pytest.mark.parametrize("operation", ["stopped", "removed"])
def test_workspace_shutdown_cleans_desktop_state(
    service, runner, workspace, state, operation
):
    ws_id = str(workspace.id)
    service.session_store.record_active_desktop(ws_id, state, runner_id=str(runner.id))
    task = Task.objects.create(
        runner=runner,
        workspace=workspace,
        type=TaskType.STOP_WORKSPACE
        if operation == "stopped"
        else TaskType.REMOVE_WORKSPACE,
        status=TaskStatus.IN_PROGRESS,
    )
    getattr(service.workspace_results, f"handle_workspace_{operation}")(
        str(task.id), ws_id, runner_id=str(runner.id)
    )
    assert service.session_store.get_desktop_info(ws_id) is None
    assert ws_id not in service.session_store.state.desktop_runners
    workspace.refresh_from_db()
    assert workspace.status == (
        WorkspaceStatus.STOPPED if operation == "stopped" else WorkspaceStatus.DELETED
    )


def test_viewer_identity_scopes_the_client_to_user_and_workspace():
    workspace, other_workspace, client = [uuid.uuid4() for _ in range(3)]
    identity = DesktopSessionsService.viewer_identity(workspace, 1, client)

    assert identity == DesktopSessionsService.viewer_identity(workspace, 1, client)
    for other in (
        DesktopSessionsService.viewer_identity(workspace, 2, client),
        DesktopSessionsService.viewer_identity(other_workspace, 1, client),
    ):
        assert other["lease_id"] != identity["lease_id"]
    assert identity["owner_id"] == "1"
    assert uuid.UUID(identity["lease_id"]).version == 5


@pytest.mark.parametrize("revision", [0, -1, True, "1", 1.5])
def test_intent_revisions_are_positive_integers(revision):
    with pytest.raises(ValidationError):
        DesktopViewerIntentIn(viewer_client_id=uuid.uuid4(), intent_revision=revision)


def test_the_proxy_reads_the_viewer_back_from_the_nested_socket_path():
    workspace, client = str(uuid.uuid4()), str(uuid.uuid4())
    outer = parse_qs(urlparse(build_vnc_redirect_url(workspace, client, 7)).query)
    nested = urlparse(outer["path"][0]).query

    assert "token" not in outer
    assert "token" not in nested
    assert viewer_query(nested) == {"viewer_client_id": client, "intent_revision": 7}
    assert viewer_query("token=jwt") is None
    assert viewer_query("viewer_client_id=bad&intent_revision=1") is None


class _Viewer(TypedDict):
    """The viewer a desktop lease call acts for."""

    user: User
    organization_id: uuid.UUID
    viewer_client_id: uuid.UUID


def _leases(*answers):
    service = RunnerService(sio_server=Mock())
    service.desktop_sessions._viewer_workspace = AsyncMock()
    rpc = AsyncMock(side_effect=list(answers))
    service.desktop_sessions._viewer_rpc = rpc
    viewer = _Viewer(
        user=User(id=1), organization_id=uuid.uuid4(), viewer_client_id=uuid.uuid4()
    )
    return service, rpc, viewer


@pytest.mark.parametrize("lease", ["unknown", "expired", "released", "closing"])
async def test_renew_never_recreates_an_ended_intent(lease):
    service, rpc, viewer = _leases({"lease_state": lease, "revision": 3, "epoch": "e"})

    with pytest.raises(ConflictError):
        await service.desktop_sessions.renew_desktop(
            uuid.uuid4(), **viewer, intent_revision=3
        )

    assert [call.args[1] for call in rpc.await_args_list] == ["lease_status"]


async def test_renew_extends_a_matching_lease_and_status_stays_private():
    held = {"lease_state": "held", "revision": 4, "epoch": "e"}
    service, rpc, viewer = _leases(held, held, {**held, "owner_id": "secret"})
    workspace = uuid.uuid4()

    renewed = await service.desktop_sessions.renew_desktop(
        workspace, **viewer, intent_revision=4
    )
    status = await service.desktop_sessions.viewer_desktop_status(workspace, **viewer)

    assert renewed == {"viewer_lease_state": "held", "revision": 4, "epoch": "e"}
    renew = rpc.await_args_list[1]
    assert (renew.args[1], renew.args[2]["epoch"]) == ("renew", "e")
    assert status["viewer_lease_state"] == "held"
    assert "owner_id" not in status
    assert "lease_id" not in status


async def test_start_sends_the_workspace_framebuffer_size(service, workspace, user):
    from apps.runners.domain.desktop import validate_desktop_dimension

    workspace.desktop_width, workspace.desktop_height = 1280, 720
    workspace.save(update_fields=["desktop_width", "desktop_height"])
    create_member(workspace.runner.organization, user)
    emit_to_runner = AsyncMock()
    service.runner_transport.emit_to_runner = emit_to_runner
    service.desktop_sessions._viewer_rpc = AsyncMock(return_value={"epoch": "e"})

    await service.desktop_sessions.start_desktop(
        workspace.id,
        user=user,
        organization_id=workspace.runner.organization_id,
        viewer_client_id=uuid.uuid4(),
        intent_revision=1,
    )

    assert emit_to_runner.await_args is not None
    event, payload = emit_to_runner.await_args.args[1:3]
    assert event == "task:start_desktop"
    assert (payload["desktop_width"], payload["desktop_height"]) == (1280, 720)
    assert validate_desktop_dimension(1080, kind="height") == 1080
    for invalid, message in ((1921, "even"), (200, "between")):
        with pytest.raises(ValueError, match=message):
            validate_desktop_dimension(invalid, kind="width")


SELECTION_FAILED = "Unable to copy the desktop selection. Try again."


def _workspaces_over(stored: Workspace) -> type[WorkspaceRepository]:
    """A workspace repository over one unsaved workspace; no database access."""

    class OneWorkspace(WorkspaceRepository):
        @override
        @staticmethod
        def get_by_id(
            workspace_id: uuid.UUID, *, lock: bool = False
        ) -> Workspace | None:
            return stored if workspace_id == stored.id else None

        @override
        @staticmethod
        def touch_activity(
            workspace: Workspace, *, at: datetime | None = None
        ) -> Workspace:
            return workspace

    return OneWorkspace


@pytest.fixture
def selection(monkeypatch):
    """Clipboard selection over lightweight ports; no database access."""
    runner = Runner(
        id=uuid.uuid4(), organization_id=uuid.uuid4(), status=RunnerStatus.ONLINE
    )
    workspace = Workspace(
        id=uuid.uuid4(), created_by_id=1, active_operation="", runner=runner
    )
    service = RunnerService(
        sio_server=AsyncMock(),
        repositories=RunnerRepositories(workspaces=_workspaces_over(workspace)),
    )
    service.runner_lifecycle.get_workspace = Mock(return_value=workspace)
    service.ownership.ensure_workspace_available = Mock()
    service.runner_transport.call_runner = AsyncMock(
        return_value={"ok": True, "text": "selected"}
    )
    monkeypatch.setattr(
        "apps.organizations.services.OrganizationService.get_active_membership",
        Mock(return_value=SimpleNamespace(role="member")),
    )
    monkeypatch.setattr(
        HarnessSessionRepository,
        "list_busy_computeruse_for_workspace",
        Mock(return_value=[]),
    )
    monkeypatch.setitem(
        service.session_store.state.desktops, str(workspace.id), {"computer_use": False}
    )

    async def copy():
        return await service.desktop_sessions.read_desktop_clipboard(
            workspace.id,
            copy_selection=True,
            user=User(id=1),
            organization_id=workspace.runner.organization_id,
        )

    return SimpleNamespace(service=service, workspace=workspace, copy=copy)


@pytest.mark.parametrize(
    "failure",
    [
        {},
        {"ok": True, "text": 42},
        {"ok": False, "text": "sensitive secret"},
        {"ok": "true", "text": "selection"},
        RuntimeError("sensitive secret"),
        TimeoutError(),
    ],
)
async def test_selection_copy_failures_are_sanitized(selection, failure):
    rpc = selection.service.runner_transport.call_runner
    if isinstance(failure, Exception):
        rpc.side_effect = failure
    else:
        rpc.return_value = failure

    with pytest.raises(ConflictError) as error:
        await selection.copy()

    assert str(error.value) == SELECTION_FAILED
    assert error.value.__cause__ is None


@pytest.mark.parametrize("busy", ["capture", "desktop", "session"])
async def test_selection_copy_waits_for_capture_and_computer_use(
    selection, monkeypatch, busy
):
    if busy == "capture":
        selection.service.ownership.ensure_workspace_available.side_effect = (
            ConflictError("capture lock")
        )
    elif busy == "desktop":
        desktops = selection.service.session_store.state.desktops
        desktops[str(selection.workspace.id)]["computer_use"] = True
    else:
        monkeypatch.setattr(
            HarnessSessionRepository,
            "list_busy_computeruse_for_workspace",
            Mock(return_value=[SimpleNamespace(id=uuid.uuid4())]),
        )

    with pytest.raises(ConflictError):
        await selection.copy()

    selection.service.runner_transport.call_runner.assert_not_awaited()


async def test_selection_copy_is_bounded_by_its_timeout(selection):
    entered = asyncio.Event()

    async def hang(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    selection.service.runner_transport.call_runner.side_effect = hang
    start = time.monotonic()

    with pytest.raises(ConflictError, match="Unable to copy"):
        await selection.copy()

    assert entered.is_set()
    assert time.monotonic() - start < 4.5
    rpc = selection.service.runner_transport.call_runner.await_args
    assert rpc.args[2] == {
        "workspace_id": str(selection.workspace.id),
        "copy_selection": True,
    }
