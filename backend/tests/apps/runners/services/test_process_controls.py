"""User process controls: owner only, agent temps may be stopped but never rewritten."""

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
from tests.apps.runners.factories import create_member

pytestmark = pytest.mark.django_db(transaction=True)


def _process(kind: str, status: str = "running") -> SimpleNamespace:
    return SimpleNamespace(id=uuid.uuid4(), kind=kind, status=status)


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
    assert listed == shown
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
