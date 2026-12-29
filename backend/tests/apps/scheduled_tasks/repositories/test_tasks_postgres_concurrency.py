"""PostgreSQL concurrency guarantees for scheduled dispatch and admission."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.db import connections

from apps.accounts.models import User
from apps.harness.models.sessions import HarnessSession
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.services import HarnessService
from apps.organizations.models import Organization
from apps.runners.enums import RunnerStatus
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from apps.runners.repositories.workspaces import WorkspaceRepository
from apps.scheduled_tasks.models import ScheduledTask
from apps.scheduled_tasks.repositories.tasks import ScheduledTaskRepository
from common.workspace_lifecycle import WorkspaceOperation, WorkspaceStatus
from tests.apps.accounts.factories import create_user
from tests.apps.runners.factories import create_workspace


@pytest.fixture
def schedule_graph(db: Any) -> tuple[Organization, User, Workspace]:
    """Create a running workspace with all relations needed by dispatch."""
    organization = Organization.objects.create(
        name="Concurrency Org", slug=f"concurrency-{uuid.uuid4().hex}"
    )
    owner = create_user(f"{uuid.uuid4().hex}@example.com", password="test-only")
    runner = Runner.objects.create(
        organization=organization,
        api_token_hash=uuid.uuid4().hex,
        status=RunnerStatus.ONLINE,
    )
    organization.workspace_auto_stop_timeout_minutes = 5
    organization.save(update_fields=["workspace_auto_stop_timeout_minutes"])
    workspace = create_workspace(
        runner=runner,
        created_by=owner,
        name="Concurrency workspace",
        status=WorkspaceStatus.RUNNING,
        last_activity_at=datetime.now(UTC) - timedelta(hours=1),
    )
    return organization, owner, workspace


def _create_schedule(
    organization: Organization, owner: User, workspace: Workspace
) -> ScheduledTask:
    scheduled_for = datetime.now(UTC) + timedelta(minutes=1)
    return ScheduledTask.objects.create(
        organization=organization,
        owner=owner,
        workspace=workspace,
        name="Concurrency schedule",
        prompt="Inspect the repository",
        recurrence="daily",
        local_time="09:00",
        timezone_name="UTC",
        next_run_at=scheduled_for,
    )


def _create_root_session(
    workspace: Workspace, organization: Organization
) -> HarnessSession:
    return HarnessSession.objects.create(
        workspace=workspace,
        organization_id=organization.id,
    )


def _reserve(session: HarnessSession, *, scheduled: bool) -> bool:
    """Admit a run of *session* that stores nothing else."""
    return bool(
        HarnessService().reserve_run(session, lambda: True, scheduled=scheduled)
    )


def _postgres_call(
    barrier: threading.Barrier, callback: Callable[[], Any]
) -> tuple[int, Any]:
    """Open a thread-local Django connection and synchronize before work."""
    db_connection = connections["default"]
    try:
        db_connection.ensure_connection()
        with db_connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            backend_pid = cursor.fetchone()[0]
        barrier.wait(timeout=10)
        return backend_pid, callback()
    finally:
        connections.close_all()


def _run_concurrently(
    callbacks: tuple[Callable[[], Any], Callable[[], Any]],
) -> tuple[tuple[int, Any], tuple[int, Any]]:
    barrier = threading.Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = (
            executor.submit(_postgres_call, barrier, callback) for callback in callbacks
        )
        return first.result(timeout=20), second.result(timeout=20)


def _run_in_thread(callback: Callable[[], Any]) -> tuple[int, Any]:
    """Run a DB operation on its own connection, synchronized with the test."""
    barrier = threading.Barrier(2)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(_postgres_call, barrier, callback)
        barrier.wait(timeout=10)
        return future.result(timeout=20)


@pytest.mark.django_db(transaction=True)
def test_concurrent_claims_claim_one_occurrence_and_advance_once(
    schedule_graph: tuple[Organization, User, Workspace],
) -> None:
    organization, owner, workspace = schedule_graph
    schedule = _create_schedule(organization, owner, workspace)
    scheduled_for = schedule.next_run_at
    next_run_at = scheduled_for + timedelta(days=1)

    (pid_a, claim_a), (pid_b, claim_b) = _run_concurrently(
        (
            lambda: ScheduledTaskRepository.claim(
                schedule, scheduled_for=scheduled_for, next_run_at=next_run_at
            ),
            lambda: ScheduledTaskRepository.claim(
                schedule, scheduled_for=scheduled_for, next_run_at=next_run_at
            ),
        )
    )

    assert pid_a != pid_b
    assert sorted([claim_a is not None, claim_b is not None]) == [False, True]
    schedule.refresh_from_db()
    assert schedule.next_run_at == next_run_at
    assert schedule.runs.count() == 1
    assert schedule.runs.get().status == "claimed"


@pytest.mark.django_db(transaction=True)
def test_a_task_created_twice_at_once_is_saved_once(
    schedule_graph: tuple[Organization, User, Workspace],
) -> None:
    organization, owner, workspace = schedule_graph
    task_id = uuid.uuid4()

    def create() -> ScheduledTask:
        return ScheduledTaskRepository.create(
            id=task_id,
            organization_id=organization.id,
            owner_id=owner.id,
            workspace_id=workspace.id,
            name="Later",
            prompt="Inspect the repository",
            local_time="09:00",
            next_run_at=datetime.now(UTC) + timedelta(days=1),
        )

    (_, first), (_, second) = _run_concurrently((create, create))
    assert first == second == ScheduledTask.objects.get()
    assert first.id == task_id


@pytest.mark.django_db(transaction=True)
def test_concurrent_scheduled_roots_reserve_workspace_once(
    schedule_graph: tuple[Organization, User, Workspace],
) -> None:
    organization, _, workspace = schedule_graph
    session_a = _create_root_session(workspace, organization)
    session_b = _create_root_session(workspace, organization)

    (pid_a, reserved_a), (pid_b, reserved_b) = _run_concurrently(
        (
            lambda: _reserve(session_a, scheduled=True),
            lambda: _reserve(session_b, scheduled=True),
        )
    )

    assert pid_a != pid_b
    assert sorted([reserved_a, reserved_b]) == [False, True]
    assert (
        HarnessSession.objects.filter(
            workspace=workspace, parent__isnull=True, status="busy"
        ).count()
        == 1
    )


@pytest.mark.django_db(transaction=True)
def test_auto_stop_and_scheduled_admission_serialize_on_workspace(
    schedule_graph: tuple[Organization, User, Workspace],
) -> None:
    organization, _, workspace = schedule_graph
    session = _create_root_session(workspace, organization)
    timeout = organization.workspace_auto_stop_timeout_minutes
    assert timeout == 5
    idle_before = datetime.now(UTC) - timedelta(minutes=timeout)

    (pid_stop, stop_claim), (pid_run, run_reserved) = _run_concurrently(
        (
            lambda: WorkspaceRepository.claim_auto_stop(
                workspace.id,
                idle_before=idle_before,
                expected_timeout_minutes=timeout,
                has_busy_agent=HarnessSessionRepository.has_busy_for_workspace,
            ),
            lambda: _reserve(session, scheduled=True),
        )
    )

    assert pid_stop != pid_run
    workspace.refresh_from_db()
    session.refresh_from_db()
    if stop_claim is not None:
        assert stop_claim.active_operation == WorkspaceOperation.STOPPING
        assert run_reserved is False
        assert session.status == "idle"
    else:
        assert run_reserved is True
        assert workspace.active_operation is None
        assert session.status == "busy"


@pytest.mark.django_db(transaction=True)
def test_manual_reservation_is_allowed_after_a_scheduled_one(
    schedule_graph: tuple[Organization, User, Workspace],
) -> None:
    organization, _owner, workspace = schedule_graph
    scheduled_session = _create_root_session(workspace, organization)
    manual_session = _create_root_session(workspace, organization)

    scheduled_pid, scheduled_reserved = _run_in_thread(
        lambda: _reserve(scheduled_session, scheduled=True)
    )
    manual_pid, manual_reserved = _run_in_thread(
        lambda: _reserve(manual_session, scheduled=False)
    )

    assert scheduled_pid != manual_pid
    assert scheduled_reserved is True
    assert manual_reserved is True


@pytest.mark.django_db(transaction=True)
def test_a_manual_reservation_blocks_a_later_scheduled_one(
    schedule_graph: tuple[Organization, User, Workspace],
) -> None:
    """User activity wins admission over a schedule (fresh workspace)."""
    organization, owner, workspace = schedule_graph
    manual_first_workspace = create_workspace(
        runner=workspace.runner,
        created_by=owner,
        name="Manual-first workspace",
        status=WorkspaceStatus.RUNNING,
    )
    manual_first = _create_root_session(manual_first_workspace, organization)
    scheduled_second = _create_root_session(manual_first_workspace, organization)
    manual_first_pid, manual_first_reserved = _run_in_thread(
        lambda: _reserve(manual_first, scheduled=False)
    )
    scheduled_second_pid, scheduled_second_reserved = _run_in_thread(
        lambda: _reserve(scheduled_second, scheduled=True)
    )

    assert manual_first_pid != scheduled_second_pid
    assert manual_first_reserved is True
    assert scheduled_second_reserved is False
    assert HarnessSession.objects.get(id=manual_first.id).status == "busy"
    assert HarnessSession.objects.get(id=scheduled_second.id).status == "idle"
