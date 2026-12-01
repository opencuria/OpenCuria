"""Runner storage inventory: runner scan intake and admin inspection.

Runners report scans over Socket.IO; REST exposes the admin views.
"""

import json

from asgiref.sync import sync_to_async

from apps.organizations.services import OrganizationService
from apps.runners.repositories.inventory import InventoryRepository
from apps.runners.repositories.runners import RunnerRepository
from common.exceptions import NotFoundError
from common.user_labels import private_workspace_name

from .activity import ActivityService
from .inventory_inspection import InventoryInspectionService

#: Bounds of one runner scan; the shared database never stores larger reports.
MAX_INVENTORY_RESOURCES = 10_000
MAX_RESOURCE_REFERENCES = 256
MAX_SCAN_NOTES = 100
MAX_JSON_FIELD_BYTES = 64 * 1024


def _bounded_json(value: object, *, max_items: int | None = None) -> bool:
    """Return whether *value* is small enough to persist as a JSON field."""
    if max_items is not None and (
        not isinstance(value, list) or len(value) > max_items
    ):
        return False
    try:
        return len(json.dumps(value)) <= MAX_JSON_FIELD_BYTES
    except (TypeError, ValueError):
        return False


def is_bounded_inventory(payload: object) -> bool:
    """Return whether a runner scan stays within the persisted size bounds."""
    if not isinstance(payload, dict) or not isinstance(payload.get("runtimes"), list):
        return False
    for scan in payload["runtimes"]:
        if not isinstance(scan, dict):
            return False
        resources = scan.get("resources")
        if not isinstance(resources, list) or len(resources) > MAX_INVENTORY_RESOURCES:
            return False
        if not _bounded_json(scan.get("errors", []), max_items=MAX_SCAN_NOTES):
            return False
        if not _bounded_json(scan.get("filesystems", []), max_items=MAX_SCAN_NOTES):
            return False
        for item in resources:
            if not isinstance(item, dict):
                return False
            for key in ("aliases", "dependencies"):
                if not _bounded_json(
                    item.get(key, []), max_items=MAX_RESOURCE_REFERENCES
                ):
                    return False
            if not _bounded_json(item.get("metadata", {})):
                return False
    return True


class StorageService:
    """Read cached observations and explicitly request a fresh full scan."""

    @staticmethod
    def record_inventory(runner_id: str, session: str, scan: dict) -> bool:
        """Persist a bounded runner scan unless its session or sequence is obsolete.

        Older scans of the runner are pruned in the same transaction.
        """
        if not is_bounded_inventory(scan):
            return False
        return InventoryRepository.record(runner_id, session, scan)

    @staticmethod
    def authorized_runner(user, organization_id, runner_id):
        OrganizationService().require_admin(user, organization_id)
        runner = RunnerRepository.get_by_id(runner_id)
        if runner is None or runner.organization_id != organization_id:
            raise NotFoundError("Runner", str(runner_id))
        return runner

    def detail(self, user, organization_id, runner_id) -> dict:
        runner = self.authorized_runner(user, organization_id, runner_id)
        detail = InventoryInspectionService.inspect(runner)
        detail["activities"] = [
            activity.model_dump(mode="json")
            for activity in ActivityService.project(detail, viewer_id=user.id)
        ]
        # Internal workflow facts are used for grouping, not exposed as raw records.
        detail.pop("recreate_requests")
        detail.pop("deletions")
        self._hide_foreign_workspace_names(detail, viewer_id=user.id)
        return detail

    @staticmethod
    def _hide_foreign_workspace_names(detail: dict, *, viewer_id: int) -> None:
        """Keep workspace names only for their owner; admins see owner labels."""
        owners = detail.pop("workspace_owners")

        def visible(workspace_id, name: str | None) -> str:
            owner_id = owners.get(str(workspace_id), {}).get("owner_id")
            return private_workspace_name(name, owner_id=owner_id, viewer_id=viewer_id)

        for runtime in detail["runtimes"]:
            for resource in runtime["resources"]:
                if resource["workspace"]:
                    workspace = resource["workspace"]
                    workspace["name"] = visible(workspace["id"], workspace["name"])
        for generation in detail["generations"]:
            for workspace in generation["dependencies"]:
                workspace["name"] = visible(workspace["id"], workspace["name"])
        for request in detail["capture_requests"]:
            request.pop("workspace__name", None)
        for operation in detail["operations"]:
            operation["task__workspace__name"] = (
                visible(
                    operation["task__workspace_id"], operation["task__workspace__name"]
                )
                or None
            )

    async def refresh(self, transport, user, organization_id, runner_id) -> dict:
        runner = await sync_to_async(self.authorized_runner)(
            user, organization_id, runner_id
        )
        return await sync_to_async(InventoryRepository.request_refresh)(runner)
