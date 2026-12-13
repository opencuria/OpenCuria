"""Claimed runs snapshot the locked task configuration and their trigger."""

from __future__ import annotations

import uuid
from datetime import time, timedelta

import pytest
from django.utils import timezone

from apps.organizations.models import Membership, MembershipRole, Organization
from apps.runners.enums import RunnerStatus
from apps.runners.models.runners import Runner
from apps.scheduled_tasks.models import ScheduledTask
from apps.scheduled_tasks.repositories.tasks import ScheduledTaskRepository
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.accounts.factories import create_user
from tests.apps.runners.factories import create_workspace


def make_schedule():
    organization = Organization.objects.create(
        name="Scheduled test", slug=f"scheduled-{uuid.uuid4().hex}"
    )
    owner = create_user(f"{uuid.uuid4().hex}@example.com")
    Membership.objects.create(
        user=owner, organization=organization, role=MembershipRole.MEMBER
    )
    runner = Runner.objects.create(
        organization=organization,
        api_token_hash=uuid.uuid4().hex,
        status=RunnerStatus.ONLINE,
    )
    workspace = create_workspace(
        runner=runner,
        created_by=owner,
        name="scheduled workspace",
        status=WorkspaceStatus.RUNNING,
    )
    task = ScheduledTask.objects.create(
        organization=organization,
        owner=owner,
        workspace=workspace,
        name="Daily review",
        prompt="Original prompt",
        mode="build",
        model="",
        reasoning_effort="",
        skill_ids=[],
        recurrence="daily",
        weekdays=[],
        local_time=time(9),
        timezone_name="UTC",
        next_run_at=timezone.now() + timedelta(hours=1),
    )
    return owner, organization, workspace, task


@pytest.mark.django_db(transaction=True)
def test_claim_snapshots_locked_task_configuration_not_stale_due_object():
    _, _, _, task = make_schedule()
    due = task.next_run_at
    stale_task = ScheduledTask.objects.get(id=task.id)
    ScheduledTask.objects.filter(id=task.id).update(
        prompt="Edited prompt",
        mode="plan",
        model="",
        reasoning_effort="",
        harness_id="claude",
    )

    run = ScheduledTaskRepository.claim(
        stale_task, scheduled_for=due, next_run_at=due + timedelta(days=1)
    )

    assert run is not None
    assert run.configuration_snapshot["prompt"] == "Edited prompt"
    assert run.configuration_snapshot["mode"] == "plan"
    assert run.configuration_snapshot["model"] == ""
    assert run.configuration_snapshot["reasoning_effort"] == ""
    assert run.configuration_snapshot["harness_id"] == "claude"
    assert run.configuration_snapshot["workspace_id"] == str(task.workspace_id)
    assert "owner_id" not in run.configuration_snapshot
    assert run.trigger == "scheduled"


@pytest.mark.django_db(transaction=True)
def test_manual_claim_snapshots_configuration_and_marks_trigger():
    _, _, _, task = make_schedule()

    run = ScheduledTaskRepository.create_manual_run(task, timezone.now())

    assert run.trigger == "manual"
    assert run.configuration_snapshot["prompt"] == "Original prompt"
    assert run.configuration_snapshot["model"] == ""
