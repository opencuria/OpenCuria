"""Process composition for execution and its supervised application jobs.

The harness owns command execution. Application wiring belongs here so it never
imports scheduled-task or notification implementations built on harness events.
"""

from apps.harness.execution.recovery_worker import HarnessRecoveryWorker
from apps.harness.execution.worker import ExecutionWorker, SupervisedJobs
from apps.harness.plugin_setup import PluginSetupWorker
from apps.harness.services import HarnessService
from apps.notifications.services.worker import NotificationWorker
from apps.scheduled_tasks.services.launcher import ScheduledRunLauncher
from apps.scheduled_tasks.services.scheduler import ScheduledTaskScheduler


def create_execution_worker(service: HarnessService) -> ExecutionWorker:
    """Bind explicit lifecycle ports at the process composition boundary."""
    return ExecutionWorker(
        service,
        SupervisedJobs(
            scheduler=ScheduledTaskScheduler(
                launcher=ScheduledRunLauncher(harness=service)
            ),
            notifications=NotificationWorker(),
            recovery=HarnessRecoveryWorker(service),
            plugin_setups=PluginSetupWorker(),
        ),
    )
