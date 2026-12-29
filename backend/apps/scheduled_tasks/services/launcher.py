"""Launch scheduled task runs: claim due occurrences, admit chats, settle runs."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

import structlog
from asgiref.sync import sync_to_async
from django.utils import timezone
from pydantic import JsonValue, TypeAdapter
from typing_extensions import TypedDict

from apps.harness.contracts.runs import NewSession, StartRunOptions
from apps.harness.execution.service import get_harness_service
from apps.harness.models.sessions import HarnessSession
from apps.harness.runs.final_writes import commit_durably
from apps.harness.sessions.conversations import ConversationService
from apps.runners.services.composition import get_runner_service
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from apps.scheduled_tasks.recurrence import next_occurrence
from apps.scheduled_tasks.repositories.tasks import ScheduledTaskRepository
from apps.scheduled_tasks.services.ports import (
    LaunchHarness,
    LaunchRunners,
    TaskStore,
    UnstartedChats,
)
from apps.scheduled_tasks.services.tasks import ScheduledTaskService, task_schedule
from apps.scheduled_tasks.services.workspace_admission import WorkspaceAdmission
from common.exceptions import ConflictError

log = structlog.get_logger(__name__)

#: What is found later than this after its time was missed: a stale instruction could
#: do harm. An update that pauses the work must not reach it; its pause ends by itself
#: after 20 minutes (``installer/worker.sh``).
MISSED_AFTER = timedelta(minutes=30)

#: Called with each claimed occurrence instead of dispatching it at once.
ClaimHandler = Callable[[ScheduledTask, datetime, ScheduledTaskRun], None]


class _Snapshot(TypedDict):
    """The run-relevant part of a run's ``configuration_snapshot``."""

    workspace_id: uuid.UUID
    organization_id: uuid.UUID
    prompt: str
    name: str
    mode: str
    model: str
    reasoning_effort: str
    harness_id: str
    skill_ids: list[str]


_SNAPSHOT = TypeAdapter(_Snapshot)


@dataclass(frozen=True)
class RunConfiguration:
    """What one occurrence runs: its task's configuration captured at claim."""

    id: uuid.UUID
    owner_id: int
    workspace_id: uuid.UUID
    organization_id: uuid.UUID
    prompt: str
    name: str
    mode: str
    model: str
    reasoning_effort: str
    harness_id: str
    skill_ids: list[str]

    @classmethod
    def of(
        cls, task: ScheduledTask, snapshot: dict[str, JsonValue]
    ) -> RunConfiguration:
        """Return the configuration a run row captured for *task*."""
        captured = _SNAPSHOT.validate_python(snapshot)
        return cls(id=task.id, owner_id=task.owner_id, **captured)


class ScheduledRunLauncher:
    """Start scheduled and manual runs in the owner's workspace."""

    def __init__(
        self,
        repository: TaskStore | None = None,
        harness: LaunchHarness | None = None,
        runner: LaunchRunners | None = None,
        conversations: UnstartedChats | None = None,
        *,
        worker_id: uuid.UUID | None = None,
    ) -> None:
        self.repository: TaskStore = repository or ScheduledTaskRepository
        self.harness = harness
        self.runner = runner
        #: The execution worker that launches; None in an API process.
        self.worker_id = worker_id
        self.conversations: UnstartedChats = conversations or ConversationService()
        self.tasks = ScheduledTaskService(repository=self.repository)
        self.admission = WorkspaceAdmission(runner=runner)

    def harness_service(self) -> LaunchHarness:
        """Return the injected harness or the process-wide one."""
        return self.harness or get_harness_service()

    def runner_service(self) -> LaunchRunners:
        """Return the injected runner service or the process-wide one."""
        return self.runner or get_runner_service()

    async def run_now(self, task: ScheduledTask) -> ScheduledTaskRun:
        """Launch one manual run now; skipped or failed runs are recorded."""
        run = await sync_to_async(self.repository.create_manual_run)(
            task, timezone.now()
        )
        if run.status == ScheduledTaskRun.Status.SKIPPED.value:
            return run
        try:
            return await self._launch(task, scheduled_for=run.scheduled_for, ledger=run)
        except asyncio.CancelledError:
            await self._interrupt_if_claimed(run)
            raise
        except ConflictError as exc:
            return await self._skip_admission_conflict(task, run, exc)
        except Exception as exc:
            log.exception(
                "scheduled_task_manual_run_failed",
                task_id=str(task.id),
                secret_safe=True,
            )
            return await sync_to_async(self.repository.update_run)(
                run,
                status=ScheduledTaskRun.Status.ERROR,
                finished_at=timezone.now(),
                error=str(exc),
            )

    @staticmethod
    def _next_for(task: ScheduledTask, *, after: datetime) -> datetime | None:
        """Occurrence following a due one; ``None`` ends a one-time task."""
        if task.recurrence == ScheduledTask.Recurrence.ONCE.value:
            return None
        return next_occurrence(task_schedule(task), after=after)

    async def dispatch_due(
        self,
        *,
        now: datetime | None = None,
        on_claim: ClaimHandler | None = None,
        limit: int | None = None,
    ) -> None:
        """Dispatch due occurrences and skip those that were missed.

        One late run stands for all occurrences it came too late for. No more than
        *limit* are claimed; the others stay due.
        """
        current = now or timezone.now()
        due = await sync_to_async(self.repository.due)(current)
        claims = 0
        for task in due:
            scheduled_for = task.next_run_at
            following = self._next_for(task, after=current)
            if current - scheduled_for > MISSED_AFTER:
                await sync_to_async(self.repository.mark_missed)(
                    task, scheduled_for=scheduled_for, next_run_at=following
                )
                continue
            if limit is not None and claims >= limit:
                continue
            claim = await self._claim(task, following, on_claim)
            if claim is None:
                continue
            claims += 1
            if on_claim is None:
                await self.dispatch_claimed(task, scheduled_for, ledger=claim)

    async def _claim(
        self,
        task: ScheduledTask,
        following: datetime | None,
        on_claim: ClaimHandler | None,
    ) -> ScheduledTaskRun | None:
        """Claim what is due of *task* and hand it over; None if nothing is to do.

        Only this worker launches what it claimed: a stop that comes meanwhile
        must not lose the claim between the database and *on_claim*.
        """
        scheduled_for = task.next_run_at

        def hand_over(claim: ScheduledTaskRun | None) -> None:
            if (
                claim is not None
                and claim.status == ScheduledTaskRun.Status.CLAIMED.value
            ):
                claimed.append(claim)
                if on_claim is not None:
                    on_claim(task, scheduled_for, claim)

        claimed: list[ScheduledTaskRun] = []
        await commit_durably(
            sync_to_async(self.repository.claim)(
                task,
                scheduled_for=scheduled_for,
                next_run_at=following,
                worker_id=self.worker_id,
            ),
            hand_over,
        )
        return claimed[0] if claimed else None

    async def dispatch_claimed(
        self,
        task: ScheduledTask,
        scheduled_for: datetime,
        *,
        ledger: ScheduledTaskRun | None = None,
    ) -> None:
        """Launch a claimed occurrence; failures are recorded on its run."""
        claim = ledger or await sync_to_async(self.repository.runs_for_occurrence)(
            task.id, scheduled_for
        )
        if claim is None:
            claim = await sync_to_async(self.repository.create_run)(
                task, scheduled_for, worker_id=self.worker_id
            )
        try:
            await self._launch(task, scheduled_for=scheduled_for, ledger=claim)
        except asyncio.CancelledError:
            await asyncio.shield(self._settle_cut_off(claim))
            raise
        except ConflictError as exc:
            await self._skip_admission_conflict(task, claim, exc)
        except Exception as exc:
            log.exception(
                "scheduled_task_dispatch_failed", task_id=str(task.id), secret_safe=True
            )
            await sync_to_async(self.repository.update_run)(
                claim,
                status=ScheduledTaskRun.Status.ERROR,
                finished_at=timezone.now(),
                error=str(exc),
            )

    async def _cleanup_unstarted_session(
        self,
        service: LaunchHarness,
        session: HarnessSession,
        run: ScheduledTaskRun,
        task: RunConfiguration,
    ) -> None:
        """Delete an empty scheduled chat when admission failed before a run."""
        try:
            deleted = await sync_to_async(self.conversations.discard_unstarted)(
                session.id,
                workspace_id=task.workspace_id,
                organization_id=task.organization_id,
                release=lambda: self.repository.release_unstarted_claim(
                    run.id, session.id, task_id=task.id
                ),
            )
            if deleted:
                run.session = None
                await service.conversation_events.emit(task.workspace_id)
        except Exception:
            log.exception(
                "scheduled_task_unstarted_session_cleanup_failed",
                task_id=str(task.id),
                run_id=str(run.id),
                secret_safe=True,
            )

    async def _settle_cut_off(self, run: ScheduledTaskRun) -> None:
        """Leave a launch that began nothing to the next worker; close any other."""
        if run.status != ScheduledTaskRun.Status.CLAIMED.value:
            return
        if await sync_to_async(self.repository.give_back)(run):
            log.info("scheduled_task_launch_given_back", run_id=str(run.id))
            return
        await self._interrupt_if_claimed(run)

    async def _interrupt_if_claimed(self, run: ScheduledTaskRun | None) -> None:
        """Close a cancelled launch claim without making it eligible for retry."""
        if run is None or run.status != ScheduledTaskRun.Status.CLAIMED.value:
            return
        await asyncio.shield(
            sync_to_async(self.repository.update_run)(
                run,
                status=ScheduledTaskRun.Status.INTERRUPTED,
                reason="scheduler_stopped",
                finished_at=timezone.now(),
                error="Launch interrupted before the assistant run started",
            )
        )

    async def reconcile_runs(self) -> None:
        """Project assistant completion onto history and apply idle auto-stop."""
        rows = await sync_to_async(self.repository.active_runs)()
        for run in rows:
            await sync_to_async(self.tasks.finish_completed_run)(run)
        pending = await sync_to_async(self.repository.pending_completion_checks)()
        for run in pending:
            workspace_id = (
                run.scheduled_task.workspace_id
                if run.scheduled_task is not None
                else run.session.workspace_id
                if run.session is not None
                else None
            )
            if workspace_id is not None:
                await self._maybe_stop_workspace(workspace_id)
            await sync_to_async(self.repository.clear_completion_check)(run.id)

    async def _launch(
        self,
        task: ScheduledTask,
        *,
        scheduled_for: datetime,
        ledger: ScheduledTaskRun | None = None,
    ) -> ScheduledTaskRun:
        run = ledger or await sync_to_async(self.repository.create_run)(
            task, scheduled_for, worker_id=self.worker_id
        )
        if await sync_to_async(self.repository.was_sent)(task.id):
            return await self._skip(
                run, "already_sent", "This message was already sent"
            )
        config = RunConfiguration.of(task, run.configuration_snapshot)
        try:
            skip = await self.admission.prepare_workspace(
                workspace_id=config.workspace_id,
                owner_id=config.owner_id,
                organization_id=config.organization_id,
            )
        except ConflictError as exc:
            return await self._skip_admission_conflict(task, run, exc)
        if skip is not None:
            return await self._skip(run, skip.reason, skip.error)
        launch = asyncio.create_task(
            self._create_and_start_run(config, run, self.harness_service())
        )
        try:
            return await asyncio.shield(launch)
        except asyncio.CancelledError:
            # Let the indivisible admission step finish: either the claim is
            # associated with the already-running assistant, or its new empty
            # session is deleted. Never leave an untracked launch behind.
            try:
                await asyncio.shield(launch)
            except Exception:
                log.exception(
                    "scheduled_task_launch_cancelled_during_admission",
                    task_id=str(task.id),
                    run_id=str(run.id),
                    secret_safe=True,
                )
            raise

    async def _create_and_start_run(
        self, task: RunConfiguration, run: ScheduledTaskRun, service: LaunchHarness
    ) -> ScheduledTaskRun:
        """Create, persist, and admit a chat before exposing cancellation."""
        number = await sync_to_async(self.repository.run_number)(run)
        suffix = f" #{number}"
        request = NewSession(
            workspace_id=task.workspace_id,
            organization_id=task.organization_id,
            prompt=task.prompt,
            title=f"{task.name[: 255 - len(suffix)]}{suffix}",
            mode=task.mode,
            model=task.model or "",
            reasoning_effort=task.reasoning_effort or "",
            user_id=task.owner_id,
            harness_id=task.harness_id,
        )
        session = await sync_to_async(service.create_session)(request)
        run = await sync_to_async(self.repository.update_run)(run, session=session)
        try:
            assistant = await service.start_run(
                session,
                task.prompt,
                StartRunOptions(
                    organization_id=task.organization_id,
                    workspace_id=str(task.workspace_id),
                    user_id=task.owner_id,
                    skill_ids=list(task.skill_ids or []),
                    scheduled=True,
                ),
            )
        except BaseException:
            if run.status == ScheduledTaskRun.Status.CLAIMED.value:
                await self._cleanup_unstarted_session(service, session, run, task)
            raise
        run = await sync_to_async(self.repository.update_run)(
            run,
            session=session,
            assistant_message=assistant,
            status=ScheduledTaskRun.Status.RUNNING,
            started_at=timezone.now(),
        )
        # The background assistant can finish before its ledger link is saved.
        # Re-read persisted completion instead of trusting start_run's instance.
        try:
            await sync_to_async(self.tasks.complete_assistant_run)(assistant.id)
        except Exception:
            log.exception(
                "scheduled_task_completion_failed", run_id=str(run.id), secret_safe=True
            )
        try:
            await self.runner_service().workspace_lifecycle.touch_workspace_activity(
                task.workspace_id
            )
        except Exception:
            log.exception(
                "scheduled_task_workspace_activity_touch_failed",
                task_id=str(task.id),
                run_id=str(run.id),
                secret_safe=True,
            )
        return run

    async def _skip_admission_conflict(
        self, task: ScheduledTask, run: ScheduledTaskRun, exc: ConflictError
    ) -> ScheduledTaskRun:
        """Skip a run whose admission lost a race (see the classification)."""
        config = RunConfiguration.of(task, run.configuration_snapshot)
        skip = await self.admission.classify_workspace_conflict(
            config.workspace_id, exc
        )
        return await self._skip(run, skip.reason, skip.error)

    async def _skip(
        self, run: ScheduledTaskRun, reason: str, error: str
    ) -> ScheduledTaskRun:
        """Record that *run* was skipped and why."""
        return await sync_to_async(self.repository.update_run)(
            run,
            status=ScheduledTaskRun.Status.SKIPPED,
            reason=reason,
            error=error,
            finished_at=timezone.now(),
        )

    async def _maybe_stop_workspace(self, workspace_id: uuid.UUID) -> None:
        """Apply the runner's inactivity auto-stop policy after a scheduled run."""
        # The runner never stops a workspace with a busy chat or operation.
        try:
            await self.runner_service().heartbeat_reconciler.auto_stop_if_inactive(
                workspace_id
            )
        except ConflictError as exc:
            # A chat or lifecycle operation may have won admission since
            # the policy read. Treat this as a normal no-op.
            log.info(
                "scheduled_task_auto_stop_skipped",
                workspace_id=str(workspace_id),
                reason=str(exc),
            )
