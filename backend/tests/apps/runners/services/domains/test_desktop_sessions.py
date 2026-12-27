"""Desktop sessions: heartbeat state, viewer leases and clipboard selection."""

import asyncio
import time
import uuid
from datetime import datetime
from types import SimpleNamespace
from typing import TypedDict
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlparse

import pytest
from pydantic import ValidationError
from typing_extensions import override

from apps.accounts.models import User
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.runners.enums import RunnerStatus, TaskStatus, TaskType
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Task, Workspace
from apps.runners.realtime.desktop_proxy import build_vnc_redirect_url
from apps.runners.realtime.desktop_stream import viewer_query
from apps.runners.repositories.workspaces import WorkspaceRepository
from apps.runners.schemas.workspaces import DesktopViewerIntentIn
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.desktop_sessions import DesktopSessionsService
from apps.runners.services.ports import RunnerRepositories
from common.exceptions import ConflictError, ServiceUnavailableError
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import create_member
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
    assert (service.session_store.get_desktop_info(ws_id) is not None) is active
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


async def test_a_desktop_nobody_told_about_yet_is_not_called_stopped(
    service, runner, workspace, user, state
):
    """An API process that just started must not end the viewers of live desktops."""
    create_member(workspace.organization, user)
    sessions = service.desktop_sessions
    ids = (workspace.id, user, workspace.organization_id)

    async def active() -> object:
        status = await sessions.viewer_desktop_status(
            ids[0], user=ids[1], organization_id=ids[2]
        )
        return status["active"]

    with pytest.raises(ServiceUnavailableError):
        await active()
    with pytest.raises(ServiceUnavailableError):
        await sessions._active_desktop_workspace(
            ids[0], user=ids[1], organization_id=ids[2]
        )
    service.session_store.note_desktop_report(str(runner.id), runner.sid)
    assert await active() is False
    with pytest.raises(ConflictError):
        await sessions._active_desktop_workspace(
            ids[0], user=ids[1], organization_id=ids[2]
        )

    # Connected to another API process: what this one was told is out of date.
    await Runner.objects.filter(pk=runner.pk).aupdate(sid="at-the-new-process")
    with pytest.raises(ServiceUnavailableError):
        await active()
    # A stopped workspace has no desktop, whoever is asked.
    await Workspace.objects.filter(pk=workspace.pk).aupdate(
        status=WorkspaceStatus.STOPPED.value
    )
    assert await active() is False


async def test_start_sends_the_workspace_framebuffer_size(service, workspace, user):
    from apps.runners.domain.desktop import validate_desktop_dimension

    workspace.desktop_width, workspace.desktop_height = 1280, 720
    workspace.save(update_fields=["desktop_width", "desktop_height"])
    create_member(workspace.organization, user)
    emit_to_runner = AsyncMock()
    service.runner_transport.emit_to_runner = emit_to_runner
    service.desktop_sessions._viewer_rpc = AsyncMock(return_value={"epoch": "e"})

    await service.desktop_sessions.start_desktop(
        workspace.id,
        user=user,
        organization_id=workspace.organization_id,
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
        "apps.organizations.services.organizations.OrganizationService.get_active_membership",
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
    # Whether a user took the desktop input over (agents then wait).
    input_status = {"ok": True, "user_control": False, "input_owner": None}
    service.desktop_sessions.desktop_action = AsyncMock(return_value=input_status)

    async def copy():
        return await service.desktop_sessions.read_desktop_clipboard(
            workspace.id,
            copy_selection=True,
            user=User(id=1),
            organization_id=workspace.organization_id,
        )

    return SimpleNamespace(
        service=service, workspace=workspace, copy=copy, input_status=input_status
    )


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


async def test_a_user_in_control_copies_while_computer_use_runs(selection):
    desktops = selection.service.session_store.state.desktops
    desktops[str(selection.workspace.id)]["computer_use"] = True
    selection.input_status.update(user_control=True, input_owner="viewer")

    assert await selection.copy() == "selected"

    selection.service.desktop_sessions.desktop_action.assert_awaited_once_with(
        str(selection.workspace.id), "input_status", {}
    )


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
