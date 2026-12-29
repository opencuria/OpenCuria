"""Workspace admission: the live interaction fence and serialized run reservation."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from unittest.mock import Mock

import pytest
from asgiref.sync import sync_to_async

from apps.runners.models.workspaces import Task, Workspace
from apps.runners.repositories.workspace_operations import WorkspaceAdmissionRepository
from apps.runners.services.workspace_admission import WorkspaceAdmissionService
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceOperation, WorkspaceStatus

pytestmark = pytest.mark.django_db

admission = WorkspaceAdmissionService()


def _set(workspace: Workspace, **fields: object) -> None:
    for name, value in fields.items():
        setattr(workspace, name, value)
    workspace.save(update_fields=list(fields))


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        (
            {"active_operation": WorkspaceOperation.CAPTURING_IMAGE},
            "currently capturing image",
        ),
        ({"active_operation": WorkspaceOperation.RESETTING}, "currently resetting"),
        ({"active_operation": WorkspaceOperation.UPDATING}, "currently updating"),
        ({"status": WorkspaceStatus.FAILED}, "reset or delete the workspace"),
    ],
)
def test_lifecycle_state_blocks_live_interactions(workspace, fields, message):
    admission.ensure_interactions_available(workspace.id)
    _set(workspace, **fields)
    with pytest.raises(ConflictError, match=message):
        admission.ensure_interactions_available(workspace.id)
    with pytest.raises(ConflictError, match=message):
        admission.interaction_target(workspace.id)


def test_an_unverified_recovery_task_blocks_until_the_runner_answers(workspace, runner):
    _set(workspace, current_task=Task.objects.create(runner=runner, type="stop"))
    with pytest.raises(ConflictError, match="waiting for the runner"):
        admission.ensure_interactions_available(workspace.id)
    _set(workspace, active_operation=WorkspaceOperation.STOPPING)
    admission.ensure_interactions_available(workspace.id)


def test_the_target_routes_to_the_current_runner_unless_gone(workspace, runner):
    target = admission.interaction_target(workspace.id)
    assert target is not None
    assert target.runner.sid == runner.sid
    assert admission.interaction_target(uuid.uuid4()) is None


def test_a_target_carries_what_live_calls_need(workspace, django_assert_num_queries):
    with django_assert_num_queries(1):
        target = admission.interaction_target(workspace.id)
        assert target is not None
        assert target.status == WorkspaceStatus.RUNNING
        assert target.runner.is_online
        assert (target.desktop_width, target.desktop_height) == (
            workspace.desktop_width,
            workspace.desktop_height,
        )


@pytest.mark.django_db(transaction=True)
async def test_live_calls_share_a_target_but_never_an_older_one(workspace):
    reads = await asyncio.gather(
        *(admission.live_target(workspace.id) for _ in range(5))
    )
    # The first read runs alone, those that asked meanwhile share the next one.
    assert len({id(target) for target in reads}) == 2
    await sync_to_async(_set)(
        workspace, active_operation=WorkspaceOperation.CAPTURING_IMAGE
    )
    with pytest.raises(ConflictError, match="capturing image"):
        await admission.live_target(workspace.id)
    assert await admission.live_target(workspace.id, fenced=False) is not None
    assert await admission.live_target(uuid.uuid4()) is None


def test_an_unfenced_target_ignores_lifecycle_operations(workspace):
    _set(workspace, active_operation=WorkspaceOperation.CAPTURING_IMAGE)
    target = admission.interaction_target(workspace.id, fenced=False)
    assert target is not None
    assert target.id == workspace.id


def test_a_manual_run_reserves_on_any_unblocked_workspace(stopped_workspace):
    reserve = Mock(return_value=True)
    assert admission.admit_run(stopped_workspace.id, reserve=reserve)
    reserve.assert_called_once_with()
    assert not admission.admit_run(
        stopped_workspace.id, reserve=Mock(return_value=False)
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"status": WorkspaceStatus.STOPPED},
        {"active_operation": WorkspaceOperation.STOPPING},
    ],
)
def test_a_scheduled_run_needs_a_running_idle_workspace(workspace, fields):
    reserve = Mock(return_value=True)
    assert admission.admit_run(workspace.id, reserve=reserve, scheduled=True)
    _set(workspace, **fields)
    assert not admission.admit_run(workspace.id, reserve=reserve, scheduled=True)
    reserve.assert_called_once_with()


def test_the_fence_refuses_a_run_before_reserving(workspace):
    _set(workspace, active_operation=WorkspaceOperation.RESETTING)
    reserve = Mock(return_value=True)
    with pytest.raises(ConflictError, match="currently resetting"):
        admission.admit_run(workspace.id, reserve=reserve)
    reserve.assert_not_called()


def test_locked_rollback_skips_the_fence_but_needs_the_workspace(workspace):
    _set(workspace, active_operation=WorkspaceOperation.RESETTING)
    action = Mock(return_value=True)
    assert admission.run_locked(workspace.id, action)
    assert not admission.run_locked(uuid.uuid4(), action)
    action.assert_called_once_with()


class _RecordingRepository(WorkspaceAdmissionRepository):
    """Answers admission without a database and records each question."""

    calls: list[tuple[str, uuid.UUID, object]] = []

    @staticmethod
    def interaction_target(
        workspace_id: uuid.UUID, *, fenced: bool = True
    ) -> Workspace | None:
        _RecordingRepository.calls.append(("target", workspace_id, fenced))
        return None

    @staticmethod
    def admit_run(
        workspace_id: uuid.UUID, *, scheduled: bool, reserve: Callable[[], bool]
    ) -> bool:
        _RecordingRepository.calls.append(("admit", workspace_id, scheduled))
        return reserve()


def test_an_injected_repository_answers_every_check():
    service = WorkspaceAdmissionService(repository=_RecordingRepository)
    workspace_id = uuid.uuid4()
    _RecordingRepository.calls = []
    assert service.admit_run(workspace_id, reserve=lambda: True, scheduled=True)
    assert service.interaction_target(workspace_id, fenced=False) is None
    assert _RecordingRepository.calls == [
        ("admit", workspace_id, True),
        ("target", workspace_id, False),
    ]
