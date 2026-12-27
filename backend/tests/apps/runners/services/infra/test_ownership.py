"""Workspace availability for live work and authenticated runner ownership."""

from __future__ import annotations

import uuid

import pytest
from structlog.testing import capture_logs

from apps.runners.enums import RunnerStatus
from apps.runners.exceptions import RunnerOfflineError, WorkspaceStateError
from apps.runners.models.workspaces import Task
from apps.runners.services.infra.ownership import OwnershipService
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceOperation, WorkspaceStatus
from tests.apps.runners.factories import create_runner, take_away

pytestmark = pytest.mark.django_db(transaction=True)

DELETION = [
    WorkspaceStatus.PENDING_DELETION,
    WorkspaceStatus.DELETING,
    WorkspaceStatus.DELETED,
]


@pytest.fixture
def ownership(service) -> OwnershipService:
    return service.ownership


def _set(workspace, **fields: object) -> None:
    for name, value in fields.items():
        setattr(workspace, name, value)
    workspace.save(update_fields=list(fields))


@pytest.mark.parametrize("status", DELETION)
def test_workspaces_being_deleted_are_never_modified(ownership, workspace, status):
    _set(workspace, status=status)
    with pytest.raises(ConflictError, match="pending deletion"):
        ownership.ensure_workspace_available(workspace)
    with pytest.raises(WorkspaceStateError, match="background processes"):
        ownership.ensure_process_dispatchable(workspace)
    with pytest.raises(WorkspaceStateError, match="git operations"):
        ownership.ensure_git_dispatchable(workspace)
    assert not ownership.is_workspace_available(workspace.id)


def test_lifecycle_holds_name_the_running_operation(ownership, workspace, runner):
    assert ownership.is_workspace_available(workspace.id)
    _set(workspace, active_operation=WorkspaceOperation.CAPTURING_IMAGE)
    with pytest.raises(ConflictError, match="is currently capturing image"):
        ownership.ensure_workspace_available(workspace)
    with pytest.raises(WorkspaceStateError, match="is currently capturing image"):
        ownership.ensure_git_dispatchable(workspace)
    _set(
        workspace,
        active_operation=None,
        current_task=Task.objects.create(runner=runner, type="stop_workspace"),
    )
    with pytest.raises(ConflictError, match="waiting for the runner"):
        ownership.ensure_process_dispatchable(workspace)
    assert not ownership.is_workspace_available(workspace.id)
    assert not ownership.is_workspace_available(uuid.uuid4())


async def test_the_async_lookup_applies_the_same_hold(ownership, workspace):
    available = await ownership.available_workspace(workspace.id)
    assert available is not None
    assert available.id == workspace.id
    assert await ownership.available_workspace(uuid.uuid4()) is None
    _set(workspace, active_operation=WorkspaceOperation.RESETTING)
    with pytest.raises(ConflictError, match="currently resetting"):
        await ownership.available_workspace(workspace.id)


def test_live_work_needs_a_running_workspace_on_an_online_runner(
    ownership, workspace, stopped_workspace, runner
):
    assert ownership.running_runner(workspace, "to open a terminal") == runner
    assert ownership.ensure_process_dispatchable(workspace) == runner
    assert ownership.ensure_git_dispatchable(workspace) == runner
    with pytest.raises(WorkspaceStateError, match="must be 'running' to open"):
        ownership.running_runner(stopped_workspace, "to open a terminal")
    with pytest.raises(WorkspaceStateError, match="for background processes"):
        ownership.ensure_process_dispatchable(stopped_workspace)
    with pytest.raises(WorkspaceStateError, match="for git operations"):
        ownership.ensure_git_dispatchable(stopped_workspace)
    _set(runner, status=RunnerStatus.OFFLINE)
    for check in (
        lambda: ownership.running_runner(workspace, "now"),
        lambda: ownership.ensure_process_dispatchable(workspace),
        lambda: ownership.ensure_git_dispatchable(workspace),
    ):
        with pytest.raises(RunnerOfflineError):
            check()


def test_work_for_a_runner_that_is_away_for_a_moment_waits_for_it(
    ownership, workspace, settings
):
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 300
    take_away(workspace.runner, seconds=299)
    assert ownership.running_runner(workspace, "to stop") == workspace.runner
    assert ownership.ensure_process_dispatchable(workspace) == workspace.runner
    take_away(workspace.runner, seconds=301)
    with pytest.raises(RunnerOfflineError):
        ownership.running_runner(workspace, "to stop")


def test_tasks_belong_only_to_their_runner(ownership, runner):
    task = Task.objects.create(runner=runner, type="stop_workspace")
    assert ownership.validate_task_runner(task, str(runner.id))
    assert ownership.validate_task_runner(task, None)
    with capture_logs() as logs:
        assert not ownership.validate_task_runner(task, str(uuid.uuid4()))
    assert logs[0]["reason"] == "task of another runner"


def test_harness_replies_need_the_owning_runner(ownership, workspace, runner):
    assert ownership.validate_harness_workspace_runner(workspace.id, str(runner.id))
    with capture_logs() as logs:
        assert not ownership.validate_harness_workspace_runner(workspace.id, "nope")
        assert not ownership.validate_harness_workspace_runner(
            uuid.uuid4(), str(runner.id)
        )
        assert not ownership.validate_harness_workspace_runner(
            workspace.id, str(create_runner(runner.organization).id)
        )
    assert [entry["reason"] for entry in logs] == [
        "invalid runner_id",
        "workspace not found",
        "workspace not owned",
    ]


async def test_desktop_events_need_the_owning_runner(ownership, workspace, runner):
    workspace_id, runner_id = str(workspace.id), str(runner.id)
    other = str(uuid.uuid4())
    assert await ownership.desktop_event_owned_by_runner(workspace_id, runner_id)
    with capture_logs() as logs:
        for args in (
            ("", runner_id),
            (workspace_id, None),
            ("not-a-uuid", runner_id),
            (workspace_id, "not-a-uuid"),
            (str(uuid.uuid4()), runner_id),
            (workspace_id, other),
        ):
            assert not await ownership.desktop_event_owned_by_runner(*args)
    assert [entry["reason"] for entry in logs] == [
        "missing workspace_id or runner_id",
        "missing workspace_id or runner_id",
        "invalid workspace_id",
        "invalid runner_id",
        "workspace not found",
        "workspace not owned",
    ]


async def test_a_cached_desktop_owner_rejects_other_runners_without_a_query(
    ownership, workspace, runner, django_assert_num_queries
):
    ownership.state.desktop_runners[str(workspace.id)] = str(uuid.uuid4())
    with django_assert_num_queries(0), capture_logs() as logs:
        assert not await ownership.desktop_event_owned_by_runner(
            str(workspace.id), str(runner.id)
        )
    assert logs[0]["reason"] == "workspace of another runner"
