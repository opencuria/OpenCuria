"""Tests for the composition of the execution process."""

from __future__ import annotations

from unittest.mock import Mock

from apps.harness.execution.recovery_worker import HarnessRecoveryWorker
from apps.harness.execution.worker import ExecutionWorker
from apps.harness.services import HarnessService
from apps.notifications.services.worker import NotificationWorker
from apps.scheduled_tasks.services.launcher import ScheduledRunLauncher
from apps.scheduled_tasks.services.scheduler import ScheduledTaskScheduler
from config.execution import create_execution_worker


def test_every_supervised_job_is_bound_to_the_one_service() -> None:
    """Scheduled runs and recovered runs go through the execution's service."""
    service = Mock(spec=HarnessService)

    worker = create_execution_worker(service)

    assert isinstance(worker, ExecutionWorker)
    assert worker.service is service
    assert isinstance(worker.scheduler, ScheduledTaskScheduler)
    assert isinstance(worker.scheduler.launcher, ScheduledRunLauncher)
    assert worker.scheduler.launcher.harness is service
    assert isinstance(worker.recovery, HarnessRecoveryWorker)
    assert worker.recovery.publisher is service
    assert isinstance(worker.notifications, NotificationWorker)


def test_each_worker_gets_its_own_jobs() -> None:
    """Two compositions share no job instance."""
    first = create_execution_worker(Mock(spec=HarnessService))
    second = create_execution_worker(Mock(spec=HarnessService))

    assert first.scheduler is not second.scheduler
    assert first.notifications is not second.notifications
    assert first.recovery is not second.recovery
