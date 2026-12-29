"""Settlement of scheduled launches whose process is gone."""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

from apps.harness.runs.recovery import RESTARTED_ERROR, RunRecoveryService
from apps.scheduled_tasks.models import RESTART_REASON, ScheduledTaskRun
from apps.scheduled_tasks.repositories.tasks import ScheduledTaskRepository
from apps.scheduled_tasks.services.ports import TaskStore

#: An API process that launches a run by hand is not known to the database:
#: after this long it is gone.
MANUAL_LAUNCH_SECONDS = 15 * 60


class ScheduledTaskRecoveryService:
    """Link a lost launch to the turn it started, or repeat or end it."""

    def __init__(
        self,
        repository: TaskStore | None = None,
        harness: RunRecoveryService | None = None,
    ) -> None:
        self.repository: TaskStore = repository or ScheduledTaskRepository
        self.harness = harness or RunRecoveryService()

    def recover_lost_launches(self) -> int:
        """Settle every lost launch; return how many.

        The assistant's outcome reaches the ledger as for every other run.
        """
        now = timezone.now()
        settled = 0
        for run in self.repository.lost_launches(
            manual_before=now - timedelta(seconds=MANUAL_LAUNCH_SECONDS)
        ):
            assistant = self.harness.find_assistant(
                run.session_id, run.assistant_message
            )
            fields: dict[str, object]
            if assistant is not None:
                fields = {
                    "assistant_message": assistant,
                    "status": ScheduledTaskRun.Status.RUNNING,
                    "started_at": run.started_at or assistant.created_at,
                }
            elif self.harness.awaits_admission(run.session_id):
                continue  # Its start was requested and is still to come.
            elif self.repository.give_back(run):
                settled += 1
                continue
            else:
                fields = {
                    "status": ScheduledTaskRun.Status.INTERRUPTED,
                    "finished_at": now,
                    "error": RESTARTED_ERROR,
                    "reason": RESTART_REASON,
                }
            settled += self.repository.settle_lost(run, **fields)
        return settled
