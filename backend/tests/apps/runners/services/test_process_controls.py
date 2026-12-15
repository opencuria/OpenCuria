"""User process controls by sharing; agent temps may be stopped, never rewritten."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from apps.runners.services.process_controls import (
    ProcessControlService,
    TemporaryProcessControlError,
)
from common.exceptions import NotFoundError
from common.workspace_sharing import WorkspaceSharing
from tests.apps.runners.factories import create_member

pytestmark = pytest.mark.django_db(transaction=True)


def _process(
    kind: str, status: str = "running", preview_key: str | None = None
) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(), kind=kind, status=status, preview_key=preview_key
    )


@pytest.fixture
def manager(service, monkeypatch) -> AsyncMock:
    manager = AsyncMock()
    monkeypatch.setattr(service, "process_manager", manager)
    return manager


@pytest.fixture
def controls(service, manager) -> ProcessControlService:
    return ProcessControlService(service)


@pytest.fixture
def owner(user, organization):
    return create_member(organization, user)


async def test_owners_see_persistent_processes_and_running_temps(
    controls, manager, owner, organization, workspace
):
    shown = [_process("persistent", "exited"), _process("temp", "running")]
    manager.list_processes.return_value = [*shown, _process("temp", "exited")]
    listed = await controls.list_processes(
        workspace.id, user=owner, organization_id=organization.id, live=True
    )
    assert listed.processes == shown
    assert listed.detailed is True
    manager.list_processes.assert_awaited_once_with(workspace.id, live=True)


@pytest.mark.parametrize("action", ["list", "stop", "restart", "delete"])
async def test_other_members_get_not_found_before_any_process_lookup(
    controls, manager, organization, workspace, action
):
    colleague = create_member(organization)
    call = getattr(
        controls, f"{action}_processes" if action == "list" else f"{action}_process"
    )
    args = (workspace.id,) if action == "list" else (workspace.id, "web")
    with pytest.raises(NotFoundError, match=f"Workspace '{workspace.id}' not found"):
        await call(*args, user=colleague, organization_id=organization.id)
    assert not manager.mock_calls


async def test_temps_can_be_stopped(controls, manager, owner, organization, workspace):
    stopped = _process("temp", "stopped")
    manager.stop_process.return_value = stopped
    result = await controls.stop_process(
        workspace.id, "build", user=owner, organization_id=organization.id
    )
    assert result is stopped
    manager.stop_process.assert_awaited_once_with(workspace.id, "build")


@pytest.mark.parametrize(
    ("action", "message"),
    [("restart", "cannot be restarted"), ("delete", "cannot be deleted")],
)
async def test_temps_are_never_restarted_or_deleted_by_users(
    controls, manager, owner, organization, workspace, action, message
):
    manager.get_process.return_value = _process("temp")
    with pytest.raises(TemporaryProcessControlError, match=message) as refused:
        await getattr(controls, f"{action}_process")(
            workspace.id, "build", user=owner, organization_id=organization.id
        )
    assert refused.value.code == "validation_error"
    getattr(manager, f"{action}_process").assert_not_awaited()


async def test_persistent_processes_restart_as_the_user_and_delete(
    controls, manager, owner, organization, workspace
):
    manager.get_process.return_value = _process("persistent")
    process_id = uuid.uuid4()
    manager.delete_process.return_value = process_id
    await controls.restart_process(
        workspace.id, "web", user=owner, organization_id=organization.id
    )
    deleted = await controls.delete_process(
        workspace.id, "web", user=owner, organization_id=organization.id
    )
    manager.restart_process.assert_awaited_once_with(workspace.id, "web", user=owner)
    assert deleted == process_id


def _share(workspace, sharing: str) -> None:
    workspace.sharing = sharing
    workspace.save(update_fields=["sharing"])


async def test_previews_members_see_only_previewed_processes_without_details(
    controls, manager, organization, workspace
):
    """They open web previews; commands, logs and agent temps stay hidden."""
    _share(workspace, WorkspaceSharing.PREVIEWS)
    member = create_member(organization)
    previewed = _process("persistent", "running", preview_key="k3y")
    manager.list_processes.return_value = [
        previewed,
        _process("persistent", "running"),
        _process("temp", "running", preview_key="t3mp"),
    ]

    listed = await controls.list_processes(
        workspace.id, user=member, organization_id=organization.id, live=True
    )

    assert listed.processes == [previewed]
    assert listed.detailed is False
    # They never trigger a runner reconciliation.
    manager.list_processes.assert_awaited_once_with(workspace.id, live=False)


@pytest.mark.parametrize("sharing", [WorkspaceSharing.USE, WorkspaceSharing.MANAGE])
async def test_members_who_use_a_workspace_see_and_control_its_processes(
    controls, manager, organization, workspace, sharing
):
    _share(workspace, sharing)
    member = create_member(organization)
    shown = [_process("persistent", "exited"), _process("temp", "running")]
    manager.list_processes.return_value = [*shown, _process("temp", "exited")]
    manager.get_process.return_value = _process("persistent")

    listed = await controls.list_processes(
        workspace.id, user=member, organization_id=organization.id, live=True
    )
    await controls.restart_process(
        workspace.id, "web", user=member, organization_id=organization.id
    )

    assert (listed.processes, listed.detailed) == (shown, True)
    manager.list_processes.assert_awaited_once_with(workspace.id, live=True)
    manager.restart_process.assert_awaited_once_with(workspace.id, "web", user=member)


@pytest.mark.parametrize("action", ["stop", "restart", "delete"])
async def test_previews_members_cannot_control_processes(
    controls, manager, organization, workspace, action
):
    _share(workspace, WorkspaceSharing.PREVIEWS)
    member = create_member(organization)
    with pytest.raises(NotFoundError, match=f"Workspace '{workspace.id}' not found"):
        await getattr(controls, f"{action}_process")(
            workspace.id, "web", user=member, organization_id=organization.id
        )
    assert not manager.mock_calls
