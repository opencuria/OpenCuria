"""Process composition for execution and its supervised application jobs.

The harness owns command execution. Application wiring belongs here so it never
imports scheduled-task or notification implementations built on harness events.
"""

import os

from django.conf import settings

from apps.harness.contracts.workers import WorkerIdentity, database_client_name
from apps.harness.execution.handover import WorkerHandover
from apps.harness.execution.membership import WorkerMembership
from apps.harness.execution.recovery_worker import HarnessRecoveryWorker
from apps.harness.execution.service import (
    configure_execution_service,
    create_default_harness_service,
)
from apps.harness.execution.worker import (
    ExecutionWorker,
    SupervisedJobs,
    WorkerSettings,
)
from apps.harness.plugin_setup import PluginSetupWorker
from apps.notifications.services.worker import NotificationWorker
from apps.scheduled_tasks.services.launcher import ScheduledRunLauncher
from apps.scheduled_tasks.services.messages import ScheduledMessageDispatcher
from apps.scheduled_tasks.services.scheduler import ScheduledTaskScheduler

#: A transaction in which the client stands still ends after this long.
_FROZEN_TRANSACTION = "-c idle_in_transaction_session_timeout=30s"


def name_database_clients(worker: WorkerIdentity) -> None:
    """Let the database and the other workers end a frozen worker's locks.

    Call it before the first query: libpq reads both for every connection.
    """
    os.environ["PGAPPNAME"] = database_client_name(worker.owner_id)
    options = os.environ.get("PGOPTIONS", "")
    os.environ["PGOPTIONS"] = f"{options} {_FROZEN_TRANSACTION}".strip()


def create_execution_worker(worker: WorkerIdentity) -> ExecutionWorker:
    """Bind explicit lifecycle ports at the process composition boundary."""
    service = create_default_harness_service()
    facade = configure_execution_service(service)
    service.leave_message = facade.leave_message
    membership = WorkerMembership(worker, service.local_runs)
    launcher = ScheduledRunLauncher(harness=facade, worker_id=worker.owner_id)
    return ExecutionWorker(
        service,
        membership,
        SupervisedJobs(
            scheduler=ScheduledTaskScheduler(
                launcher=launcher,
                repair=HarnessRecoveryWorker(service, membership),
                messages=ScheduledMessageDispatcher(
                    launcher, messages=service.scheduled_messages
                ),
            ),
            notifications=NotificationWorker(),
            plugin_setups=PluginSetupWorker(),
        ),
        settings=WorkerSettings(
            handover_after=settings.EXECUTION_HANDOVER_AFTER_SECONDS
        ),
        handover=WorkerHandover(service.handovers, worker.owner_id),
    )
