"""Settlement of scheduled launches whose process is gone."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from apps.harness.models.commands import HarnessCommand, HarnessExecutionHeartbeat
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.runs.recovery import RESTARTED_ERROR
from apps.organizations.models import Organization
from apps.runners.enums import RunnerStatus
from apps.runners.models.runners import Runner
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from apps.scheduled_tasks.repositories.tasks import ScheduledTaskRepository
from apps.scheduled_tasks.services.recovery import (
    MANUAL_LAUNCH_SECONDS,
    ScheduledTaskRecoveryService,
)
from apps.scheduled_tasks.services.tasks import ScheduledTaskService
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.accounts.factories import create_user
from tests.apps.runners.factories import create_workspace

pytestmark = pytest.mark.django_db


@pytest.fixture
def schedule() -> ScheduledTask:
    """Return a daily task of a running workspace."""
    org = Organization.objects.create(
        name="Recovery", slug=f"recovery-{uuid.uuid4().hex}"
    )
    owner = create_user(f"recover-{uuid.uuid4().hex}@example.com")
    runner = Runner.objects.create(
        organization=org, api_token_hash=uuid.uuid4().hex, status=RunnerStatus.ONLINE
    )
    workspace = create_workspace(
        runner=runner, created_by=owner, name="recovery", status=WorkspaceStatus.RUNNING
    )
    return ScheduledTask.objects.create(
        organization=org,
        owner=owner,
        workspace=workspace,
        name="daily",
        prompt="Review",
        recurrence="daily",
        local_time="09:00",
        timezone_name="UTC",
        next_run_at=datetime.now(UTC),
    )


def make_session(schedule: ScheduledTask, **fields: object) -> HarnessSession:
    return HarnessSession.objects.create(
        workspace=schedule.workspace,
        organization_id=schedule.organization_id,
        mode="build",
        agent_name="build",
        **fields,
    )


def make_run(schedule: ScheduledTask, **fields: object) -> ScheduledTaskRun:
    return ScheduledTaskRun.objects.create(
        scheduled_task=schedule, scheduled_for=datetime.now(UTC), **fields
    )


def live_worker() -> uuid.UUID:
    """Return the id of an execution worker that has its row."""
    owner_id = uuid.uuid4()
    now = datetime.now(UTC)
    HarnessExecutionHeartbeat.objects.create(
        owner_id=owner_id, started_at=now, beat_at=now
    )
    return owner_id


def recover() -> int:
    return ScheduledTaskRecoveryService().recover_lost_launches()


@pytest.mark.parametrize(
    ("trigger", "age", "lost"),
    [
        # LEGACY(worker-without-ownership): launched by the previous release.
        ("scheduled", 0, True),
        ("manual", 0, False),
        ("manual", MANUAL_LAUNCH_SECONDS - 60, False),
        ("manual", MANUAL_LAUNCH_SECONDS + 60, True),
    ],
)
def test_a_claim_without_a_worker_ends_unless_an_api_process_may_launch_it(
    schedule, trigger, age, lost
):
    run = make_run(schedule, trigger=trigger)
    ScheduledTaskRun.objects.filter(id=run.id).update(
        created_at=datetime.now(UTC) - timedelta(seconds=age)
    )

    assert recover() == int(lost)

    run.refresh_from_db()
    if lost:
        assert (run.status, run.reason) == ("interrupted", "backend_restart")
        assert run.error == RESTARTED_ERROR
        assert run.finished_at is not None
    else:
        assert run.status == "claimed"


def test_only_launches_of_workers_that_are_gone_are_lost(schedule):
    kept = make_run(schedule, trigger="scheduled", worker_id=live_worker())
    lost = make_run(schedule, trigger="scheduled", worker_id=uuid.uuid4())

    assert recover() == 1

    kept.refresh_from_db()
    lost.refresh_from_db()
    assert (kept.status, lost.status) == ("claimed", "interrupted")
    assert recover() == 0


def test_a_lost_launch_that_began_nothing_is_due_again(schedule):
    """Its worker was killed while the workspace still started."""
    due = schedule.next_run_at
    run = ScheduledTaskRepository.claim(
        schedule,
        scheduled_for=due,
        next_run_at=due + timedelta(days=1),
        worker_id=uuid.uuid4(),
    )
    assert run is not None

    assert recover() == 1

    schedule.refresh_from_db()
    assert schedule.next_run_at == due
    assert not schedule.runs.exists()


def test_a_launch_whose_turn_was_started_goes_on_with_it(schedule):
    """Only the link to the turn was lost, not the turn."""
    session = make_session(schedule, status="busy")
    HarnessMessage.objects.create(session=session, role="assistant", position=2)
    first = HarnessMessage.objects.create(session=session, role="assistant", position=1)
    run = make_run(schedule, session=session, worker_id=uuid.uuid4())

    assert recover() == 1

    run.refresh_from_db()
    assert (run.status, run.assistant_message_id) == ("running", first.id)
    assert run.started_at == first.created_at
    assert run.finished_at is None
    session.refresh_from_db()
    assert session.status == "busy"


def test_a_requested_start_is_waited_for(schedule):
    """The start is a durable command: another worker still carries it out."""
    session = make_session(schedule)
    run = make_run(schedule, session=session, worker_id=uuid.uuid4())
    command = HarnessCommand.objects.create(kind="start", session_id=session.id)

    assert recover() == 0
    run.refresh_from_db()
    assert run.status == "claimed"

    now = datetime.now(UTC)
    HarnessCommand.objects.filter(id=command.id).update(
        state=HarnessCommand.State.COMPLETED,
        owner_id=uuid.uuid4(),
        claimed_at=now,
        completed_at=now,
    )
    assert recover() == 1
    run.refresh_from_db()
    assert run.status == "interrupted"


def test_a_running_run_whose_turn_was_deleted_ends(schedule):
    run = make_run(schedule, status="running", worker_id=live_worker())
    assert recover() == 1
    run.refresh_from_db()
    assert (run.status, run.reason) == ("interrupted", "backend_restart")


def test_a_launch_that_went_on_meanwhile_is_left_alone(schedule, monkeypatch):
    """The launcher linked its turn between the read and the write."""
    run = make_run(schedule, trigger="scheduled", worker_id=uuid.uuid4())
    assistant = HarnessMessage.objects.create(
        session=make_session(schedule), role="assistant"
    )
    service = ScheduledTaskRecoveryService()

    def link_first(session_id, linked):
        ScheduledTaskRun.objects.filter(id=run.id).update(
            assistant_message=assistant, status="running"
        )
        return linked

    monkeypatch.setattr(service.harness, "find_assistant", link_first)
    assert service.recover_lost_launches() == 0
    run.refresh_from_db()
    assert (run.status, run.assistant_message_id) == ("running", assistant.id)


@pytest.mark.parametrize(
    ("finish", "error", "expected", "reason"),
    [
        ("stop", "", "succeeded", ""),
        ("error", "", "error", ""),
        ("stop", "Provider failed", "error", ""),
        ("aborted", "", "succeeded", ""),
        ("aborted", RESTARTED_ERROR, "interrupted", "backend_restart"),
    ],
)
def test_the_outcome_of_the_turn_reaches_the_ledger(
    schedule, finish, error, expected, reason
):
    """Also for a relinked launch, and told apart from a lost turn."""
    completed_at = datetime.now(UTC)
    assistant = HarnessMessage.objects.create(
        session=make_session(schedule),
        role="assistant",
        finish=finish,
        error=error,
        completed_at=completed_at,
    )
    run = make_run(schedule, session=assistant.session, worker_id=uuid.uuid4())
    assert recover() == 1
    run.refresh_from_db()
    assert run.status == "running"

    ScheduledTaskService().complete_assistant_run(assistant.id)

    run.refresh_from_db()
    assert (run.status, run.reason, run.error) == (expected, reason, error)
    assert run.finished_at == completed_at
