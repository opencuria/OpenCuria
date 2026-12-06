"""Image REST schemas: instances, captured images, definitions and runner builds."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from ninja import Schema
from pydantic import ConfigDict, Field

from common.guest_os import GuestOs

#: How long an image version is kept (``services.image_retention``).
ImageVersionRetention = Literal["latest", "kept", "expires_when_unused"]
#: What a deletion request removes (``services.deletion``).
DeletionTargetType = Literal["image", "assignment", "definition", "captured_image"]


class ImageMinimumsOut(Schema):
    """Smallest workspace resources an image supports (its guest OS and disk)."""

    vcpus: int = 1
    memory_mb: int = 1
    disk_size_gb: int = 1


class ImageInstanceOut(Schema):
    """Response schema for a concrete image instance (one image version).

    ``workspace_count`` is the only usage fact: which workspaces use a
    version, and their names, stay private to the workspace owners.
    """

    id: uuid.UUID
    source_workspace_id: uuid.UUID | None = None
    runner_ref: str
    name: str
    size_bytes: int | None
    status: str
    kind: Literal["built", "captured"] = "captured"
    revision_id: uuid.UUID | None = None
    generation: int | None = None
    is_current: bool = False
    build_job_id: uuid.UUID | None = None
    source_definition_name: str | None = None
    source_runner_id: uuid.UUID | None = None
    is_deactivated: bool = False
    source_runner_online: bool = False
    delete_requested_at: datetime | None = None
    delete_confirmed_at: datetime | None = None
    delete_last_error: str = ""
    created_at: datetime
    created_by_id: int | None = None
    captured_image_id: uuid.UUID | None = None
    version: int | None = None
    message: str = ""
    is_latest: bool = False
    retention: ImageVersionRetention | None = None
    workspace_count: int = 0
    guest_os: GuestOs = "linux"
    minimums: ImageMinimumsOut = ImageMinimumsOut()


class ImageInstanceCreateIn(Schema):
    """Capture a workspace as a new image or as the next version of one."""

    name: str = ""
    captured_image_id: uuid.UUID | None = None
    message: str = Field(default="", max_length=500)


class CapturedImageOut(Schema):
    """A versioned captured image (line) with all of its versions."""

    id: uuid.UUID
    name: str
    status: str
    runner_id: uuid.UUID
    runner_online: bool = False
    created_by_id: int | None = None
    created_at: datetime
    latest_id: uuid.UUID | None = None
    latest_version: int | None = None
    total_size_bytes: int = 0
    workspace_count: int = 0
    guest_os: GuestOs = "linux"
    minimums: ImageMinimumsOut = ImageMinimumsOut()
    versions: list[ImageInstanceOut] = []


class CapturedImageUpdateIn(Schema):
    """Rename a captured image."""

    name: str


class ImageInstanceCreateOut(Schema):
    """Response schema after an image capture is dispatched."""

    task_id: uuid.UUID
    workspace_id: uuid.UUID


class WorkspaceFromImageInstanceIn(Schema):
    """Request schema for creating a workspace from an image instance."""

    name: str = ""
    credential_ids: list[uuid.UUID] = []
    plugin_ids: list[uuid.UUID] = []


class WorkspaceFromImageInstanceOut(Schema):
    """Response schema after workspace creation from an image is dispatched."""

    workspace_id: uuid.UUID
    task_id: uuid.UUID
    status: str
    plugin_ids: list[uuid.UUID] = []


class ImageDefinitionBuildSummaryOut(Schema):
    """Per-runner build counts shown on collapsed image definition cards."""

    active: int = 0
    building: int = 0
    failed: int = 0
    inactive: int = 0
    removing: int = 0


class ImageBuildJobOut(Schema):
    """Response schema for runner-specific image build status.

    Includes the full ``build_log`` — used only for single-object create /
    update responses. List responses use :class:`ImageBuildJobListOut`,
    which carries ``build_log_size`` instead and keeps the 3s frontend
    polling cheap.
    """

    id: uuid.UUID
    image_definition_id: uuid.UUID
    runner_id: uuid.UUID
    image_instance_id: uuid.UUID | None = None
    current_generation_id: uuid.UUID | None = None
    pending_generation_id: uuid.UUID | None = None
    status: str
    build_log: str
    build_task_id: uuid.UUID | None = None
    built_at: datetime | None = None
    deactivated_at: datetime | None = None
    delete_requested_at: datetime | None = None
    delete_confirmed_at: datetime | None = None
    delete_last_error: str = ""
    created_at: datetime
    updated_at: datetime


class ImageBuildJobListOut(Schema):
    """Lightweight list schema for runner image builds (polling-safe).

    Same fields as :class:`ImageBuildJobOut` except the full ``build_log``
    is replaced by ``build_log_size`` (characters). The log itself is
    fetched on demand via ``GET .../runner-builds/{runner_id}/log/``.
    """

    id: uuid.UUID
    image_definition_id: uuid.UUID
    runner_id: uuid.UUID
    image_instance_id: uuid.UUID | None = None
    current_generation_id: uuid.UUID | None = None
    pending_generation_id: uuid.UUID | None = None
    status: str
    build_log_size: int = 0
    build_task_id: uuid.UUID | None = None
    built_at: datetime | None = None
    deactivated_at: datetime | None = None
    delete_requested_at: datetime | None = None
    delete_confirmed_at: datetime | None = None
    delete_last_error: str = ""
    created_at: datetime
    updated_at: datetime
    versions: list[ImageInstanceOut] = []


class ImageBuildJobCreateIn(Schema):
    """Assign runner + trigger build for an image definition."""

    runner_id: uuid.UUID
    activate: bool = True
    message: str = Field(default="", max_length=500)


class ImageBuildJobUpdateIn(Schema):
    """Update runner build lifecycle state via actions."""

    action: str  # deactivate | activate | rebuild
    message: str = Field(default="", max_length=500)


class ImageDefinitionOut(Schema):
    """Response schema for image definitions."""

    id: uuid.UUID
    organization_id: uuid.UUID | None = None
    created_by_id: int | None = None
    name: str
    description: str
    is_standard: bool = False
    base_distro: str
    guest_os: GuestOs = "linux"
    minimums: ImageMinimumsOut = ImageMinimumsOut()
    packages: list[str] = []
    env_vars: dict[str, str] = {}
    custom_init_script: str = ""
    is_active: bool
    status: str = "active"
    runner_build_summary: ImageDefinitionBuildSummaryOut = (
        ImageDefinitionBuildSummaryOut()
    )
    delete_requested_at: datetime | None = None
    delete_started_at: datetime | None = None
    delete_confirmed_at: datetime | None = None
    delete_last_error: str = ""
    delete_attempt_count: int = 0
    created_at: datetime
    updated_at: datetime


class ImageDefinitionCreateIn(Schema):
    """Create schema for image definitions."""

    name: str
    description: str = ""
    base_distro: str = "ubuntu:22.04"
    packages: list[str] = []
    env_vars: dict[str, str] = {}
    custom_init_script: str = ""
    is_active: bool = True


class ImageDefinitionUpdateIn(Schema):
    """Partial update schema for image definitions."""

    name: str | None = None
    description: str | None = None
    base_distro: str | None = None
    packages: list[str] | None = None
    env_vars: dict[str, str] | None = None
    custom_init_script: str | None = None
    is_active: bool | None = None


class ImageDefinitionDuplicateIn(Schema):
    """Request schema for duplicating an image definition into the org."""

    name: str | None = None


class ImageDeletionIn(Schema):
    """Preview or request the deletion of an image and its dependents."""

    target_type: str
    target_id: uuid.UUID
    mode: str = "deferred"
    fingerprint: str = ""


class DeletionImageOut(Schema):
    """An image a deletion removes."""

    id: str
    runner_id: str
    owner_id: str | None
    owner_label: str
    name: str


class DeletionWorkspaceOut(Schema):
    """A workspace a forced deletion removes; only its owner sees the name."""

    id: str
    runner_id: str
    owner_id: str | None
    owner_label: str
    name: str


class DeletionResourceOut(Schema):
    """A runner storage resource a deletion removes."""

    key: str
    image_id: str | None
    workspace_id: str | None
    kind: str
    managed: bool
    aliases: list[str]


class DeletionSnapshotOut(Schema):
    """The inventory snapshot of a runner the graph was computed from."""

    runner_id: str
    snapshot_id: int


class DeletionCountsOut(Schema):
    """How many images and workspaces a deletion removes."""

    images: int
    workspaces: int


class DeletionGraphOut(Schema):
    """Everything a forced deletion would remove, and what blocks it.

    ``edges`` are resource dependencies and ``pins`` workspace-to-image
    pins, both as key pairs; ``fingerprint`` approves exactly this graph.
    """

    roots: list[str]
    images: list[DeletionImageOut]
    workspaces: list[DeletionWorkspaceOut]
    resources: list[DeletionResourceOut]
    edges: list[tuple[str, str]]
    pins: list[tuple[str, str]]
    blockers: list[str]
    snapshots: list[DeletionSnapshotOut]
    counts: DeletionCountsOut
    fingerprint: str


class DeletionApprovalOut(DeletionGraphOut):
    """The approved graph of a request; retries add their bookkeeping keys."""

    model_config = ConfigDict(extra="allow")


class DeletionRequestOut(Schema):
    """A persisted deletion request and the graph it was approved with."""

    id: str
    target_type: DeletionTargetType
    target_id: str
    mode: Literal["deferred", "force"]
    phase: str
    diagnostic: str
    fingerprint: str
    can_cancel: bool
    released_at: datetime | None
    created_at: datetime
    updated_at: datetime
    #: Task id per removed resource key.
    children: dict[str, str]
    approval: DeletionApprovalOut


class RunnerBuildLogOut(Schema):
    """The build log of an image definition on one runner."""

    build_log: str
