"""Tests for the composition of the execution process."""

from __future__ import annotations

import os
import uuid

import pytest

from apps.harness.contracts.workers import WorkerIdentity, database_client_name
from apps.harness.execution import service as process_service
from apps.harness.execution.commands import RemoteHarnessService
from apps.harness.execution.recovery_worker import HarnessRecoveryWorker
from apps.harness.execution.worker import ExecutionWorker
from apps.harness.plugin_setup import PluginSetupWorker
from apps.harness.services import HarnessService
from apps.notifications.services.worker import NotificationWorker
from apps.scheduled_tasks.services.launcher import ScheduledRunLauncher
from apps.scheduled_tasks.services.scheduler import ScheduledTaskScheduler
from config.execution import create_execution_worker, name_database_clients


@pytest.fixture
def worker(monkeypatch, settings) -> ExecutionWorker:
    """Return the worker of a fresh execution process."""
    monkeypatch.setattr(
        process_service, "_process", process_service._ProcessService(None)
    )
    settings.EXECUTION_HANDOVER_AFTER_SECONDS = 42.0
    return create_execution_worker(WorkerIdentity(uuid.uuid4(), release="r1"))


def test_only_the_runs_use_the_live_service(worker) -> None:
    """What this process starts itself is a request: another worker may admit it."""
    assert isinstance(worker.service, HarnessService)
    facade = process_service.get_harness_service()
    assert isinstance(facade, RemoteHarnessService)
    assert worker.service.leave_message == facade.leave_message
    scheduler = worker.scheduler
    assert isinstance(scheduler, ScheduledTaskScheduler)
    assert isinstance(scheduler.launcher, ScheduledRunLauncher)
    assert scheduler.launcher.harness is facade
    assert scheduler.messages.messages is worker.service.scheduled_messages


def test_everything_carries_the_identity_of_the_worker(worker) -> None:
    owner_id = worker.membership.identity.owner_id
    assert worker.owner_id == owner_id
    assert worker.lane.owner_id == owner_id
    assert worker.service.run_service_for_engine().worker_id == owner_id
    assert isinstance(worker.scheduler, ScheduledTaskScheduler)
    assert worker.scheduler.launcher.worker_id == owner_id


def test_every_supervised_job_is_bound(worker) -> None:
    scheduler = worker.scheduler
    assert isinstance(scheduler, ScheduledTaskScheduler)
    # Only the holder of the scheduler's lease repairs what others left behind.
    assert isinstance(scheduler.repair, HarnessRecoveryWorker)
    assert scheduler.repair.publisher is worker.service
    assert scheduler.repair.workers is worker.membership
    assert isinstance(worker.notifications, NotificationWorker)
    assert isinstance(worker.plugin_setups, PluginSetupWorker)
    assert worker.settings.handover_after == 42.0


def test_the_database_can_tell_the_worker_from_others(monkeypatch) -> None:
    """The others end its connections by name; the server ends frozen ones."""
    monkeypatch.setenv("PGOPTIONS", "-c statement_timeout=5s")
    monkeypatch.setenv("PGAPPNAME", "something-else")
    owner_id = uuid.uuid4()
    name_database_clients(WorkerIdentity(owner_id))
    assert os.environ["PGAPPNAME"] == database_client_name(owner_id)
    assert os.environ["PGOPTIONS"] == (
        "-c statement_timeout=5s -c idle_in_transaction_session_timeout=30s"
    )
