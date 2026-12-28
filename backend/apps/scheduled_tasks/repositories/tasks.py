"""Database access for scheduled tasks and occurrence ledger."""

from __future__ import annotations

import uuid
from datetime import datetime

from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from apps.harness.models.commands import HarnessExecutionHeartbeat
from apps.harness.models.sessions import HarnessSession
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun


class ScheduledTaskRepository:
    """ORM boundary for schedule rows and claims."""

    @staticmethod
    def _with_run_state() -> QuerySet[ScheduledTask]:
        return ScheduledTask.objects.annotate(
            is_running=Exists(
                ScheduledTaskRun.objects.filter(
                    scheduled_task_id=OuterRef("pk"),
                    status__in=[
                        ScheduledTaskRun.Status.CLAIMED,
                        ScheduledTaskRun.Status.RUNNING,
                    ],
                )
            )
        )

    @staticmethod
    def list_for_owner(
        *, organization_id: uuid.UUID, owner_id: int
    ) -> list[ScheduledTask]:
        """Return the owner's live tasks with their running state."""
        return list(
            ScheduledTaskRepository._with_run_state()
            .filter(
                organization_id=organization_id,
                owner_id=owner_id,
                is_deleted=False,
            )
            .select_related("workspace")
        )

    @staticmethod
    def get_for_owner(
        task_id: uuid.UUID,
        *,
        organization_id: uuid.UUID,
        owner_id: int,
        include_deleted: bool = False,
    ) -> ScheduledTask | None:
        """Return one of the owner's tasks, or None."""
        queryset = ScheduledTaskRepository._with_run_state().filter(
            id=task_id, organization_id=organization_id, owner_id=owner_id
        )
        if not include_deleted:
            queryset = queryset.filter(is_deleted=False)
        return queryset.select_related("workspace").first()

    @staticmethod
    def create(**fields: object) -> ScheduledTask:
        """Save a new task with the given model fields.

        Of two requests at once for the same ``id`` one is saved; both get it.
        """
        task_id = fields.pop("id", None) or uuid.uuid4()
        task, _ = ScheduledTask.objects.get_or_create(id=task_id, defaults=fields)
        return task

    @staticmethod
    def was_sent(task_id: uuid.UUID) -> bool:
        """Whether the task's message started a chat, which has the same id then."""
        return HarnessSession.objects.filter(pk=task_id).exists()

    @staticmethod
    def update(task: ScheduledTask, **fields: object) -> ScheduledTask:
        """Save the given model fields of *task*."""
        for key, value in fields.items():
            setattr(task, key, value)
        task.save(update_fields=[*fields, "updated_at"])
        return task

    @staticmethod
    def update_waiting(task: ScheduledTask, **fields: object) -> bool:
        """Save *fields*, unless *task* ran or was deleted since it was read."""
        fields["updated_at"] = timezone.now()
        waiting = ScheduledTask.objects.filter(
            id=task.id,
            enabled=task.enabled,
            is_deleted=False,
            next_run_at=task.next_run_at,
        )
        if not waiting.update(**fields):
            return False
        for key, value in fields.items():
            setattr(task, key, value)
        return True

    @staticmethod
    def delete(task: ScheduledTask) -> None:
        """Mark *task* deleted and disabled; its runs keep their history."""
        task.is_deleted = True
        task.enabled = False
        task.save(update_fields=["is_deleted", "enabled", "updated_at"])

    @staticmethod
    def release_unstarted_claim(
        run_id: uuid.UUID, session_id: uuid.UUID, *, task_id: uuid.UUID
    ) -> bool:
        """Detach an unstarted claim from the chat it alone created.

        Runs under the harness admission locks before the chat is discarded;
        False keeps the chat because the claim started or another run uses it.
        """
        claim = (
            ScheduledTaskRun.objects.select_for_update()
            .filter(
                pk=run_id,
                scheduled_task_id=task_id,
                session_id=session_id,
                status=ScheduledTaskRun.Status.CLAIMED,
                started_at__isnull=True,
                assistant_message__isnull=True,
            )
            .first()
        )
        if claim is None:
            return False
        if (
            ScheduledTaskRun.objects.filter(session_id=session_id)
            .exclude(pk=run_id)
            .exists()
        ):
            return False
        claim.session = None
        claim.save(update_fields=["session"])
        return True

    @staticmethod
    def list_runs(task: ScheduledTask, *, limit: int = 100) -> list[ScheduledTaskRun]:
        """Return recent ledger outcomes without loading assistant answer bodies."""
        return list(
            ScheduledTaskRun.objects.filter(scheduled_task_id=task.id)
            .select_related("assistant_message")
            .defer("assistant_message__content")
            .order_by("-scheduled_for")[:limit]
        )

    @staticmethod
    def run_number(run: ScheduledTaskRun) -> int:
        """Return this task's ledger ordinal, including skipped and manual runs."""
        return ScheduledTaskRun.objects.filter(
            Q(created_at__lt=run.created_at)
            | Q(created_at=run.created_at, pk__lte=run.pk),
            scheduled_task_id=run.scheduled_task_id,
        ).count()

    @staticmethod
    def due(now: datetime) -> list[ScheduledTask]:
        """Return the enabled tasks due at *now*."""
        return list(
            ScheduledTask.objects.filter(
                enabled=True, is_deleted=False, next_run_at__lte=now
            ).order_by("next_run_at")[:100]
        )

    @staticmethod
    def advance(
        task_id: uuid.UUID, *, expected: datetime, next_run_at: datetime
    ) -> bool:
        """Move the task to its next occurrence."""
        return (
            ScheduledTask.objects.filter(
                id=task_id,
                enabled=True,
                is_deleted=False,
                next_run_at=expected,
            ).update(next_run_at=next_run_at, updated_at=timezone.now())
            == 1
        )

    @staticmethod
    def _configuration_snapshot(task: ScheduledTask) -> dict[str, object]:
        """Capture the non-secret occurrence configuration from a locked task."""
        return {
            "name": task.name,
            "workspace_id": str(task.workspace_id),
            "organization_id": str(task.organization_id),
            **task.run_settings(),
            "run_date": task.run_date.isoformat() if task.run_date else None,
        }

    @staticmethod
    def _advance_fields(next_run_at: datetime | None) -> dict[str, object]:
        """Move to the next occurrence, or disable a task that has none left.

        A finished one-time task keeps ``next_run_at`` at its only occurrence.
        """
        if next_run_at is None:
            return {"enabled": False}
        return {"next_run_at": next_run_at}

    @staticmethod
    def claim(
        task: ScheduledTask,
        *,
        scheduled_for: datetime,
        next_run_at: datetime | None,
        worker_id: uuid.UUID | None = None,
    ) -> ScheduledTaskRun | None:
        """Claim one due occurrence and advance its task, or return None."""
        try:
            with transaction.atomic():
                locked = (
                    ScheduledTask.objects.select_for_update()
                    .filter(
                        id=task.id,
                        enabled=True,
                        is_deleted=False,
                        next_run_at=scheduled_for,
                    )
                    .first()
                )
                if locked is None:
                    return None
                active = ScheduledTaskRun.objects.filter(
                    scheduled_task=locked,
                    status__in=[
                        ScheduledTaskRun.Status.CLAIMED,
                        ScheduledTaskRun.Status.RUNNING,
                    ],
                ).exists()
                run = ScheduledTaskRun.objects.create(
                    scheduled_task=locked,
                    scheduled_for=scheduled_for,
                    trigger="scheduled",
                    worker_id=worker_id,
                    configuration_snapshot=ScheduledTaskRepository._configuration_snapshot(
                        locked
                    ),
                    status=(
                        ScheduledTaskRun.Status.SKIPPED
                        if active
                        else ScheduledTaskRun.Status.CLAIMED
                    ),
                    finished_at=timezone.now() if active else None,
                    reason="task_already_active" if active else "",
                    error=(
                        "This scheduled task already has an active run"
                        if active
                        else ""
                    ),
                )
                fields = ScheduledTaskRepository._advance_fields(next_run_at)
                for key, value in fields.items():
                    setattr(locked, key, value)
                locked.save(update_fields=[*fields, "updated_at"])
                return run
        except IntegrityError:
            return None

    @staticmethod
    def create_run(
        task: ScheduledTask,
        scheduled_for: datetime,
        *,
        worker_id: uuid.UUID | None = None,
    ) -> ScheduledTaskRun:
        """Return a claimed run of *task* for *scheduled_for*."""
        return ScheduledTaskRun.objects.create(
            scheduled_task=task, scheduled_for=scheduled_for, worker_id=worker_id
        )

    @staticmethod
    def create_manual_run(
        task: ScheduledTask, scheduled_for: datetime
    ) -> ScheduledTaskRun:
        """Record an immediate run or a skip if this task already has one open."""
        with transaction.atomic():
            locked = ScheduledTask.objects.select_for_update().get(id=task.id)
            active = ScheduledTaskRun.objects.filter(
                scheduled_task=locked,
                status__in=[
                    ScheduledTaskRun.Status.CLAIMED,
                    ScheduledTaskRun.Status.RUNNING,
                ],
            ).exists()
            if active:
                return ScheduledTaskRun.objects.create(
                    scheduled_task=locked,
                    scheduled_for=scheduled_for,
                    trigger="manual",
                    configuration_snapshot=ScheduledTaskRepository._configuration_snapshot(
                        locked
                    ),
                    status=ScheduledTaskRun.Status.SKIPPED,
                    finished_at=timezone.now(),
                    reason="task_already_active",
                    error="This scheduled task already has an active run",
                )
            return ScheduledTaskRun.objects.create(
                scheduled_task=locked,
                scheduled_for=scheduled_for,
                trigger="manual",
                configuration_snapshot=ScheduledTaskRepository._configuration_snapshot(
                    locked
                ),
            )

    @staticmethod
    def runs_for_occurrence(
        task_id: uuid.UUID, scheduled_for: datetime
    ) -> ScheduledTaskRun | None:
        """Return the run of a task's occurrence, if any."""
        return ScheduledTaskRun.objects.filter(
            scheduled_task_id=task_id, scheduled_for=scheduled_for
        ).first()

    @staticmethod
    def update_run(run: ScheduledTaskRun, **fields: object) -> ScheduledTaskRun:
        """Save the given model fields of *run*."""
        for key, value in fields.items():
            setattr(run, key, value)
        run.save(update_fields=[*fields])
        return run

    @staticmethod
    def active_runs(
        *, task_id: uuid.UUID | None = None, message_id: uuid.UUID | None = None
    ) -> list[ScheduledTaskRun]:
        """Find completed assistants whose task ledger still needs settling."""
        rows = ScheduledTaskRun.objects.filter(
            status=ScheduledTaskRun.Status.RUNNING,
            assistant_message__completed_at__isnull=False,
        )
        if task_id is not None:
            rows = rows.filter(scheduled_task_id=task_id)
        if message_id is not None:
            rows = rows.filter(assistant_message_id=message_id)
        # Completion repair consumes only the assistant outcome, not its answer
        # body or the linked task/session objects.
        return list(
            rows.select_related("assistant_message").defer("assistant_message__content")
        )

    @staticmethod
    def finish_run(
        run: ScheduledTaskRun,
        *,
        status: str,
        finished_at: datetime,
        error: str,
        reason: str = "",
    ) -> bool:
        """Settle a linked running ledger once, without overwriting terminal states."""
        fields = {
            "status": status,
            "finished_at": finished_at,
            "error": error,
            "reason": reason,
            "completion_check_pending": True,
        }
        updated = ScheduledTaskRun.objects.filter(
            id=run.id,
            status=ScheduledTaskRun.Status.RUNNING,
            assistant_message_id=run.assistant_message_id,
        ).update(**fields)
        if updated:
            for key, value in fields.items():
                setattr(run, key, value)
        return bool(updated)

    @staticmethod
    def pending_completion_checks() -> list[ScheduledTaskRun]:
        """Keep completion-triggered auto-stop checks durable after eager settlement."""
        return list(
            ScheduledTaskRun.objects.filter(
                completion_check_pending=True
            ).select_related("scheduled_task", "session")
        )

    @staticmethod
    def clear_completion_check(run_id: uuid.UUID) -> None:
        """Consume a successful completion check, including a policy no-op."""
        ScheduledTaskRun.objects.filter(id=run_id).update(
            completion_check_pending=False
        )

    @staticmethod
    def lost_launches(*, manual_before: datetime) -> list[ScheduledTaskRun]:
        """Return the active runs whose launching process is gone.

        An execution worker launches occurrences and is gone once its row is;
        an API process launches manual runs and has no row. A running run
        without an assistant lost it to an edit or a deletion of its chat.
        """
        worker = HarnessExecutionHeartbeat.objects.filter(
            owner_id=OuterRef("worker_id")
        )
        claimed = Q(status=ScheduledTaskRun.Status.CLAIMED)
        unowned = claimed & Q(worker_id__isnull=True)
        return list(
            ScheduledTaskRun.objects.filter(
                (claimed & Q(worker_id__isnull=False) & ~Exists(worker))
                # LEGACY(worker-without-ownership): the previous release launched
                # occurrences without naming its worker, which ended.
                | (unowned & Q(trigger="scheduled"))
                | (unowned & Q(created_at__lt=manual_before))
                | Q(
                    status=ScheduledTaskRun.Status.RUNNING,
                    assistant_message__isnull=True,
                )
            )
            .select_related("assistant_message")
            .defer("assistant_message__content")
        )

    @staticmethod
    def give_back(run: ScheduledTaskRun) -> bool:
        """Make a claimed occurrence due again whose launch was cut off.

        False when it is not known that nothing began, or when its task was changed,
        switched off or deleted since.
        """
        if run.trigger != "scheduled":
            return False
        with transaction.atomic():
            task = (
                ScheduledTask.objects.select_for_update()
                .filter(id=run.scheduled_task_id, is_deleted=False)
                .first()
            )
            if task is None:
                return False
            # What the claim made of the task: see _advance_fields.
            if task.recurrence == ScheduledTask.Recurrence.ONCE.value:
                waits = not task.enabled and task.next_run_at == run.scheduled_for
            else:
                waits = task.enabled and task.next_run_at > run.scheduled_for
            if not waits:
                return False
            # A launch makes the chat before anything begins in it.
            deleted, _ = ScheduledTaskRun.objects.filter(
                id=run.id, status=ScheduledTaskRun.Status.CLAIMED, session__isnull=True
            ).delete()
            if not deleted:
                return False
            task.enabled, task.next_run_at = True, run.scheduled_for
            task.save(update_fields=["enabled", "next_run_at", "updated_at"])
            return True

    @staticmethod
    def settle_lost(run: ScheduledTaskRun, **fields: object) -> bool:
        """Change a lost run, unless its launch went on meanwhile."""
        return bool(
            ScheduledTaskRun.objects.filter(
                id=run.id,
                status=run.status,
                assistant_message_id=run.assistant_message_id,
            ).update(**fields)
        )

    @staticmethod
    def mark_missed(
        task: ScheduledTask, *, scheduled_for: datetime, next_run_at: datetime | None
    ) -> None:
        """Record a missed occurrence as skipped and advance its task."""
        with transaction.atomic():
            try:
                with transaction.atomic():
                    ScheduledTaskRun.objects.create(
                        scheduled_task=task,
                        scheduled_for=scheduled_for,
                        status=ScheduledTaskRun.Status.SKIPPED,
                        finished_at=timezone.now(),
                        reason="missed_occurrence",
                    )
            except IntegrityError:
                pass
            ScheduledTask.objects.filter(
                id=task.id,
                enabled=True,
                is_deleted=False,
                next_run_at=scheduled_for,
            ).update(
                **ScheduledTaskRepository._advance_fields(next_run_at),
                updated_at=timezone.now(),
            )
