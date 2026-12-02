"""Bring a schedule owner's workspace into a clean running state for unattended work."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any

from asgiref.sync import sync_to_async

from apps.runners.services.composition import get_runner_service
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceOperation, WorkspaceStatus


@dataclass(frozen=True)
class WorkspaceSkip:
    """Why unattended work could not start in its workspace."""

    reason: str
    error: str


class WorkspaceAdmission:
    """Resume workspaces for scheduled work and explain refused launches."""

    def __init__(self, runner: Any | None = None) -> None:
        self.runner = runner

    def _runner(self) -> Any:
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
        (
            status,
            active_operation,
            runner_status,
            owner_is_active,
            current_task_id,
        ) = await sync_to_async(
            self._runner().workspace_lifecycle.get_workspace_launch_state
        )(workspace_id)
        owned = await sync_to_async(
            self._runner().workspace_access.is_active_workspace_owner
        )(
            owner_id,
            workspace_id,
            organization_id=organization_id,
        )
        if status is None or not owned or not owner_is_active:
            return WorkspaceSkip(
                "workspace_unavailable", "Workspace is no longer available"
            )
        if current_task_id and not active_operation:
            return WorkspaceSkip(
                "workspace_lifecycle_unresolved",
                "Workspace lifecycle outcome unresolved; intervention required",
            )
        if status == WorkspaceStatus.RUNNING:
            if runner_status != "online" or active_operation:
                return WorkspaceSkip(
                    "workspace_operation_active",
                    "Workspace runner is offline or a lifecycle operation is active",
                )
        elif status == WorkspaceStatus.STOPPED:
            if active_operation == WorkspaceOperation.STARTING:
                if not await self._wait_for_workspace_running(workspace_id):
                    return WorkspaceSkip(
                        "workspace_resume_failed",
                        "Workspace did not finish resuming before timeout",
                    )
            elif active_operation or runner_status != "online":
                return WorkspaceSkip(
                    "workspace_resume_failed",
                    "Workspace operation is active or its runner is offline",
                )
            else:
                try:
                    await self._runner().workspace_lifecycle.resume_workspace(
                        workspace_id
                    )
                    if not await self._wait_for_workspace_running(workspace_id):
                        return WorkspaceSkip(
                            "workspace_resume_failed",
                            "Workspace did not finish resuming before timeout",
                        )
                except ConflictError:
                    raise
                except Exception as exc:
                    return WorkspaceSkip("workspace_resume_failed", str(exc))
        elif status == "resuming":
            if runner_status != "online" or active_operation not in {
                None,
                WorkspaceOperation.STARTING,
            }:
                return WorkspaceSkip(
                    "workspace_resume_failed",
                    "Workspace runner is offline or another operation is active",
                )
            if not await self._wait_for_workspace_running(workspace_id):
                return WorkspaceSkip(
                    "workspace_resume_failed",
                    "Workspace did not finish resuming before timeout",
                )
        elif status != WorkspaceStatus.RUNNING:
            return WorkspaceSkip("workspace_not_running", f"Workspace is {status}")
        (
            status,
            active_operation,
            runner_status,
            owner_is_active,
            current_task_id,
        ) = await sync_to_async(
            self._runner().workspace_lifecycle.get_workspace_launch_state
        )(workspace_id)
        owned = await sync_to_async(
            self._runner().workspace_access.is_active_workspace_owner
        )(
            owner_id,
            workspace_id,
            organization_id=organization_id,
        )
        if not owner_is_active or not owned:
            return WorkspaceSkip(
                "workspace_unavailable", "Workspace is no longer available"
            )
        if current_task_id and not active_operation:
            return WorkspaceSkip(
                "workspace_lifecycle_unresolved",
                "Workspace lifecycle outcome unresolved; intervention required",
            )
        if (
            status != WorkspaceStatus.RUNNING
            or runner_status != "online"
            or active_operation
        ):
            return WorkspaceSkip(
                "workspace_operation_active",
                "Workspace is not running cleanly or a lifecycle operation is active",
            )
        return None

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
            status, active_operation, *_ = await sync_to_async(
                self._runner().workspace_lifecycle.get_workspace_launch_state
            )(workspace_id)
            if (
                status == WorkspaceStatus.RUNNING
                and active_operation != WorkspaceOperation.STARTING
            ):
                return True
            if status not in {
                WorkspaceStatus.RUNNING,
                WorkspaceStatus.CREATING,
                WorkspaceStatus.STOPPED,
                "resuming",
            }:
                return False
            await asyncio.sleep(1)
        return False

    async def classify_workspace_conflict(
        self, workspace_id: uuid.UUID, exc: ConflictError
    ) -> WorkspaceSkip:
        """Classify admission races from persisted lifecycle state, not error text."""
        (
            status,
            operation,
            runner_status,
            owner_active,
            current_task_id,
        ) = await sync_to_async(
            self._runner().workspace_lifecycle.get_workspace_launch_state
        )(workspace_id)
        if status is None or not owner_active:
            reason = "workspace_unavailable"
        elif current_task_id and not operation:
            reason = "workspace_lifecycle_unresolved"
        elif operation or runner_status != "online":
            reason = "workspace_operation_active"
        elif status != WorkspaceStatus.RUNNING:
            reason = "workspace_not_running" if status else "workspace_unavailable"
        else:
            reason = "other_chat_active"
        return WorkspaceSkip(reason, str(exc))
