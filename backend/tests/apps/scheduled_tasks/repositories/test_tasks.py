import uuid
from datetime import UTC, datetime, timedelta

import pytest

from apps.harness.models.sessions import HarnessSession
from apps.organizations.models import Organization
from apps.runners.enums import RunnerStatus
from apps.runners.models.runners import Runner
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from apps.scheduled_tasks.repositories.tasks import ScheduledTaskRepository
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.accounts.factories import create_user
from tests.apps.runners.factories import create_workspace


@pytest.mark.django_db
def test_claim_is_unique_and_advances_schedule_atomically():
    organization = Organization.objects.create(
        name="Org", slug=f"org-{uuid.uuid4().hex}"
    )
    owner = create_user(f"{uuid.uuid4().hex}@example.com", password="secret")
    runner = Runner.objects.create(
        organization=organization,
        api_token_hash=uuid.uuid4().hex,
        status=RunnerStatus.ONLINE,
    )
    workspace = create_workspace(
        runner=runner,
        created_by=owner,
        name="test",
        status=WorkspaceStatus.RUNNING,
    )
    scheduled_for = datetime(2025, 1, 1, 9, tzinfo=UTC)
    next_run = datetime(2025, 1, 2, 9, tzinfo=UTC)
    schedule = ScheduledTask.objects.create(
        organization=organization,
        owner=owner,
        workspace=workspace,
        name="daily",
        prompt="Inspect the repo",
        recurrence="daily",
        local_time="09:00",
        timezone_name="UTC",
        enabled=True,
        next_run_at=scheduled_for,
    )

    claimed = ScheduledTaskRepository.claim(
        schedule, scheduled_for=scheduled_for, next_run_at=next_run
    )
    assert claimed is not None
    assert (
        ScheduledTaskRepository.claim(
            schedule, scheduled_for=scheduled_for, next_run_at=next_run
        )
        is None
    )
    schedule.refresh_from_db()
    assert schedule.next_run_at == next_run
    assert schedule.runs.count() == 1
    assert ScheduledTaskRepository.run_number(claimed) == 1
    manual = ScheduledTaskRepository.create_manual_run(
        schedule, datetime(2024, 12, 31, 9, tzinfo=UTC)
    )
    assert manual.status == ScheduledTaskRun.Status.SKIPPED
    assert ScheduledTaskRepository.run_number(manual) == 2
    assert ScheduledTaskRepository.run_number(claimed) == 1


@pytest.mark.django_db
def test_owner_queries_are_scoped_by_owner_and_organization():
    organization = Organization.objects.create(
        name="Org", slug=f"org-{uuid.uuid4().hex}"
    )
    owner = create_user(f"{uuid.uuid4().hex}@example.com", password="secret")
    other = create_user(f"{uuid.uuid4().hex}@example.com", password="secret")
    runner = Runner.objects.create(
        organization=organization, api_token_hash=uuid.uuid4().hex
    )
    workspace = create_workspace(runner=runner, created_by=owner, name="workspace")
    schedule = ScheduledTask.objects.create(
        organization=organization,
        owner=owner,
        workspace=workspace,
        name="daily",
        prompt="Inspect the repo",
        recurrence="daily",
        local_time="09:00",
        timezone_name="UTC",
        next_run_at=datetime.now(UTC),
    )

    assert (
        ScheduledTaskRepository.get_for_owner(
            schedule.id, organization_id=organization.id, owner_id=owner.id
        )
        == schedule
    )
    assert (
        ScheduledTaskRepository.get_for_owner(
            schedule.id, organization_id=organization.id, owner_id=other.id
        )
        is None
    )
    run = ScheduledTaskRun.objects.create(
        scheduled_task=schedule,
        scheduled_for=datetime.now(UTC),
        status=ScheduledTaskRun.Status.SUCCEEDED,
    )
    ScheduledTaskRepository.delete(schedule)
    run.refresh_from_db()
    assert run.scheduled_task_id == schedule.id
    assert ScheduledTaskRepository.list_runs(schedule, limit=100) == [run]
    assert (
        ScheduledTaskRepository.get_for_owner(
            schedule.id, organization_id=organization.id, owner_id=owner.id
        )
        is None
    )


@pytest.mark.django_db
@pytest.mark.parametrize("outcome", ["claim", "mark_missed"])
def test_one_time_task_disables_itself_after_its_occurrence(outcome):
    organization = Organization.objects.create(
        name="Org", slug=f"org-{uuid.uuid4().hex}"
    )
    owner = create_user(f"{uuid.uuid4().hex}@example.com", password="secret")
    runner = Runner.objects.create(
        organization=organization, api_token_hash=uuid.uuid4().hex
    )
    workspace = create_workspace(runner=runner, created_by=owner, name="w")
    scheduled_for = datetime(2025, 1, 1, 9, tzinfo=UTC)
    schedule = ScheduledTask.objects.create(
        organization=organization,
        owner=owner,
        workspace=workspace,
        name="once",
        prompt="Inspect the repo",
        recurrence="once",
        run_date="2025-01-01",
        local_time="09:00",
        timezone_name="UTC",
        next_run_at=scheduled_for,
    )

    getattr(ScheduledTaskRepository, outcome)(
        schedule, scheduled_for=scheduled_for, next_run_at=None
    )

    schedule.refresh_from_db()
    assert schedule.enabled is False
    assert schedule.next_run_at == scheduled_for
    run = schedule.runs.get()
    assert run.scheduled_for == scheduled_for
    if outcome == "claim":
        assert run.configuration_snapshot["run_date"] == "2025-01-01"
    assert ScheduledTaskRepository.due(datetime.now(UTC)) == []


@pytest.fixture
def claimed(scheduled_run_setup, request):
    """Return a task of the kind ``request.param`` and its claimed occurrence."""
    *_, task = scheduled_run_setup
    due = datetime(2025, 1, 1, 9, tzinfo=UTC)
    task.recurrence, task.next_run_at = request.param, due
    task.save()
    run = ScheduledTaskRepository.claim(
        task,
        scheduled_for=due,
        next_run_at=None if request.param == "once" else due + timedelta(days=1),
    )
    task.refresh_from_db()
    return task, run


@pytest.mark.parametrize("claimed", ["once", "daily"], indirect=True)
def test_a_claim_that_is_given_back_can_be_claimed_again(claimed):
    task, run = claimed

    assert ScheduledTaskRepository.give_back(run)

    task.refresh_from_db()
    assert (task.enabled, task.next_run_at) == (True, run.scheduled_for)
    assert not task.runs.exists()
    # Somebody who gives it back later changes nothing.
    assert not ScheduledTaskRepository.give_back(run)
    again = ScheduledTaskRepository.claim(
        task, scheduled_for=run.scheduled_for, next_run_at=None
    )
    assert again is not None
    assert again.status == ScheduledTaskRun.Status.CLAIMED


@pytest.mark.parametrize("claimed", ["once", "daily"], indirect=True)
@pytest.mark.parametrize(
    "change",
    [
        {"is_deleted": True},
        {"next_run_at": datetime(2024, 1, 1, tzinfo=UTC)},
    ],
)
def test_a_task_that_was_changed_takes_no_claim_back(claimed, change):
    task, run = claimed
    ScheduledTask.objects.filter(id=task.id).update(**change)
    task.refresh_from_db()
    before = (task.enabled, task.next_run_at)

    assert not ScheduledTaskRepository.give_back(run)

    task.refresh_from_db()
    assert (task.enabled, task.next_run_at) == before
    assert task.runs.get().status == ScheduledTaskRun.Status.CLAIMED


@pytest.mark.parametrize("claimed", ["daily"], indirect=True)
def test_a_task_that_was_switched_off_takes_no_claim_back(claimed):
    task, run = claimed
    ScheduledTask.objects.filter(id=task.id).update(enabled=False)
    assert not ScheduledTaskRepository.give_back(run)
    task.refresh_from_db()
    assert not task.enabled


@pytest.mark.parametrize("claimed", ["daily"], indirect=True)
@pytest.mark.parametrize("begun", ["chat", "end", "manual"])
def test_only_a_launch_that_began_nothing_is_given_back(claimed, begun):
    task, run = claimed
    if begun == "chat":
        run.session = HarnessSession.objects.create(
            workspace_id=task.workspace_id, organization_id=task.organization_id
        )
    elif begun == "end":
        run.status = ScheduledTaskRun.Status.ERROR
    else:
        run.trigger = "manual"
    run.save()
    assert not ScheduledTaskRepository.give_back(run)
    assert task.runs.count() == 1
