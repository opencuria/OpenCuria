"""Bring a schedule's workspace into a clean running state for unattended work.

The schedule's member must still own the workspace or have it shared with
them for use (``common.workspace_sharing``).
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass

import structlog
from asgiref.sync import sync_to_async

from apps.runners.services.composition import get_runner_service
from apps.scheduled_tasks.services.ports import LaunchRunners
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceOperation, WorkspaceStatus
from common.workspace_sharing import WorkspaceAccess

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class WorkspaceSkip:
    """Why unattended work could not start in its workspace."""

    reason: str
    error: str


@dataclass(frozen=True)
class _Owner:
    """The workspace a schedule runs in and the member it runs for."""

    workspace_id: uuid.UUID
    owner_id: int
    organization_id: uuid.UUID


@dataclass(frozen=True)
class _LaunchState:
    """Committed lifecycle facts of a workspace and whether the member may use it."""

    status: str | None
    active_operation: str | None
    runner_status: str | None
    owner_is_active: bool
    current_task_id: uuid.UUID | None
    owned: bool


_UNAVAILABLE = WorkspaceSkip(
    "workspace_unavailable", "Workspace is no longer available"
)
_UNRESOLVED = WorkspaceSkip(
    "workspace_lifecycle_unresolved",
    "Workspace lifecycle outcome unresolved; intervention required",
)
_RESUME_TIMEOUT = WorkspaceSkip(
    "workspace_resume_failed", "Workspace did not finish resuming before timeout"
)


def _ownership_skip(state: _LaunchState) -> WorkspaceSkip | None:
    """Refuse a workspace the member lost or whose lifecycle is unresolved."""
    if not state.owned or not state.owner_is_active:
        return _UNAVAILABLE
    if state.current_task_id and not state.active_operation:
        return _UNRESOLVED
    return None


def _running_skip(state: _LaunchState) -> WorkspaceSkip | None:
    """Refuse a running workspace whose runner is away or that is busy."""
    if state.runner_status != "online" or state.active_operation:
        return WorkspaceSkip(
            "workspace_operation_active",
            "Workspace runner is offline or a lifecycle operation is active",
        )
    return None


def _clean_skip(state: _LaunchState) -> WorkspaceSkip | None:
    """Refuse a workspace that is not running cleanly after it was brought up."""
    if (
        state.status != WorkspaceStatus.RUNNING.value
        or state.runner_status != "online"
        or state.active_operation
    ):
        return WorkspaceSkip(
            "workspace_operation_active",
            "Workspace is not running cleanly or a lifecycle operation is active",
        )
    return None


class WorkspaceAdmission:
    """Resume workspaces for scheduled work and explain refused launches."""

    def __init__(self, runner: LaunchRunners | None = None) -> None:
        self.runner = runner

    def _runner(self) -> LaunchRunners:
        return self.runner or get_runner_service()

    async def prepare_workspace(
        self,
        *,
        workspace_id: uuid.UUID,
        owner_id: int,
        organization_id: uuid.UUID,
    ) -> WorkspaceSkip | None:
        """Resume the owner's workspace for unattended work.

        Returns why the work cannot start, or ``None`` once the workspace runs
        cleanly. A resume refused by lifecycle admission raises
        ``ConflictError``; :meth:`classify_workspace_conflict` explains it.
        """
        owner = _Owner(workspace_id, owner_id, organization_id)
        state = await self._launch_state(owner)
        if state.status is None:
            return _UNAVAILABLE
        skip = _ownership_skip(state) or await self._bring_up(workspace_id, state)
        if skip is not None:
            return skip
        state = await self._launch_state(owner)
        return _ownership_skip(state) or _clean_skip(state)

    async def _launch_state(self, owner: _Owner) -> _LaunchState:
        runner = self._runner()
        facts = await sync_to_async(
            runner.workspace_lifecycle.get_workspace_launch_state
        )(owner.workspace_id)
        owned = await sync_to_async(runner.workspace_access.has_active_access)(
            owner.owner_id,
            owner.workspace_id,
            organization_id=owner.organization_id,
            access=WorkspaceAccess.USE,
        )
        return _LaunchState(
            facts.status,
            facts.active_operation,
            facts.runner_status,
            facts.owner_is_active,
            facts.current_task_id,
            owned,
        )

    async def _bring_up(
        self, workspace_id: uuid.UUID, state: _LaunchState
    ) -> WorkspaceSkip | None:
        """Get the workspace running; return why it cannot run."""
        if state.status == WorkspaceStatus.RUNNING.value:
            return _running_skip(state)
        if state.status == WorkspaceStatus.STOPPED.value:
            return await self._resume_stopped(workspace_id, state)
        if state.status == "resuming":
            return await self._await_resume(workspace_id, state)
        return WorkspaceSkip("workspace_not_running", f"Workspace is {state.status}")

    async def _resume_stopped(
        self, workspace_id: uuid.UUID, state: _LaunchState
    ) -> WorkspaceSkip | None:
        if state.active_operation == WorkspaceOperation.STARTING.value:
            return await self._resumed(workspace_id)
        if state.active_operation or state.runner_status != "online":
            return WorkspaceSkip(
                "workspace_resume_failed",
                "Workspace operation is active or its runner is offline",
            )
        try:
            await self._runner().workspace_lifecycle.resume_workspace(workspace_id)
            return await self._resumed(workspace_id)
        except ConflictError:
            raise
        except Exception as exc:
            # The reason reaches the run's history; the details the logs.
            log.warning(
                "scheduled_workspace_resume_failed",
                workspace_id=str(workspace_id),
                exc_info=True,
                secret_safe=True,
            )
            return WorkspaceSkip("workspace_resume_failed", str(exc))

    async def _await_resume(
        self, workspace_id: uuid.UUID, state: _LaunchState
    ) -> WorkspaceSkip | None:
        if state.runner_status != "online" or state.active_operation not in {
            None,
            WorkspaceOperation.STARTING.value,
        }:
            return WorkspaceSkip(
                "workspace_resume_failed",
                "Workspace runner is offline or another operation is active",
            )
        return await self._resumed(workspace_id)

    async def _resumed(self, workspace_id: uuid.UUID) -> WorkspaceSkip | None:
        """Wait for the resume; time out as a resume failure."""
        if await self._wait_for_workspace_running(workspace_id):
            return None
        return _RESUME_TIMEOUT

    async def _wait_for_workspace_running(
        self, workspace_id: uuid.UUID, *, timeout_seconds: int = 120
    ) -> bool:
        """Wait for the runner lifecycle event to confirm workspace resume.

        Heartbeats mirror the runtime and may report ``running`` while the
        resume operation still owns the workspace, so status alone is not
        the confirmation.
        """
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while asyncio.get_running_loop().time() < deadline:
            facts = await sync_to_async(
                self._runner().workspace_lifecycle.get_workspace_launch_state
            )(workspace_id)
            status, active_operation = facts.status, facts.active_operation
            if (
                status == WorkspaceStatus.RUNNING.value
                and active_operation != WorkspaceOperation.STARTING.value
            ):
                return True
            if status not in {
                WorkspaceStatus.RUNNING.value,
                WorkspaceStatus.CREATING.value,
                WorkspaceStatus.STOPPED.value,
                "resuming",
            }:
                return False
            await asyncio.sleep(1)
        return False

    async def classify_workspace_conflict(
        self, workspace_id: uuid.UUID, exc: ConflictError
    ) -> WorkspaceSkip:
        """Classify admission races from persisted lifecycle state, not error text."""
        facts = await sync_to_async(
            self._runner().workspace_lifecycle.get_workspace_launch_state
        )(workspace_id)
        status, operation = facts.status, facts.active_operation
        if status is None or not facts.owner_is_active:
            reason = "workspace_unavailable"
        elif facts.current_task_id and not operation:
            reason = "workspace_lifecycle_unresolved"
        elif operation or facts.runner_status != "online":
            reason = "workspace_operation_active"
        elif status != WorkspaceStatus.RUNNING.value:
            reason = "workspace_not_running" if status else "workspace_unavailable"
        else:
            reason = "other_chat_active"
        return WorkspaceSkip(reason, str(exc))
