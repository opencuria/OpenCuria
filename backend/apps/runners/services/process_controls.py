"""User process controls, separate from agent session-scoped process execution.

Users see persistent processes and running temporary processes. They may stop
temporary processes, but may not restart or delete their agent history.
Members a workspace is shared with for previews only see the processes with a
web preview, without their commands and logs. Runner RPCs and persistence
remain with RunnerService; this service owns user policy.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async

from apps.runners.services.composition import RunnerService, get_runner_service
from apps.runners.services.domains.workspace_access import workspace_access_of
from common.exceptions import NotFoundError, ServiceError
from common.workspace_sharing import WorkspaceAccess

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.runners.models.workspaces import WorkspaceProcess


class TemporaryProcessControlError(ServiceError):
    """A user attempted a control reserved for the temporary process's agent."""

    def __init__(self, message: str) -> None:
        super().__init__(message=message, code="validation_error")


@dataclass(frozen=True)
class _Owner:
    """The authenticated user acting in their active organization."""

    user: User
    organization_id: uuid.UUID


@dataclass(frozen=True)
class ProcessListing:
    """The processes a user sees in a workspace."""

    processes: list[WorkspaceProcess]
    #: Whether the user sees commands, logs and temporary processes (``use``).
    detailed: bool


class ProcessControlService:
    """Authorize workspace process controls and apply user process policy."""

    def __init__(self, runners: RunnerService | None = None) -> None:
        """Inject process execution and workspace authorization."""
        self.runners = runners or get_runner_service()

    async def _require_workspace(
        self,
        workspace_id: uuid.UUID,
        *,
        user: User,
        organization_id: uuid.UUID,
        access: WorkspaceAccess = WorkspaceAccess.USE,
    ) -> WorkspaceAccess:
        """Require *access* to the workspace before any lookup; return the user's."""
        try:
            workspace = await sync_to_async(
                self.runners.workspace_access.get_workspace_for_user
            )(
                workspace_id,
                user=user,
                organization_id=organization_id,
                access=access,
            )
        except NotFoundError:
            raise NotFoundError("Workspace", str(workspace_id)) from None
        return workspace_access_of(workspace, user.id) or access

    async def _require_persistent(
        self,
        workspace_id: uuid.UUID,
        id_or_name: uuid.UUID | str,
        owner: _Owner,
        *,
        refusal: str,
    ) -> None:
        """Require the use of the workspace and a persistent (non-temp) process."""
        await self._require_workspace(
            workspace_id, user=owner.user, organization_id=owner.organization_id
        )
        existing = await self.runners.process_manager.get_process(
            workspace_id, id_or_name
        )
        if str(getattr(existing, "kind", "") or "") == "temp":
            raise TemporaryProcessControlError(refusal)

    async def list_processes(
        self,
        workspace_id: uuid.UUID,
        *,
        user: User,
        organization_id: uuid.UUID,
        live: bool = False,
    ) -> ProcessListing:
        """Return persistent processes and running temps, retaining agent history.

        Members who may only open previews get the persistent processes with
        a preview.
        """
        access = await self._require_workspace(
            workspace_id,
            user=user,
            organization_id=organization_id,
            access=WorkspaceAccess.PREVIEWS,
        )
        processes = await self.runners.process_manager.list_processes(
            workspace_id, live=live and access.allows(WorkspaceAccess.USE)
        )
        if not access.allows(WorkspaceAccess.USE):
            return ProcessListing(
                [
                    process
                    for process in processes
                    if process.kind == "persistent" and process.preview_key
                ],
                detailed=False,
            )
        return ProcessListing(
            [
                process
                for process in processes
                if str(getattr(process, "kind", "") or "") != "temp"
                or str(getattr(process, "status", "") or "") == "running"
            ],
            detailed=True,
        )

    async def stop_process(
        self,
        workspace_id: uuid.UUID,
        id_or_name: uuid.UUID | str,
        *,
        user: User,
        organization_id: uuid.UUID,
    ) -> WorkspaceProcess:
        """Stop a persistent or temporary process without deleting history."""
        await self._require_workspace(
            workspace_id, user=user, organization_id=organization_id
        )
        return await self.runners.process_manager.stop_process(workspace_id, id_or_name)

    async def restart_process(
        self,
        workspace_id: uuid.UUID,
        id_or_name: uuid.UUID | str,
        *,
        user: User,
        organization_id: uuid.UUID,
    ) -> WorkspaceProcess:
        """Restart a persistent process using its stored command and workdir."""
        await self._require_persistent(
            workspace_id,
            id_or_name,
            _Owner(user, organization_id),
            refusal="Temporary processes cannot be restarted by users; "
            "they live only for their agent session.",
        )
        return await self.runners.process_manager.restart_process(
            workspace_id, id_or_name, user=user
        )

    async def delete_process(
        self,
        workspace_id: uuid.UUID,
        id_or_name: uuid.UUID | str,
        *,
        user: User,
        organization_id: uuid.UUID,
    ) -> uuid.UUID:
        """Delete a persistent process, stopping it first when necessary."""
        await self._require_persistent(
            workspace_id,
            id_or_name,
            _Owner(user, organization_id),
            refusal="Temporary processes cannot be deleted by users; "
            "stop them instead.",
        )
        return await self.runners.process_manager.delete_process(
            workspace_id, id_or_name
        )
