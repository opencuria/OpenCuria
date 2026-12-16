"""Compose cached storage evidence, version usage and workflow diagnostics.

Inventory persistence supplies fully loaded records. Freshness, physical
reachability and user-visible storage state belong to this read service;
inspection never reconciles or mutates the underlying workflows.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.utils import timezone

from apps.runners.models.images import ImageInstance
from apps.runners.models.inventory import InventoryRuntime
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from apps.runners.repositories.disposition import ActivityRecords, ActivityRepository
from apps.runners.repositories.image_lines import (
    ImageLine,
    ImageLineRepository,
    RetentionRepository,
)
from apps.runners.repositories.inventory import (
    InventoryInspectionData,
    InventoryObservation,
    InventoryRepository,
)
from apps.runners.schemas.images import ImageVersionRetention
from apps.runners.schemas.runners import (
    StorageDiagnosticsOut,
    StorageFilesystemOut,
    StorageGenerationOut,
    StorageResourceOut,
    StorageRuntimeOut,
    StorageWorkspaceOut,
)
from common.user_labels import owner_label

from .activity import WorkspaceOwner
from .image_retention import ImageRetentionService

#: A cached scan older than this is no longer proof of what a runner holds.
FRESH_FOR = timedelta(minutes=5)
#: Workspace states that no longer depend on an image version.
_GONE_WORKSPACE_STATES = {"deleted", "removed"}
#: Build assignment states whose current generation is not in use.
_INACTIVE_ASSIGNMENT_STATES = {"deleted", "retired", "deactivated"}


@dataclass(frozen=True)
class StorageInspection:
    """Cached storage graph, version usage and the runner's workflow records."""

    runner_id: str
    runner_online: bool
    runtimes: list[StorageRuntimeOut]
    latest_snapshot_id: int | None
    latest_complete: bool
    #: Owners of every workspace on the runner. Presentation uses them to
    #: show other users' workspaces by owner instead of their private names.
    workspace_owners: dict[str, WorkspaceOwner]
    generations: list[StorageGenerationOut]
    activity: ActivityRecords


def _optional_id(value: uuid.UUID | int | None) -> str | None:
    """Render an optional identity as text."""
    return str(value) if value else None


def _metadata_text(metadata: Mapping[str, object], key: str) -> str | None:
    """Return a textual scan metadata value, ignoring other JSON types."""
    value = metadata.get(key)
    return value if isinstance(value, str) else None


def _is_fresh(runner: Runner, data: InventoryInspectionData, now: datetime) -> bool:
    """Tell whether the cached complete scan is the runner's current proof."""
    scan, latest = data.scan, data.latest
    if scan is None or latest is None or not latest.complete or not runner.is_online:
        return False
    snapshot = scan.snapshot
    window_start = now - FRESH_FOR
    return (
        scan.snapshot_id == latest.id
        and snapshot.session == runner.sid
        and snapshot.received_at > window_start
        and window_start < scan.collected_at <= now
    )


def _resource_workspace(workspace: Workspace | None) -> StorageWorkspaceOut | None:
    """Describe the workspace of a resource, if it belongs to one."""
    if workspace is None:
        return None
    return StorageWorkspaceOut(
        id=str(workspace.id),
        base_image_instance_id=str(workspace.base_image_instance_id),
        owner_id=str(workspace.created_by_id),
        owner_label=owner_label(workspace.created_by),
        name=workspace.name,
        status=workspace.status,
        last_activity_at=workspace.last_activity_at,
    )


def _resource_view(observation: InventoryObservation) -> StorageResourceOut:
    """Present one scanned resource with its graph references."""
    resource = observation.resource
    return StorageResourceOut(
        physical_id=resource.physical_id,
        kind=resource.kind,
        managed=resource.managed,
        state=resource.state,
        allocated_bytes=resource.allocated_bytes,
        logical_bytes=resource.logical_bytes,
        virtual_bytes=resource.virtual_bytes,
        shared_bytes=resource.shared_bytes,
        reclaimable_bytes=resource.reclaimable_bytes,
        aliases=observation.aliases,
        dependencies=observation.dependencies,
        image_id=_optional_id(resource.image_id),
        workspace=_resource_workspace(resource.workspace),
        filesystem_id=_metadata_text(resource.metadata, "filesystem_id"),
        file_identity=_metadata_text(resource.metadata, "file_identity"),
        provenance=resource.provenance,
    )


def _diagnostics_view(
    diagnostic: InventoryRuntime | None,
) -> StorageDiagnosticsOut | None:
    """Present the completeness of the latest scan, complete or not."""
    if diagnostic is None:
        return None
    return StorageDiagnosticsOut(
        complete=diagnostic.complete,
        errors=diagnostic.errors,
        collected_at=diagnostic.collected_at,
        foreign_resource_count=diagnostic.foreign_resource_count,
    )


def _runtime_view(data: InventoryInspectionData, *, fresh: bool) -> StorageRuntimeOut:
    """Present the cached complete scan and the latest diagnostics."""
    scan = data.scan
    diagnostics = _diagnostics_view(data.diagnostic)
    if scan is None:
        return StorageRuntimeOut(
            fresh=fresh,
            snapshot_id=None,
            epoch=None,
            sequence=None,
            collected_at=None,
            received_at=None,
            filesystems=[],
            resources=[],
            diagnostics=diagnostics,
        )
    return StorageRuntimeOut(
        fresh=fresh,
        snapshot_id=scan.snapshot_id,
        epoch=str(scan.snapshot.epoch),
        sequence=scan.snapshot.sequence,
        collected_at=scan.collected_at,
        received_at=scan.snapshot.received_at,
        filesystems=[
            StorageFilesystemOut.model_validate(filesystem)
            for filesystem in scan.filesystems
        ],
        resources=[_resource_view(observation) for observation in data.resources],
        diagnostics=diagnostics,
    )


def _workspace_states(runtimes: list[StorageRuntimeOut]) -> dict[str, str]:
    """Return each workspace's observed state from its domain resources.

    Domain observations alone describe workspace runtime state; disks retain
    dependency ownership, never state authority. Managed observations come
    first, then stable identity; known states never yield to unknown ones.
    """
    states: dict[str, str] = {}
    for runtime in runtimes:
        for resource in sorted(
            runtime.resources,
            key=lambda r: (not r.managed, r.physical_id),
        ):
            workspace = resource.workspace
            if resource.kind == "workspace" and workspace:
                states.setdefault(workspace.id, resource.state)
    return states


def _workspace_bytes(runtimes: list[StorageRuntimeOut]) -> dict[str, int]:
    """Return the allocated bytes of each workspace's own disks and ISOs."""
    allocated: dict[str, int] = {}
    for runtime in runtimes:
        for resource in runtime.resources:
            workspace = resource.workspace
            if workspace and resource.kind != "workspace":
                allocated[workspace.id] = allocated.get(workspace.id, 0) + (
                    resource.allocated_bytes or 0
                )
    return allocated


def _is_current(image: ImageInstance) -> bool:
    """Tell whether a version is its active build's current generation."""
    build = image.build_job
    return bool(
        build
        and image.status != "deleted"
        and build.status not in _INACTIVE_ASSIGNMENT_STATES
        and build.current_generation_id == image.id
    )


def _dependent_view(
    workspace: Workspace, *, states: dict[str, str], allocated: dict[str, int]
) -> StorageWorkspaceOut:
    """Present a workspace that depends on an image version."""
    return StorageWorkspaceOut(
        id=str(workspace.id),
        base_image_instance_id=str(workspace.base_image_instance_id),
        pending_base_image_instance_id=_optional_id(
            workspace.pending_base_image_instance_id
        ),
        allocated_bytes=allocated.get(str(workspace.id)),
        name=workspace.name,
        owner_id=str(workspace.created_by_id),
        owner_label=owner_label(workspace.created_by),
        status=workspace.status,
        last_activity_at=workspace.last_activity_at,
        observed_state=states.get(str(workspace.id), "unknown"),
    )


@dataclass(frozen=True)
class _LineFacts:
    """The latest version and retention labels of one version line."""

    latest: uuid.UUID | None
    labels: dict[uuid.UUID, ImageVersionRetention]


class _GenerationViews:
    """Present image versions against one inspection's scanned resources."""

    def __init__(
        self,
        runtimes: list[StorageRuntimeOut],
        workspaces: list[Workspace],
    ) -> None:
        """Index the scanned resources and workspace facts once."""
        self.resources = [r for runtime in runtimes for r in runtime.resources]
        self.runtime = next(iter(runtimes), None)
        self.workspaces = workspaces
        self.states = _workspace_states(runtimes)
        self.allocated = _workspace_bytes(runtimes)
        self._lines: dict[ImageLine, _LineFacts] = {}

    def line_facts(self, line: ImageLine) -> _LineFacts:
        """Read the latest version and retention of a line once per inspection."""
        if line not in self._lines:
            latest = ImageLineRepository.latest(line)
            # Lines on an instance runner belong to different owners.
            keep = ImageRetentionService.keep_for(RetentionRepository.owner_of(line))
            self._lines[line] = _LineFacts(
                latest=latest.id if latest else None,
                labels=ImageRetentionService.retention_labels(line, keep),
            )
        return self._lines[line]

    def consumers(self, observed: list[StorageResourceOut]) -> set[str]:
        """Return the observed resources and everything depending on them.

        Reverse physical dependencies are followed recursively; provenance is
        deliberately ignored.
        """
        consumers = {r.physical_id for r in observed}
        while True:
            expanded = consumers | {
                r.physical_id
                for r in self.resources
                if any(dep in consumers for dep in r.dependencies)
            }
            if expanded == consumers:
                return consumers
            consumers = expanded

    def dependents(self, image: ImageInstance, consumers: set[str]) -> list[Workspace]:
        """Return live workspaces that use a version or its physical consumers."""
        physical = {
            r.workspace.id
            for r in self.resources
            if r.physical_id in consumers and r.workspace
        }
        images = {r.image_id for r in self.resources if r.physical_id in consumers}
        images.add(str(image.id))
        return [
            w
            for w in self.workspaces
            if (
                str(w.base_image_instance_id) in images
                or str(w.pending_base_image_instance_id) in images
                or str(w.id) in physical
            )
            and w.status not in _GONE_WORKSPACE_STATES
        ]

    def observed_state(
        self, image: ImageInstance, observed: list[StorageResourceOut]
    ) -> str:
        """Report a version's physical state, or why it cannot be known."""
        if observed:
            return observed[0].state
        referenced = bool(image.runner_ref) and any(
            image.runner_ref in [r.physical_id, *r.aliases] for r in self.resources
        )
        if referenced or not (self.runtime and self.runtime.fresh):
            return "unknown"
        return "missing" if image.runner_ref else "not_published"

    def view(self, image: ImageInstance) -> StorageGenerationOut:
        """Present one image version with its facts and dependents."""
        line = ImageLineRepository.line_of(image)
        facts = self.line_facts(line)
        observed = [r for r in self.resources if r.image_id == str(image.id)]
        build = image.build_job
        dependents = self.dependents(image, self.consumers(observed))
        return StorageGenerationOut(
            id=str(image.id),
            name=image.name,
            owner_id=_optional_id(image.created_by_id),
            owner_label=owner_label(image.created_by),
            build_job_id=_optional_id(image.build_job_id),
            definition_id=_optional_id(image.origin_definition_id),
            definition_name=(
                image.origin_definition.name if image.origin_definition else None
            ),
            generation=image.generation,
            captured_image_id=_optional_id(image.captured_image_id),
            line_name=line.name,
            message=image.message,
            is_latest=facts.latest == image.id,
            retention=facts.labels.get(image.id),
            status=image.status,
            runner_ref=image.runner_ref,
            size_bytes=image.size_bytes,
            origin_type=image.origin_type,
            revision_id=_optional_id(image.revision_id),
            build_job__current_generation_id=(
                _optional_id(build.current_generation_id) if build else None
            ),
            is_current=_is_current(image),
            is_pending=bool(build and build.pending_generation_id == image.id),
            assignment_status=build.status if build else None,
            observed_state=self.observed_state(image, observed),
            size_source=(
                "observed allocated" if observed else "last recorded / unknown"
            ),
            dependencies=[
                _dependent_view(w, states=self.states, allocated=self.allocated)
                for w in dependents
            ],
        )


def image_names(generations: Iterable[StorageGenerationOut]) -> dict[str, str]:
    """Name every version, recipe and captured image by its line."""
    names: dict[str, str] = {}
    for image in generations:
        for identity in (image.id, image.definition_id, image.captured_image_id):
            if identity:
                names[identity] = image.line_name or image.name
    return names


class InventoryInspectionService:
    """Project persisted observations into a sanitized storage inspection."""

    @staticmethod
    def inspect(runner: Runner) -> StorageInspection:
        """Return the cached graph and latest diagnostics; never reconcile on GET."""
        now = timezone.now()
        data = InventoryRepository.load_inspection(runner)
        latest = data.latest
        runtimes = [_runtime_view(data, fresh=_is_fresh(runner, data, now))]
        generations = _GenerationViews(runtimes, data.workspaces)
        return StorageInspection(
            runner_id=str(runner.id),
            runner_online=runner.is_online,
            runtimes=runtimes,
            latest_snapshot_id=latest.id if latest else None,
            latest_complete=latest.complete if latest else False,
            workspace_owners={
                str(w.id): WorkspaceOwner(
                    owner_id=str(w.created_by_id),
                    owner_label=owner_label(w.created_by),
                )
                for w in data.workspaces
            },
            generations=[generations.view(image) for image in data.images],
            activity=ActivityRepository.records(runner),
        )
