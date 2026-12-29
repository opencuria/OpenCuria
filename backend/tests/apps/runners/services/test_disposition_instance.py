"""Operations on instance runners: workspaces' to their org, the rest the instance's."""

from __future__ import annotations

import uuid

import pytest

from apps.organizations.models import MembershipRole
from apps.runners.enums import TaskType
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import LifecycleCommand, Workspace
from apps.runners.repositories.lifecycle import NewTask, TaskRepository
from apps.runners.services.disposition import DispositionService
from common.exceptions import NotFoundError
from tests.apps.runners.factories import (
    create_built_image,
    create_member,
    create_org,
    create_runner,
    create_user,
    create_workspace,
)

pytestmark = pytest.mark.django_db

_KNOWN_UNKNOWN = {
    "status": "terminal",
    "instance_id": "process",
    "execution_finished": True,
    "outcome_known": False,
    "quiescent": True,
}


@pytest.fixture
def instance_runner() -> Runner:
    return create_runner(instance=True)


def _operation(runner: Runner, workspace: Workspace | None, task_type: TaskType):
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=task_type,
        )
    )
    return LifecycleCommand.objects.select_related("task__runner").get(task=task)


def test_workspace_operations_on_instance_runners_belong_to_the_workspace_org(
    instance_runner, organization
):
    owner = create_member(organization)
    workspace = create_workspace(
        runner=instance_runner,
        organization=organization,
        created_by=owner,
        base_image_instance=create_built_image(instance_runner),
    )
    row = _operation(instance_runner, workspace, TaskType.STOP_WORKSPACE)
    other = create_org()
    stranger = create_member(other, role=MembershipRole.ADMIN)

    assert DispositionService.authorized(owner, organization.id, row.task_id)
    with pytest.raises(NotFoundError):
        DispositionService.authorized(stranger, other.id, row.task_id)


def test_other_operations_on_instance_runners_belong_to_the_instance(
    instance_runner, organization
):
    row = _operation(instance_runner, None, TaskType.BUILD_IMAGE)
    admin = create_member(organization, role=MembershipRole.ADMIN)
    root = create_member(organization, create_user("root", is_superuser=True))

    with pytest.raises(NotFoundError):
        DispositionService.authorized(admin, organization.id, row.task_id)
    state = DispositionService.authorized(root, organization.id, row.task_id)

    assert state.runner.id == instance_runner.id
    actions = DispositionService.permitted_actions(
        state,
        {**_KNOWN_UNKNOWN, "identity": state.identity},
        root,
        organization.id,
    )
    assert actions == ["acknowledge_interrupted"]
