"""Reserved workspace tasks: announce the blocking operation, deliver, mark started."""

from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import pytest

from apps.runners.enums import TaskStatus, TaskType
from apps.runners.models.workspaces import Task
from apps.runners.services.composition import RunnerService
from apps.runners.services.infra.task_dispatch import WorkspaceDispatch
from common.generated import realtime_runner as protocol
from common.workspace_lifecycle import WorkspaceOperation

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def dispatcher(service: RunnerService, monkeypatch):
    forward = Mock()
    monkeypatch.setattr(service.frontend_bus, "forward_workspace_operation", forward)
    emit = AsyncMock()
    monkeypatch.setattr(service.runner_transport, "emit_to_runner", emit)
    return service.task_dispatch, forward, emit


def _dispatch(runner, workspace, operation):
    task = Task.objects.create(
        runner=runner, workspace=workspace, type=TaskType.UPDATE_WORKSPACE
    )
    return WorkspaceDispatch(
        runner=runner,
        event=protocol.TASK_UPDATE_WORKSPACE,
        payload={"task_id": str(task.id), "workspace_id": str(workspace.id)},
        task=task,
        workspace=workspace,
        operation=operation,
    )


async def test_the_operation_is_announced_before_the_command_goes_out(
    dispatcher, runner, workspace
):
    tasks, forward, emit = dispatcher
    order: list[str] = []
    forward.side_effect = lambda *_: order.append("announced")
    emit.side_effect = lambda *_: order.append("delivered")
    dispatch = _dispatch(runner, workspace, WorkspaceOperation.UPDATING)

    await tasks.dispatch_workspace_task(dispatch)

    assert order == ["announced", "delivered"]
    forward.assert_called_once_with(str(workspace.id), WorkspaceOperation.UPDATING)
    emit.assert_awaited_once_with(runner, dispatch.event, dispatch.payload)
    assert workspace.active_operation == WorkspaceOperation.UPDATING
    assert dispatch.task.status == TaskStatus.IN_PROGRESS


async def test_a_task_without_operation_is_delivered_silently(
    dispatcher, runner, workspace
):
    tasks, forward, emit = dispatcher
    dispatch = _dispatch(runner, workspace, None)
    await tasks.dispatch_workspace_task(dispatch)
    forward.assert_not_called()
    emit.assert_awaited_once()
    assert workspace.active_operation is None
    assert dispatch.task.status == TaskStatus.IN_PROGRESS


async def test_an_undelivered_command_leaves_the_task_pending(
    dispatcher, runner, workspace
):
    tasks, _, emit = dispatcher
    emit.side_effect = ConnectionError("runner gone")
    dispatch = _dispatch(runner, workspace, WorkspaceOperation.UPDATING)
    with pytest.raises(ConnectionError):
        await tasks.dispatch_workspace_task(dispatch)
    await dispatch.task.arefresh_from_db()
    assert dispatch.task.status == TaskStatus.PENDING
