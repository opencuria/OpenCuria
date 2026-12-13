"""Resolve selected credentials and reconcile their delivery to workspaces."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, TypedDict

import structlog
from asgiref.sync import sync_to_async

from apps.credentials.services.credentials import CredentialSvc, ResolvedCredentials
from apps.runners.enums import TaskStatus, TaskType
from apps.runners.exceptions import RunnerOfflineError
from apps.runners.repositories.lifecycle import NewTask
from apps.runners.services.runner_diagnostics import failure_message
from common.exceptions import ConflictError
from common.generated import realtime_runner as runner_events
from common.utils import generate_uuid
from common.workspace_lifecycle import WorkspaceStatus

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.runners.models.runners import Runner
    from apps.runners.models.workspaces import Task, Workspace
    from apps.runners.services.infra.context import RunnerInfra
    from apps.runners.services.ports import CredentialResolver, RunnerRepositories

logger = structlog.get_logger(__name__)

#: ACK timeout for blocking credential-inject calls (seconds).
_CREDENTIAL_INJECT_TIMEOUT_SECONDS = 30


class CredentialFilePayload(TypedDict):
    """A credential file the runner writes into the workspace."""

    target_path: str
    content: str
    mode: int


class CredentialPayload(TypedDict):
    """Resolved credential material of a runner task payload."""

    env_vars: dict[str, str]
    files: list[CredentialFilePayload]
    ssh_keys: list[str]


def _open_injection(task: Task, workspace: Workspace, workspace_id: str) -> bool:
    """Tell whether an open credential task still owns the reported workspace."""
    return (
        task.type == TaskType.INJECT_CREDENTIALS.value
        and str(task.workspace_id) == workspace_id
        and task.status in {TaskStatus.PENDING, TaskStatus.IN_PROGRESS}
        and workspace.current_task_id == task.id
    )


class CredentialSyncService:
    """Credential inject/reconcile flows with explicitly supplied collaborators."""

    def __init__(
        self,
        repositories: RunnerRepositories,
        infra: RunnerInfra,
        *,
        apply_operation_result: Callable[[str, str, dict[str, object]], bool],
        credential_resolver: CredentialResolver | None = None,
    ) -> None:
        """Compose this service without inheriting sibling behavior or state."""
        self.tasks = repositories.tasks
        self.workspaces = repositories.workspaces
        self.apply_operation_result = apply_operation_result
        self.frontend_bus = infra.frontend_bus
        self.ownership = infra.ownership
        self.runner_transport = infra.runner_transport
        self._credential_resolver = credential_resolver
        self.pending_inject: set[tuple[str, str]] = set()

    async def resolve_credential_selection(
        self,
        credential_ids: list[uuid.UUID],
        *,
        user: User | None,
        organization_id: uuid.UUID | None,
    ) -> ResolvedCredentials:
        """Resolve credentials requested for a workspace on behalf of *user*.

        Validates visibility, ownership, OAuth bindings and per-service
        uniqueness before any workspace state changes.

        Raises:
            ConflictError: When the user or organization is missing, or the
                selection violates a credential rule.
            NotFoundError: When a credential is missing or not visible.
        """
        if user is None or organization_id is None:
            raise ConflictError(
                "User and organization are required to resolve workspace credentials"
            )
        return await sync_to_async(CredentialSvc().resolve_credentials)(
            list(credential_ids), org_id=organization_id, user=user
        )

    def credential_resolve_call(self) -> Callable[[Workspace], ResolvedCredentials]:
        """Return the sync ``resolve_workspace_credentials`` callable to use.

        When the facade was constructed with ``credential_resolver=...``,
        its bound ``resolve_workspace_credentials`` method is used;
        otherwise ``CredentialSvc``'s. Callers wrap the result with
        ``sync_to_async``.
        """
        resolver = self._credential_resolver
        if resolver is not None:
            return resolver.resolve_workspace_credentials
        return CredentialSvc().resolve_workspace_credentials

    @staticmethod
    async def material_selection_changed(
        workspace_id: uuid.UUID, resolved: ResolvedCredentials
    ) -> bool:
        """Return whether *resolved* delivers other credentials than attached now."""
        attached = await sync_to_async(
            CredentialSvc().workspace_material_credential_ids
        )(workspace_id)
        return attached != resolved.material_ids

    @staticmethod
    def resolved_credentials_payload(
        resolved: ResolvedCredentials | None,
    ) -> CredentialPayload:
        """Serialize resolved credentials for a runner task payload (none: empty)."""
        if resolved is None:
            return CredentialPayload(env_vars={}, files=[], ssh_keys=[])
        return CredentialPayload(
            env_vars=dict(resolved.env_vars),
            files=[
                CredentialFilePayload(
                    target_path=file.target_path, content=file.content, mode=file.mode
                )
                for file in resolved.files
            ],
            ssh_keys=list(resolved.ssh_keys),
        )

    async def dispatch_credential_inject(
        self,
        workspace: Workspace,
        *,
        resolved: ResolvedCredentials | None = None,
        wait: bool = False,
    ) -> bool | None:
        """Replace persisted credentials on a running workspace.

        Args:
            workspace: Workspace whose on-disk secrets should match the
                desired attachment.
            resolved: Pre-resolved secrets. When omitted, secrets are loaded
                from the current workspace attachment (heartbeat path).
            wait: When True, wait for the runner acknowledgement and return
                whether credential material is present on disk.

        Returns:
            Acknowledged state when waiting, otherwise ``None``.
        """
        runner = workspace.runner
        if not runner.is_online:
            raise RunnerOfflineError(str(runner.id))
        if resolved is None:
            fresh = await sync_to_async(self.workspaces.get_by_id)(workspace.id)
            if fresh is None:
                return None
            # Heartbeat candidates may have been queued before capture acquired
            # its parent hold. Only ordinary reconciliation is fenced here;
            # lifecycle delivery supplies explicitly resolved credentials.
            if fresh.active_operation or fresh.current_task_id:
                return None
            workspace = fresh
            runner = workspace.runner
            resolved = await sync_to_async(self.credential_resolve_call())(workspace)

        task_id = generate_uuid()
        task = await sync_to_async(self.tasks.create)(
            NewTask(
                task_id=task_id,
                runner=runner,
                task_type=TaskType.INJECT_CREDENTIALS,
                workspace=workspace,
            )
        )
        payload: dict[str, object] = {
            "task_id": str(task_id),
            "workspace_id": str(workspace.id),
            **self.resolved_credentials_payload(resolved),
        }
        if wait:
            return await self._inject_and_wait(workspace, task, payload)
        # The durable command keeps the workspace fence on transport loss.
        # Delivery/recovery resolves the task after backend/runner restart.
        await self.runner_transport.emit_to_runner(
            runner, runner_events.TASK_INJECT_CREDENTIALS, payload
        )
        await sync_to_async(self.tasks.mark_in_progress)(task)
        return None

    async def _inject_and_wait(
        self, workspace: Workspace, task: Task, payload: dict[str, object]
    ) -> bool | None:
        """Deliver credentials and apply the runner's acknowledgement.

        An ACK is another delivery of the exact journal result: it goes
        through the common callback boundary; an unbound task is never
        completed and credential state is never inferred from RPC success
        alone. A late secret write must settle or be sealed before
        capture/reset, so any delivery failure is reported as a conflict.
        """
        runner = workspace.runner
        try:
            await sync_to_async(self.tasks.mark_in_progress)(task)
            response = await self.runner_transport.call_lifecycle(
                runner,
                runner_events.TASK_INJECT_CREDENTIALS,
                payload,
                ack_timeout=_CREDENTIAL_INJECT_TIMEOUT_SECONDS,
            )
            accepted = await self._apply_inject_ack(runner, task, workspace, response)
            if response.get("ok") is False:
                raise ConflictError(
                    failure_message(
                        {
                            **response,
                            "outcome_known": response.get("outcome_known", False),
                        }
                    )
                )
        except Exception as exc:
            raise ConflictError(
                f"Failed to apply credentials to the running workspace: {exc}"
            ) from exc
        present = response.get("credentials_present")
        return present if accepted and isinstance(present, bool) else None

    async def _apply_inject_ack(
        self,
        runner: Runner,
        task: Task,
        workspace: Workspace,
        response: Mapping[str, object],
    ) -> bool:
        """Apply an acknowledgement that names its operation; return acceptance."""
        identity = response.get("_operation_identity")
        failed = response.get("ok") is False
        present = response.get("credentials_present")
        if not isinstance(identity, dict) or not (failed or isinstance(present, bool)):
            return False
        return await sync_to_async(self.apply_operation_result)(
            str(runner.id),
            "workspace:error" if failed else "workspace:credentials_injected",
            {
                "task_id": str(task.id),
                "workspace_id": str(workspace.id),
                "credentials_present": present,
                "execution_finished": True,
                "outcome_known": response.get("outcome_known", not failed),
                "diagnostic_code": response.get("diagnostic_code"),
                **identity,
            },
        )

    async def dispatch_credential_reconcile(
        self, workspace_ids: list[uuid.UUID]
    ) -> None:
        """Apply desired credentials onto running workspaces (heartbeat)."""
        for workspace_id in workspace_ids:
            try:
                workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
                if workspace is None:
                    continue
                if workspace.status != WorkspaceStatus.RUNNING.value:
                    continue
                await self.dispatch_credential_inject(workspace, wait=False)
            except Exception:
                logger.exception(
                    "credential_reconcile_failed",
                    workspace_id=workspace_id,
                    secret_safe=True,
                )

    def handle_credentials_injected(
        self,
        task_id: str,
        workspace_id: str,
        *,
        credentials_present: object,
        runner_id: str | None = None,
    ) -> None:
        """Handle workspace:credentials_injected event from a runner.

        ``credentials_present`` is the runner's raw report; only a boolean
        settles the task.
        """
        task = self.tasks.get_by_id(uuid.UUID(task_id))
        if task is None:
            logger.warning("credentials_injected_unknown_task", task_id=task_id)
            return

        if not self.ownership.validate_task_runner(task, runner_id):
            return

        workspace = task.workspace
        if (
            not isinstance(credentials_present, bool)
            or workspace is None
            or not _open_injection(task, workspace, workspace_id)
        ):
            return

        self.workspaces.update_credentials_present(
            workspace, present=credentials_present
        )
        self.pending_inject.discard((str(workspace.runner_id), str(workspace.id)))
        self.frontend_bus.forward_workspace_status(workspace, task_id=task_id)
        self.tasks.complete(task)
        logger.info(
            "workspace_credentials_injected",
            workspace_id=workspace_id,
            credentials_present=credentials_present,
        )
