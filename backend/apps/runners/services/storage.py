"""Runner storage inventory: runner scan intake and admin inspection.

Runners report scans over Socket.IO; REST exposes the admin views.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async

from apps.organizations.services import OrganizationService
from apps.runners.domain.json_guards import is_array, is_object
from apps.runners.repositories.disposition import (
    CaptureRequestRecord,
    OperationRecord,
)
from apps.runners.repositories.inventory import InventoryRepository
from apps.runners.repositories.runners import RunnerRepository
from apps.runners.schemas.runners import (
    RunnerStorageOut,
    StorageCaptureRequestOut,
    StorageGenerationOut,
    StorageOperationOut,
    StorageRuntimeOut,
)
from common.exceptions import NotFoundError
from common.user_labels import private_workspace_name

from .activity import ActivityService, ActivitySubjects, WorkspaceOwner
from .inventory_inspection import InventoryInspectionService, image_names

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.runners.models.runners import Runner

#: Bounds of one runner scan; the shared database never stores larger reports.
MAX_INVENTORY_RESOURCES = 10_000
MAX_RESOURCE_REFERENCES = 256
MAX_SCAN_NOTES = 100
MAX_JSON_FIELD_BYTES = 64 * 1024


def _bounded_json(value: object, *, max_items: int | None = None) -> bool:
    """Return whether *value* is small enough to persist as a JSON field."""
    if max_items is not None and (not is_array(value) or len(value) > max_items):
        return False
    try:
        return len(json.dumps(value)) <= MAX_JSON_FIELD_BYTES
    except (TypeError, ValueError):
        return False


def _bounded_resource(item: object) -> bool:
    """Return whether one scanned resource stays within the persisted bounds."""
    if not is_object(item):
        return False
    return all(
        _bounded_json(item.get(key, []), max_items=MAX_RESOURCE_REFERENCES)
        for key in ("aliases", "dependencies")
    ) and _bounded_json(item.get("metadata", {}))


def _bounded_runtime(scan: object) -> bool:
    """Return whether one runtime scan stays within the persisted bounds."""
    if not is_object(scan):
        return False
    resources = scan.get("resources")
    if not is_array(resources) or len(resources) > MAX_INVENTORY_RESOURCES:
        return False
    return (
        _bounded_json(scan.get("errors", []), max_items=MAX_SCAN_NOTES)
        and _bounded_json(scan.get("filesystems", []), max_items=MAX_SCAN_NOTES)
        and all(_bounded_resource(item) for item in resources)
    )


def is_bounded_inventory(payload: object) -> bool:
    """Return whether a runner scan stays within the persisted size bounds."""
    if not is_object(payload):
        return False
    runtimes = payload.get("runtimes")
    if not is_array(runtimes):
        return False
    return all(_bounded_runtime(scan) for scan in runtimes)


def _public_capture(request: CaptureRequestRecord) -> StorageCaptureRequestOut:
    """Present a capture request without the workspace name."""
    return StorageCaptureRequestOut(
        id=request.id,
        workspace_id=request.workspace_id,
        image_id=request.image_id,
        image__name=request.image_name,
        phase=request.phase,
        child_id=request.child_id,
        image__creating_task_id=request.image_creating_task_id,
        prior_running=request.prior_running,
        resume_suppressed=request.resume_suppressed,
        diagnostic=request.diagnostic,
        created_at=request.created_at,
    )


@dataclass(frozen=True)
class _WorkspaceNames:
    """Keep workspace names only for their owner; admins see owner labels."""

    owners: Mapping[str, WorkspaceOwner]
    viewer_id: int

    def visible(self, workspace_id: object, name: str | None) -> str:
        """Return the name for its owner and an empty string for anyone else."""
        owner = self.owners.get(str(workspace_id))
        return private_workspace_name(
            name,
            owner_id=owner["owner_id"] if owner else None,
            viewer_id=self.viewer_id,
        )

    def hide_in_runtimes(self, runtimes: list[StorageRuntimeOut]) -> None:
        """Hide foreign names of the workspaces scanned resources belong to."""
        for runtime in runtimes:
            for resource in runtime.resources:
                workspace = resource.workspace
                if workspace:
                    workspace.name = self.visible(workspace.id, workspace.name)

    def hide_in_generations(self, generations: list[StorageGenerationOut]) -> None:
        """Hide foreign names of the workspaces depending on image versions."""
        for generation in generations:
            for workspace in generation.dependencies:
                workspace.name = self.visible(workspace.id, workspace.name)

    def operation(self, operation: OperationRecord) -> StorageOperationOut:
        """Present an operation; its workspace is named only for its owner."""
        return StorageOperationOut(
            task_id=operation.task_id,
            task__type=operation.task_type,
            task__status=operation.task_status,
            task__error=operation.task_error,
            task__workspace_id=operation.workspace_id,
            task__workspace__name=self.visible(
                operation.workspace_id, operation.workspace_name
            )
            or None,
            task__workspace__current_task_id=operation.workspace_current_task_id,
            phase=operation.phase,
            target=operation.target,
            heartbeat_at=operation.heartbeat_at,
            deadline_at=operation.deadline_at,
            deliveries=operation.deliveries,
            created_at=operation.created_at,
        )


class StorageService:
    """Read cached observations and explicitly request a fresh full scan."""

    @staticmethod
    def record_inventory(
        runner_id: str, session: str, scan: Mapping[str, object]
    ) -> bool:
        """Persist a bounded runner scan unless its session or sequence is obsolete.

        Older scans of the runner are pruned in the same transaction.
        """
        if not is_bounded_inventory(scan):
            return False
        return InventoryRepository.record(runner_id, session, scan)

    @staticmethod
    def authorized_runner(
        user: User, organization_id: uuid.UUID, runner_id: uuid.UUID
    ) -> Runner:
        """Return a runner of the organization for one of its administrators."""
        OrganizationService().require_admin(user, organization_id)
        runner = RunnerRepository.get_by_id(runner_id)
        if runner is None or runner.organization_id != organization_id:
            raise NotFoundError("Runner", str(runner_id))
        return runner

    def detail(
        self, user: User, organization_id: uuid.UUID, runner_id: uuid.UUID
    ) -> RunnerStorageOut:
        """Return the cached storage graph with grouped activities.

        Internal workflow facts are used for grouping, not exposed as raw
        records; workspace names are shown only to their owner.
        """
        runner = self.authorized_runner(user, organization_id, runner_id)
        inspection = InventoryInspectionService.inspect(runner)
        owners = inspection.workspace_owners
        activity = inspection.activity
        activities = ActivityService.project(
            activity,
            ActivitySubjects(
                owners=owners,
                image_names=image_names(inspection.generations),
                viewer_id=user.id,
            ),
        )
        names = _WorkspaceNames(owners, viewer_id=user.id)
        names.hide_in_runtimes(inspection.runtimes)
        names.hide_in_generations(inspection.generations)
        return RunnerStorageOut(
            runner_id=inspection.runner_id,
            runner_online=inspection.runner_online,
            latest_snapshot_id=inspection.latest_snapshot_id,
            latest_complete=inspection.latest_complete,
            runtimes=inspection.runtimes,
            generations=inspection.generations,
            capture_requests=[
                _public_capture(request) for request in activity.capture_requests
            ],
            operations=[names.operation(op) for op in activity.operations],
            activities=activities,
        )

    async def refresh(
        self, user: User, organization_id: uuid.UUID, runner_id: uuid.UUID
    ) -> dict[str, object]:
        """Ask the runner for a full scan; cached reads never dispatch one."""
        runner = await sync_to_async(self.authorized_runner)(
            user, organization_id, runner_id
        )
        return await sync_to_async(InventoryRepository.request_refresh)(runner)
