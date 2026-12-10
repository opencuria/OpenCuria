"""Reconcile runner observations and apply workspace inactivity policy."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import structlog
from asgiref.sync import async_to_sync, sync_to_async
from django.db import DatabaseError
from django.utils import timezone

from apps.credentials.services.credentials import CredentialSvc
from apps.runners.exceptions import RunnerOfflineError, WorkspaceStateError
from apps.runners.services.infra.session_store import DesktopObservation
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceStatus

if TYPE_CHECKING:
    from apps.runners.models.runners import Runner
    from apps.runners.models.workspaces import Task, Workspace, WorkspaceProcess
    from apps.runners.services.domains.process_state import ProcessStateService
    from apps.runners.services.domains.runner_lifecycle import RunnerLifecycleService
    from apps.runners.services.domains.workspace_lifecycle import (
        WorkspaceLifecycleService,
    )
    from apps.runners.services.infra.context import RunnerInfra
    from apps.runners.services.ports import RunnerRepositories
    from common.generated.realtime_runner import HeartbeatWorkspace

logger = structlog.get_logger(__name__)


class HeartbeatReconcilerService:
    """Heartbeat handling and auto-stop with explicitly supplied collaborators."""

    def __init__(
        self,
        repositories: RunnerRepositories,
        infra: RunnerInfra,
        *,
        process_state: ProcessStateService,
        runner_lifecycle: RunnerLifecycleService,
        workspace_lifecycle: WorkspaceLifecycleService,
    ) -> None:
        """Compose this service without inheriting sibling behavior or state."""
        self.runners = repositories.runners
        self.workspaces = repositories.workspaces
        self.frontend_bus = infra.frontend_bus
        self.process_state = process_state
        self.runner_lifecycle = runner_lifecycle
        self.session_store = infra.session_store
        self.workspace_lifecycle = workspace_lifecycle
        self.pending_process_verify: dict[str, list[WorkspaceProcess]] = {}

    def _get_workspace_auto_stop_deadline(
        self, workspace: Workspace
    ) -> datetime | None:
        """Return the inactivity deadline for a workspace, or None when disabled."""
        organization = getattr(getattr(workspace, "runner", None), "organization", None)
        timeout_minutes = getattr(
            organization,
            "workspace_auto_stop_timeout_minutes",
            None,
        )
        if (
            timeout_minutes is None
            or timeout_minutes <= 0
            or workspace.status != WorkspaceStatus.RUNNING.value
        ):
            return None
        return workspace.last_activity_at + timedelta(minutes=timeout_minutes)

    def _should_auto_stop_workspace(
        self,
        workspace: Workspace,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Return True if inactivity policy requires stopping the workspace."""
        if workspace.status != WorkspaceStatus.RUNNING.value:
            return False
        if workspace.active_operation or workspace.current_task_id:
            return False
        if getattr(workspace, "has_active_harness_session", False):
            return False
        runner = getattr(workspace, "runner", None)
        if runner is None or not runner.is_online:
            return False
        deadline = self._get_workspace_auto_stop_deadline(workspace)
        if deadline is None:
            return False
        return deadline <= (now or timezone.now())

    async def auto_stop_inactive_workspaces(
        self,
        *,
        runner_id: uuid.UUID | None = None,
        organization_id: uuid.UUID | None = None,
        now: datetime | None = None,
        workspaces: Sequence[Workspace] | None = None,
    ) -> list[Task]:
        """Stop running workspaces whose inactivity deadline has elapsed."""
        evaluation_time = now or timezone.now()
        if workspaces is None:
            if runner_id is not None:
                workspaces = await sync_to_async(
                    lambda: list(self.workspaces.list_by_runner(runner_id))
                )()
            elif organization_id is not None:
                workspaces = await sync_to_async(
                    lambda: list(self.workspaces.list_by_organization(organization_id))
                )()
            else:
                workspaces = await sync_to_async(
                    lambda: list(self.workspaces.list_all())
                )()

        dispatched: list[Task] = []
        for workspace in workspaces:
            try:
                task = await self.auto_stop_if_inactive(
                    workspace.id, now=evaluation_time
                )
            except (ConflictError, RunnerOfflineError, WorkspaceStateError) as exc:
                logger.info(
                    "inactivity_auto_stop_skipped",
                    workspace_id=str(workspace.id),
                    reason=str(exc),
                )
                continue
            if task is None:
                continue
            logger.info(
                "inactivity_auto_stop_dispatched", workspace_id=str(workspace.id)
            )
            dispatched.append(task)

        return dispatched

    async def auto_stop_if_inactive(
        self,
        workspace_id: uuid.UUID,
        *,
        now: datetime | None = None,
    ) -> Task | None:
        """Stop one workspace when the inactivity policy requires it.

        Returns None when the workspace stays running. ``stop_workspace``
        re-checks eligibility under the runner lock and raises
        ``ConflictError`` when state changed since this read.
        """
        # Heartbeat reconciliation may have loaded this workspace before a
        # scheduled/manual harness run started. Refresh its busy-session
        # state through the gateway at the auto-stop decision boundary.
        # Manual stops keep their existing behavior in stop_workspace().
        workspace = await sync_to_async(self.runner_lifecycle.get_workspace_or_none)(
            workspace_id
        )
        if workspace is None or not self._should_auto_stop_workspace(
            workspace, now=now
        ):
            return None
        return await self.workspace_lifecycle.stop_workspace(
            workspace.id, auto_stop=True
        )

    def handle_heartbeat(
        self,
        runner: Runner,
        workspaces: Sequence[HeartbeatWorkspace],
    ) -> list[uuid.UUID]:
        """Handle runner:heartbeat event — reconcile workspace state.

        Compares the runner's reported guest states with the backend's
        records and updates any stale entries.

        Args:
            runner: The Runner that sent the heartbeat.
            workspaces: The observed state of each workspace the runner hosts.

        Returns:
            Workspace IDs whose on-disk credentials need live reconciliation.
        """
        self.runners.update_heartbeat(runner)
        reports = {report["workspace_id"]: report for report in workspaces}
        backend_workspaces = list(self.workspaces.list_by_runner(runner.id))
        # Failed workspaces follow observed power states again once they were
        # provisioned; failed creations may hide a partial guest.
        recoverable_ids = self.workspaces.list_provisioned_ids(
            [
                ws.id
                for ws in backend_workspaces
                if ws.status == WorkspaceStatus.FAILED.value and str(ws.id) in reports
            ]
        )
        # Unknown resources are inventory evidence, never cleanup authority.
        credential_sync_ids: list[uuid.UUID] = []
        # Vanished process rows collected during the sync reconcile pass. The
        # heartbeat itself is sync (no RPC allowed), so verification against
        # the runner happens in ``reconcile_vanished_processes`` (async, called
        # by the Socket.IO handler after this returns).
        pending_vanished: dict[str, list[WorkspaceProcess]] = {}
        for ws in backend_workspaces:
            report = self._observed_report(ws, reports, recoverable_ids)
            if report is None:
                continue
            new_status = self._apply_observed_status(runner, ws, report["status"])
            if new_status is None:
                continue
            if new_status != WorkspaceStatus.RUNNING:
                self._settle_stopped_guest(str(ws.id), new_status)
                continue
            if self._needs_credential_sync(ws):
                credential_sync_ids.append(ws.id)
            vanished = self._reconcile_processes(str(ws.id), report)
            if vanished:
                pending_vanished.setdefault(str(ws.id), []).extend(vanished)
            self._sync_desktop(runner, str(ws.id), report)

        async_to_sync(self.auto_stop_inactive_workspaces)(
            runner_id=runner.id,
            workspaces=backend_workspaces,
        )
        self._stash_vanished(pending_vanished)
        return credential_sync_ids

    def _observed_report(
        self,
        ws: Workspace,
        reports: Mapping[str, HeartbeatWorkspace],
        recoverable_ids: set[uuid.UUID],
    ) -> HeartbeatWorkspace | None:
        """Return the observation that may reconcile a workspace, if any."""
        ws_id = str(ws.id)
        if ws.status == WorkspaceStatus.DELETED.value or (
            ws.status == WorkspaceStatus.FAILED.value and ws.id not in recoverable_ids
        ):
            return None
        if ws.status in _DELETION_STATUSES:
            self.session_store.cleanup_desktop_state(ws_id)
            return None
        if ws.current_task_id or ws.active_operation:
            # Observations may arrive before guest preparation/scrubbing is
            # finished. The bound lifecycle result owns these transitions.
            return None
        # Absence from a partial/failed scan proves nothing.
        return reports.get(ws_id)

    def _apply_observed_status(
        self, runner: Runner, ws: Workspace, observed: str
    ) -> WorkspaceStatus | None:
        """Persist the observed power state; None when it settles nothing."""
        new_status = self._map_instance_status(observed)
        if new_status is None:
            # A transitional power state settles in a later observation.
            return None
        if ws.status == WorkspaceStatus.FAILED.value and new_status not in {
            WorkspaceStatus.RUNNING,
            WorkspaceStatus.STOPPED,
        }:
            return None
        if new_status.value == ws.status:
            return new_status
        # Never promote CREATING → RUNNING via heartbeat. Only the explicit
        # workspace:created event (sent after repos are cloned and SSH is
        # established) may do that.
        if (
            ws.status == WorkspaceStatus.CREATING.value
            and new_status == WorkspaceStatus.RUNNING
        ):
            return None
        logger.info(
            "heartbeat_status_changed",
            workspace_id=str(ws.id),
            old_status=ws.status,
            new_status=new_status,
        )
        if not self.workspaces.reconcile_heartbeat_status(
            ws, new_status, runner_sid=runner.sid
        ):
            # A newer result/admission/tombstone won since the list query; do
            # not apply any cleanup from this old snapshot.
            return None
        self.frontend_bus.forward_workspace_status(ws, status=new_status)
        return new_status

    def _settle_stopped_guest(self, ws_id: str, new_status: WorkspaceStatus) -> None:
        """Drop desktop state of a guest that no longer runs; reap stopped ones."""
        self.session_store.cleanup_desktop_state(ws_id)
        if new_status != WorkspaceStatus.STOPPED:
            return
        # One workspace's failure must not stop the reconciliation of the rest.
        try:
            self.process_state.mark_processes_killed(ws_id, reason="workspace_stopped")
        except Exception:
            logger.exception(
                "process_kill_failed", workspace_id=ws_id, secret_safe=True
            )

    @staticmethod
    def _needs_credential_sync(ws: Workspace) -> bool:
        """Tell whether a running guest's credential material is out of date.

        Ordinary material is reconciled against the runner-acknowledged state;
        OAuth remains server-side and is never injected.
        """
        try:
            resolved = CredentialSvc().resolve_workspace_credentials(ws)
        except Exception:
            logger.exception(
                "credential_material_resolution_failed",
                workspace_id=str(ws.id),
                secret_safe=True,
            )
            return False
        return (
            not ws.current_task_id
            and not ws.active_operation
            and ws.status != WorkspaceStatus.FAILED.value
            and ws.credentials_present != resolved.has_material
        )

    def _reconcile_processes(
        self, ws_id: str, report: HeartbeatWorkspace
    ) -> list[WorkspaceProcess]:
        """Reconcile background processes with the reported list.

        Vanished rows are NOT marked exited here: the heartbeat is sync (no
        RPC), so they are returned for the async
        ``reconcile_vanished_processes`` pass after verify. Live-exited rows
        are marked EXITED immediately.
        """
        reported = report.get("processes")
        if not isinstance(reported, list):
            return []
        try:
            _, vanished = self.process_state.reconcile_workspace_processes(
                ws_id, reported
            )
            self.process_state.sweep_unconfirmed_processes(ws_id)
        except Exception:
            logger.exception(
                "process_reconcile_failed", workspace_id=ws_id, secret_safe=True
            )
            return []
        return vanished

    def _sync_desktop(
        self, runner: Runner, ws_id: str, report: HeartbeatWorkspace
    ) -> None:
        """Reconcile the cached desktop state from a fenced observation."""
        if "desktop" not in report:
            return
        self.session_store.sync_desktop_state_from_heartbeat(
            ws_id,
            DesktopObservation(
                desktop=report["desktop"],
                epoch=report.get("desktop_epoch", ""),
                generation=report.get("desktop_generation"),
                session_tracked=report.get("desktop_session_tracked", False),
            ),
            runner_id=str(runner.id),
        )

    def _stash_vanished(self, pending: dict[str, list[WorkspaceProcess]]) -> None:
        """Stash vanished candidates for the async verify pass.

        The sync heartbeat cannot do RPCs, so ``reconcile_vanished_processes``
        (called by the Socket.IO handler) picks them up. Merged per workspace
        id so repeated heartbeats before the async pass cannot duplicate rows.
        """
        for ws_id, rows in pending.items():
            bucket = self.pending_process_verify.setdefault(ws_id, [])
            known = {str(process.id) for process in bucket}
            for process in rows:
                if str(process.id) not in known:
                    bucket.append(process)
                    known.add(str(process.id))

    async def reconcile_vanished_processes(
        self,
        runner: Runner,
    ) -> list[uuid.UUID]:
        """Verify heartbeat-vanished process rows against the runner.

        Called by the Socket.IO heartbeat handler after the sync
        :meth:`handle_heartbeat` stashed candidates in
        ``_pending_process_verify``. Live rows reattach as RUNNING,
        confirmed-gone rows become EXITED, unverifiable rows stay
        RUNNING (fail-open). The stash is always drained, even on
        failure, so one bad workspace cannot wedge later heartbeats.
        Returns IDs of changed processes.
        """
        pending = self.pending_process_verify
        self.pending_process_verify = {}
        changed: list[uuid.UUID] = []
        for ws_id_str, rows in pending.items():
            try:
                workspace_uuid = uuid.UUID(str(ws_id_str))
            except (ValueError, TypeError, AttributeError):
                continue
            workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_uuid)
            if workspace is None:
                continue
            # Only verify while the workspace is still running and the
            # runner still owns it; anything else leaves rows untouched
            # (workspace lifecycle handlers own those transitions).
            if workspace.status != WorkspaceStatus.RUNNING.value:
                continue
            try:
                owner_id = await sync_to_async(self.workspaces.get_runner_id)(
                    workspace_uuid
                )
            except DatabaseError:
                logger.exception(
                    "vanished_process_owner_unreadable",
                    workspace_id=ws_id_str,
                    secret_safe=True,
                )
                continue
            if owner_id is None or owner_id != runner.id:
                continue
            try:
                changed.extend(
                    await self.process_state.reverify_vanished_processes(
                        workspace_uuid, rows
                    )
                )
            except Exception:
                logger.exception(
                    "vanished_process_verification_failed",
                    workspace_id=ws_id_str,
                    secret_safe=True,
                )
        return changed

    @staticmethod
    def _map_instance_status(status: str) -> WorkspaceStatus | None:
        """Map a runtime instance status string to a WorkspaceStatus value.

        Supports normalized QEMU/libvirt domain states. Returns None for
        transitional states that keep the current workspace status; unknown
        or unusable states map to FAILED.
        """
        if status in {"creating", "stopping"}:
            return None
        return _INSTANCE_STATUSES.get(status, WorkspaceStatus.FAILED)


#: Workspace status per normalized QEMU/libvirt domain state.
_INSTANCE_STATUSES = {
    "running": WorkspaceStatus.RUNNING,
    "blocked": WorkspaceStatus.RUNNING,
    "exited": WorkspaceStatus.STOPPED,
    "dead": WorkspaceStatus.FAILED,
    "removing": WorkspaceStatus.DELETING,
    "created": WorkspaceStatus.CREATING,
    "stopped": WorkspaceStatus.STOPPED,
    "failed": WorkspaceStatus.FAILED,
    "removed": WorkspaceStatus.DELETED,
}
#: Workspaces on their way out keep no desktop state.
_DELETION_STATUSES = (
    WorkspaceStatus.PENDING_DELETION,
    WorkspaceStatus.DELETING,
    WorkspaceStatus.DELETE_FAILED,
)
