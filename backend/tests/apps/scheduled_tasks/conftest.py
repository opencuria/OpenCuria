"""Fixtures shared by the scheduled task tests."""

import uuid

import pytest
from django.utils import timezone

from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.provider_accounts.service import ProviderAccountService
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.runners.enums import RunnerStatus
from apps.runners.models.runners import Runner
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.accounts.factories import create_user
from tests.apps.runners.factories import create_workspace


@pytest.fixture
def scheduled_run_setup(db):
    org = Organization.objects.create(
        name="Scheduled run", slug=f"scheduled-run-{uuid.uuid4().hex}"
    )
    owner = create_user(
        f"scheduled-run-{uuid.uuid4().hex}@example.com", password="secret"
    )
    outsider = create_user(
        f"scheduled-outsider-{uuid.uuid4().hex}@example.com", password="secret"
    )
    Membership.objects.create(user=owner, organization=org, role=MembershipRole.MEMBER)
    Membership.objects.create(
        user=outsider, organization=org, role=MembershipRole.MEMBER
    )
    runner = Runner.objects.create(
        organization=org,
        api_token_hash=uuid.uuid4().hex,
        status=RunnerStatus.ONLINE,
        sid="scheduled-runner",
    )
    workspace = create_workspace(
        runner=runner,
        created_by=owner,
        name="Scheduled chat workspace",
        status=WorkspaceStatus.RUNNING,
    )
    task = ScheduledTask.objects.create(
        organization=org,
        owner=owner,
        workspace=workspace,
        name="Integration run",
        prompt="Review this workspace",
        recurrence="daily",
        local_time="09:00",
        timezone_name="UTC",
        model="openrouter/openai/gpt-test",
        reasoning_effort="high",
        next_run_at="2030-01-01T09:00:00Z",
    )
    ProviderAccountService().save_account(
        user=owner,
        organization_id=org.id,
        provider="openrouter",
        payload={"api_key": "sk-test", "base_url": "https://example.com/v1"},
    )
    return org, owner, outsider, workspace, task


@pytest.fixture
def completed_run(scheduled_run_setup):
    """A running scheduled run whose assistant already finished."""
    org, _, _, workspace, task = scheduled_run_setup
    session = HarnessSession.objects.create(
        workspace=workspace, organization_id=org.id, mode="build", agent_name="build"
    )
    assistant = HarnessMessage.objects.create(
        session=session, role="assistant", completed_at=timezone.now(), finish="stop"
    )
    return ScheduledTaskRun.objects.create(
        scheduled_task=task,
        scheduled_for=timezone.now(),
        session=session,
        assistant_message=assistant,
        status=ScheduledTaskRun.Status.RUNNING,
    )
