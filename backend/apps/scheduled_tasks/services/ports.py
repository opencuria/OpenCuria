"""What the scheduled task services need from storage, runners and the harness.

Narrow ports instead of the concrete services: the scheduled task code
depends only on the calls it makes, and tests substitute small doubles. The
repository class, the runner service and the harness facade satisfy them.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from apps.harness.contracts.runs import NewSession, StartRunOptions
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.scheduled_messages.service import HarnessDelivery
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from common.workspace_lifecycle import WorkspaceLaunches
from common.workspace_sharing import WorkspaceAccessChecks


class TaskStore(Protocol):
    """Scheduled tasks and their run ledger (``ScheduledTaskRepository``)."""

    def list_for_owner(
        self, *, organization_id: uuid.UUID, owner_id: int
    ) -> list[ScheduledTask]:
        """Return the owner's tasks in an organization."""
        ...

    def get_for_owner(
        self,
        task_id: uuid.UUID,
        *,
        organization_id: uuid.UUID,
        owner_id: int,
        include_deleted: bool = False,
    ) -> ScheduledTask | None:
        """Return one of the owner's tasks."""
        ...

    def create(self, **fields: object) -> ScheduledTask:
        """Create a task; one that has the given ``id`` already stays as it is."""
        ...

    def was_sent(self, task_id: uuid.UUID) -> bool:
        """Return whether the task's message started a chat of its own."""
        ...

    def update(self, task: ScheduledTask, **fields: object) -> ScheduledTask:
        """Change a task."""
        ...

    def update_waiting(self, task: ScheduledTask, **fields: object) -> bool:
        """Change a task unless it ran or was deleted since it was read."""
        ...

    def delete(self, task: ScheduledTask) -> None:
        """Soft-delete a task."""
        ...

    def release_unstarted_claim(
        self, run_id: uuid.UUID, session_id: uuid.UUID, *, task_id: uuid.UUID
    ) -> bool:
        """Detach a claim from a chat that never started."""
        ...

    def list_runs(
        self, task: ScheduledTask, *, limit: int = 100
    ) -> list[ScheduledTaskRun]:
        """Return a task's runs, newest first."""
        ...

    def run_number(self, run: ScheduledTaskRun) -> int:
        """Return the run's position in its task's history."""
        ...

    def due(self, now: datetime) -> list[ScheduledTask]:
        """Return the enabled tasks due at *now*."""
        ...

    def claim(
        self,
        task: ScheduledTask,
        *,
        scheduled_for: datetime,
        next_run_at: datetime | None,
        worker_id: uuid.UUID | None = None,
    ) -> ScheduledTaskRun | None:
        """Claim one occurrence and advance the task; None when taken."""
        ...

    def create_run(
        self,
        task: ScheduledTask,
        scheduled_for: datetime,
        *,
        worker_id: uuid.UUID | None = None,
    ) -> ScheduledTaskRun:
        """Record a claimed occurrence."""
        ...

    def create_manual_run(
        self, task: ScheduledTask, scheduled_for: datetime
    ) -> ScheduledTaskRun:
        """Record a manual run."""
        ...

    def runs_for_occurrence(
        self, task_id: uuid.UUID, scheduled_for: datetime
    ) -> ScheduledTaskRun | None:
        """Return the run of one occurrence."""
        ...

    def update_run(self, run: ScheduledTaskRun, **fields: object) -> ScheduledTaskRun:
        """Change a run."""
        ...

    def active_runs(
        self,
        *,
        task_id: uuid.UUID | None = None,
        message_id: uuid.UUID | None = None,
    ) -> list[ScheduledTaskRun]:
        """Return claimed or running runs of a task or assistant message."""
        ...

    def finish_run(
        self,
        run: ScheduledTaskRun,
        *,
        status: str,
        finished_at: datetime,
        error: str,
        reason: str = "",
    ) -> bool:
        """Settle a run once."""
        ...

    def pending_completion_checks(self) -> list[ScheduledTaskRun]:
        """Return runs whose completion still needs a check."""
        ...

    def clear_completion_check(self, run_id: uuid.UUID) -> None:
        """Mark a run's completion as checked."""
        ...

    def lost_launches(self, *, manual_before: datetime) -> list[ScheduledTaskRun]:
        """Return the active runs whose launching process is gone."""
        ...

    def give_back(self, run: ScheduledTaskRun) -> bool:
        """Make a claimed occurrence due again if its launch began nothing."""
        ...

    def settle_lost(self, run: ScheduledTaskRun, **fields: object) -> bool:
        """Change a lost run, unless someone else did meanwhile."""
        ...

    def mark_missed(
        self,
        task: ScheduledTask,
        *,
        scheduled_for: datetime,
        next_run_at: datetime | None,
    ) -> None:
        """Record a missed occurrence and advance the task."""
        ...


class IdleStops(Protocol):
    """Stopping workspaces that became idle after a run."""

    async def auto_stop_if_inactive(self, workspace_id: uuid.UUID, /) -> object:
        """Stop the workspace when its auto-stop policy says so."""
        ...


class LaunchRunners(Protocol):
    """The runner services a scheduled launch calls."""

    @property
    def workspace_lifecycle(self) -> WorkspaceLaunches:
        """Workspace start and activity."""
        ...

    @property
    def workspace_access(self) -> WorkspaceAccessChecks:
        """Workspace access checks."""
        ...

    @property
    def heartbeat_reconciler(self) -> IdleStops:
        """Idle workspace stops."""
        ...


class ConversationEvents(Protocol):
    """Tells the frontend that a workspace's chats changed."""

    async def emit(self, workspace_id: uuid.UUID, /) -> None:
        """Announce a change of *workspace_id*'s chats."""
        ...


class LaunchHarness(HarnessDelivery, Protocol):
    """The harness calls scheduled launches and messages make (``HarnessFacade``)."""

    @property
    def conversation_events(self) -> ConversationEvents:
        """Chat list change events."""
        ...

    def create_session(self, request: NewSession) -> HarnessSession:
        """Create the run's chat."""
        ...

    async def start_run(
        self,
        session: HarnessSession,
        prompt: str,
        options: StartRunOptions,
    ) -> HarnessMessage:
        """Admit and start the run; return its assistant message."""
        ...


class UnstartedChats(Protocol):
    """Removes a chat whose run never started (``ConversationService``)."""

    def discard_unstarted(
        self,
        session_id: uuid.UUID,
        *,
        workspace_id: uuid.UUID,
        organization_id: uuid.UUID,
        release: Callable[[], bool],
    ) -> bool:
        """Delete the chat unless *release* keeps it; return whether deleted."""
        ...


class LostLaunchRecovery(Protocol):
    """Settles launches whose process is gone (``ScheduledTaskRecoveryService``)."""

    def recover_lost_launches(self) -> int:
        """Settle every lost launch; return how many."""
        ...
