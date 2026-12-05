"""Operator recovery must require exact finished execution and fresh resource proof."""

import uuid
from unittest.mock import AsyncMock

import pytest

from apps.runners.enums import TaskType
from apps.runners.repositories.disposition import DispositionRepository
from apps.runners.repositories.lifecycle import (
    NewTask,
    OperationRepository,
    TaskRepository,
)
from apps.runners.schemas.runners import OperationReleasedOut
from apps.runners.services.disposition import DispositionService, dispose
from common.exceptions import ConflictError

pytestmark = pytest.mark.django_db


def test_acknowledge_preserves_failed_create_disk_and_releases_fence(runner, workspace):
    prior_pin = workspace.base_image_instance_id
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=TaskType.CREATE_WORKSPACE,
            operation_payload={"workspace_id": str(workspace.id), "repos": ["repo"]},
        )
    )
    OperationRepository.intervene(task, "Unknown; manual intervention required")
    row = task.lifecyclecommand
    evidence = {
        "status": "terminal",
        "instance_id": "exclusive-current-process",
        "execution_finished": True,
        "outcome_known": False,
        "quiescent": True,
        "identity": OperationRepository.envelope(row, {}),
        "inventory": {"complete": True},
    }
    for missing in ["execution_finished", "quiescent", "instance_id"]:
        with pytest.raises(ConflictError):
            dispose(
                DispositionRepository.get(runner.organization_id, row.task_id),
                {**evidence, missing: False},
                "acknowledge_interrupted",
            )
    result = dispose(
        DispositionRepository.get(runner.organization_id, row.task_id),
        evidence,
        "acknowledge_interrupted",
    )
    workspace.refresh_from_db()
    assert isinstance(result, OperationReleasedOut)
    assert result.resources_preserved
    assert workspace.current_task_id is None
    assert workspace.status == "failed"
    assert workspace.base_image_instance_id == prior_pin


def test_retry_new_identity_bounded_and_no_create_retry(runner, workspace):
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=TaskType.STOP_WORKSPACE,
        )
    )
    row = task.lifecyclecommand
    evidence = {
        "status": "terminal",
        "instance_id": "process",
        "execution_finished": True,
        "outcome_known": True,
        "quiescent": True,
        "event": "workspace:error",
        "identity": OperationRepository.envelope(row, {}),
    }
    result = dispose(
        DispositionRepository.get(runner.organization_id, row.task_id),
        evidence,
        "retry",
    )
    assert result.operation_id != str(task.id)
    next_task = TaskRepository.get_by_id(result.operation_id)
    assert next_task.lifecyclecommand.payload["task_id"] == str(next_task.id)
    assert next_task.lifecyclecommand.payload["_retry_count"] == 1


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_offline_inspection_never_dispatches(
    runner, workspace, user, organization
):
    from asgiref.sync import sync_to_async

    def setup():
        from apps.organizations.models import Membership

        Membership.objects.get_or_create(
            user=workspace.created_by,
            organization=runner.organization,
            defaults={"role": "member"},
        )
        runner.status = "offline"
        runner.save()
        return TaskRepository.create(
            NewTask(
                task_id=uuid.uuid4(),
                runner=runner,
                workspace=workspace,
                task_type=TaskType.STOP_WORKSPACE,
            )
        )

    task = await sync_to_async(setup)()
    transport = AsyncMock()
    result = await DispositionService().inspect(
        transport, workspace.created_by, runner.organization_id, task.id
    )
    assert result["evidence"]["status"] == "unknown"
    transport.runner_transport.call_runner.assert_not_called()


def test_retry_permission_maps_task_types(runner, workspace, user):
    from apps.accounts.models import APIKeyPermission
    from apps.organizations.models import Membership

    Membership.objects.create(
        user=user, organization=runner.organization, role="member"
    )
    for task_type, permission in [
        ("create_workspace", None),
        ("resume_workspace", APIKeyPermission.WORKSPACES_RESUME),
    ]:
        task = TaskRepository.create(
            NewTask(
                task_id=uuid.uuid4(),
                runner=runner,
                workspace=workspace,
                task_type=task_type,
            )
        )
        assert (
            DispositionService.retry_permission(user, runner.organization_id, task.id)
            == permission
        )
        workspace.current_task = None
        workspace.save(update_fields=["current_task"])


def test_is_active_setter_cannot_revive_retired_definition(runner, user):
    from apps.runners.models.images import ImageDefinition

    definition = ImageDefinition.objects.create(
        organization=runner.organization,
        created_by=user,
        name="retired",
        status="pending_deletion",
    )
    with pytest.raises(ConflictError):
        definition.is_active = True
    definition.refresh_from_db()
    assert definition.status == "pending_deletion"


def test_unrecorded_interrupted_allocation_release_requires_current_scan(
    runner, workspace
):
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=TaskType.CREATE_WORKSPACE,
        )
    )
    OperationRepository.intervene(task, "Unknown allocation interruption")
    row = task.lifecyclecommand
    evidence = {
        "status": "unknown",
        "instance_id": "exclusive",
        "execution_finished": True,
        "outcome_known": False,
        "quiescent": True,
        "identity": OperationRepository.envelope(row, {}),
    }
    with pytest.raises(ConflictError):
        dispose(
            DispositionRepository.get(runner.organization_id, row.task_id),
            {**evidence, "quiescent": False},
            "acknowledge_interrupted",
        )
    released = dispose(
        DispositionRepository.get(runner.organization_id, row.task_id),
        evidence,
        "acknowledge_interrupted",
    )
    assert isinstance(released, OperationReleasedOut)
    assert released.released
    workspace.refresh_from_db()
    assert workspace.status == "failed"
    assert workspace.current_task_id is None


def test_other_owner_requires_admin_and_other_org_hidden(runner, workspace, user):
    from django.contrib.auth import get_user_model

    from apps.organizations.models import Membership, Organization
    from common.exceptions import AuthenticationError, NotFoundError

    other = get_user_model().objects.create_user(
        email="disposition-other@example.com", password="secret"
    )
    Membership.objects.create(
        user=other, organization=runner.organization, role="member"
    )
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=TaskType.STOP_WORKSPACE,
        )
    )
    with pytest.raises(AuthenticationError):
        DispositionService.authorized(other, runner.organization_id, task.id)
    Membership.objects.filter(user=other).update(role="admin")
    assert (
        DispositionService.authorized(
            other, runner.organization_id, task.id
        ).operation_id
        == task.id
    )
    foreign = Organization.objects.create(
        name="foreign-disposition", slug="foreign-disposition"
    )
    Membership.objects.create(user=other, organization=foreign, role="admin")
    with pytest.raises(NotFoundError):
        DispositionService.authorized(other, foreign.id, task.id)


def test_permitted_actions_are_current_evidence_not_task_status(
    runner, workspace, organization
):
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=TaskType.STOP_WORKSPACE,
        )
    )
    row = task.lifecyclecommand
    assert (
        DispositionService.permitted_actions(
            DispositionRepository.get(runner.organization_id, row.task_id),
            {},
            workspace.created_by,
            organization.id,
        )
        == []
    )
    evidence = {
        "status": "terminal",
        "instance_id": "exclusive",
        "quiescent": True,
        "outcome_known": True,
        "execution_finished": True,
        "identity": OperationRepository.envelope(row, {}),
        "event": "workspace:error",
    }
    assert DispositionService.permitted_actions(
        DispositionRepository.get(runner.organization_id, row.task_id),
        evidence,
        workspace.created_by,
        organization.id,
    ) == ["reconcile", "retry"]
    assert "retry" not in DispositionService.permitted_actions(
        DispositionRepository.get(runner.organization_id, row.task_id),
        {**evidence, "quiescent": False},
        workspace.created_by,
        organization.id,
    )
