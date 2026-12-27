"""Runner REST schemas: registration, settings, metrics, storage and activity."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from ninja import Schema
from typing_extensions import TypedDict

from apps.runners.enums import RunnerStatus

from .images import ImageVersionRetention


class RunnerSelfUpdateOut(Schema):
    """The update of a runner to the version of this backend."""

    #: The version to install; null: the runner has nothing to update.
    available: str | None
    #: How the last update goes or ended; empty before the first. ``waiting``:
    #: for running image builds and captures.
    state: Literal["", "waiting", "preparing", "switching", "done", "failed"]
    #: The version the last update installs or installed.
    target: str | None
    #: Why the last update failed.
    reason: str | None
    #: The runner is of an earlier major version, or older than 1.0.
    too_old: bool
    #: Whether ``POST /runners/{id}/update/`` would begin an update now. An
    #: online runner that cannot is updated on its host.
    can_update: bool
    #: Whether the runner updates by itself whenever the backend is newer.
    auto_update: bool


class RunnerOut(Schema):
    """Response schema for a runner."""

    id: uuid.UUID
    name: str
    status: RunnerStatus
    #: The owning organization; ``None`` for an instance runner, which serves
    #: every organization and which only instance admins manage.
    organization_id: uuid.UUID | None
    #: The version it runs; null before 1.0 and until it first connected.
    version: str | None
    #: Only for those who manage the runner, null for everybody else.
    update: RunnerSelfUpdateOut | None
    connected_at: datetime | None
    disconnected_at: datetime | None
    qemu_min_vcpus: int
    qemu_max_vcpus: int
    qemu_default_vcpus: int
    qemu_min_memory_mb: int
    qemu_max_memory_mb: int
    qemu_default_memory_mb: int
    qemu_min_disk_size_gb: int
    qemu_max_disk_size_gb: int
    qemu_default_disk_size_gb: int
    qemu_max_active_vcpus: int | None
    qemu_max_active_memory_mb: int | None
    qemu_max_active_disk_size_gb: int | None
    created_at: datetime
    updated_at: datetime


class VmMetricsOut(TypedDict, total=False):
    """Host-observed counters of one workspace VM; each counter may be missing."""

    cpu_usage_percent: float
    ram_used_bytes: int
    ram_total_bytes: int
    disk_used_bytes: int
    disk_total_bytes: int
    guest_disk_used_bytes: int
    guest_disk_free_bytes: int
    guest_disk_total_bytes: int


class RunnerSystemMetricsOut(Schema):
    """Response schema for a runner system metrics snapshot."""

    runner_id: uuid.UUID
    timestamp: datetime
    cpu_usage_percent: float
    ram_used_bytes: int
    ram_total_bytes: int
    disk_used_bytes: int
    disk_total_bytes: int
    #: Per-workspace VM usage keyed by workspace id, as the runner reports it.
    vm_metrics: dict[str, VmMetricsOut] | None = None


class RunnerCreateIn(Schema):
    """Request schema for registering a new runner."""

    name: str = ""
    #: Register an instance runner serving every organization (instance admins).
    instance: bool = False


class RunnerCreateOut(Schema):
    """Response schema for runner creation — includes the plaintext API token."""

    id: uuid.UUID
    name: str
    api_token: str
    #: ``install.sh --version`` that matches this control plane; empty if unknown.
    control_plane_version: str


class RunnerUpdateIn(Schema):
    """Request schema for updating runner QEMU resource limits/defaults."""

    qemu_min_vcpus: int | None = None
    qemu_max_vcpus: int | None = None
    qemu_default_vcpus: int | None = None
    qemu_min_memory_mb: int | None = None
    qemu_max_memory_mb: int | None = None
    qemu_default_memory_mb: int | None = None
    qemu_min_disk_size_gb: int | None = None
    qemu_max_disk_size_gb: int | None = None
    qemu_default_disk_size_gb: int | None = None
    qemu_max_active_vcpus: int | None = None
    qemu_max_active_memory_mb: int | None = None
    qemu_max_active_disk_size_gb: int | None = None
    #: Let the runner update by itself whenever the backend is newer.
    auto_update: bool | None = None
    #: Hand the runner to the instance (true) or to the active organization
    #: (false); instance admins only.
    instance: bool | None = None


class StorageWorkspaceOut(Schema):
    """A workspace a storage resource belongs to, as its owner may see it."""

    id: str
    name: str
    owner_id: str
    owner_label: str
    status: str
    last_activity_at: datetime
    base_image_instance_id: str
    observed_state: str | None = None
    pending_base_image_instance_id: str | None = None
    allocated_bytes: int | None = None


class StorageResourceOut(Schema):
    """One physical storage resource a runner scan observed."""

    physical_id: str
    kind: str
    managed: bool
    state: str
    allocated_bytes: int | None
    logical_bytes: int | None
    virtual_bytes: int | None
    shared_bytes: int | None
    reclaimable_bytes: int | None
    aliases: list[str]
    dependencies: list[str]
    image_id: str | None
    workspace: StorageWorkspaceOut | None
    provenance: str
    filesystem_id: str | None
    file_identity: str | None


class StorageFilesystemOut(Schema):
    """Capacity of one filesystem holding runner storage, as last scanned."""

    filesystem_id: str | None = None
    path: str
    capacity_bytes: int
    used_bytes: int
    available_bytes: int


class StorageDiagnosticsOut(Schema):
    """Completeness of the latest inventory scan of one runtime."""

    complete: bool
    errors: list[str]
    collected_at: datetime
    foreign_resource_count: int


class StorageRuntimeOut(Schema):
    """The latest scan of one runner runtime with its resources."""

    fresh: bool
    snapshot_id: int | None
    epoch: str | None
    sequence: int | None
    collected_at: datetime | None
    received_at: datetime | None
    filesystems: list[StorageFilesystemOut]
    resources: list[StorageResourceOut]
    diagnostics: StorageDiagnosticsOut | None


class StorageGenerationOut(Schema):
    """One image generation on a runner and the workspaces depending on it."""

    id: str
    name: str
    owner_id: str | None
    owner_label: str
    build_job_id: str | None
    definition_id: str | None
    definition_name: str | None
    generation: int | None
    captured_image_id: str | None = None
    line_name: str | None = None
    message: str = ""
    is_latest: bool = False
    retention: ImageVersionRetention | None = None
    status: str
    runner_ref: str
    size_bytes: int | None
    origin_type: str
    revision_id: str | None
    build_job__current_generation_id: str | None
    is_current: bool
    is_pending: bool
    assignment_status: str | None
    observed_state: str
    size_source: str
    dependencies: list[StorageWorkspaceOut]


class RunnerActivityOut(Schema):
    """One user-visible workflow, with execution children grouped beneath it."""

    id: str
    kind: Literal["operation", "capture", "recreate", "deletion"]
    title: str
    target_name: str
    state: Literal["attention", "active", "history"]
    outcome: str
    summary: str
    diagnostic: str
    operation_ids: list[str]
    created_at: datetime


class StorageOperationOut(Schema):
    """An unfinished lifecycle command on the runner (no command inputs)."""

    task_id: uuid.UUID
    task__type: str
    task__status: str
    task__error: str
    task__workspace_id: uuid.UUID | None
    #: Only set for the viewer's own workspaces.
    task__workspace__name: str | None
    task__workspace__current_task_id: uuid.UUID | None
    phase: str
    target: str
    heartbeat_at: datetime | None
    deadline_at: datetime
    deliveries: int
    created_at: datetime


class StorageCaptureRequestOut(Schema):
    """A workspace capture in progress or waiting on the runner."""

    id: uuid.UUID
    workspace_id: uuid.UUID
    image_id: uuid.UUID
    image__name: str
    phase: str
    child_id: uuid.UUID | None
    image__creating_task_id: uuid.UUID | None
    prior_running: bool
    resume_suppressed: bool
    diagnostic: str
    created_at: datetime


class RunnerStorageOut(Schema):
    """A runner's storage graph: runtimes, image generations and freshness."""

    runner_id: str
    runner_online: bool
    latest_snapshot_id: int | None
    latest_complete: bool
    runtimes: list[StorageRuntimeOut]
    generations: list[StorageGenerationOut]
    capture_requests: list[StorageCaptureRequestOut]
    operations: list[StorageOperationOut]
    activities: list[RunnerActivityOut] = []


class StorageRefreshOut(Schema):
    """Acknowledgement that a full inventory scan was requested."""

    requested: bool
    runner_id: str
    requested_at: datetime


class OperationSummaryOut(Schema):
    """A lifecycle operation, its runner journal evidence and the next steps."""

    operation_id: str
    task_type: str
    status: str
    phase: str
    runner_id: str
    target: str
    attempt: int
    diagnostic: str
    intervention_required: bool
    #: The runner journal's own report (runner protocol), or an offline note.
    evidence: dict[str, Any]
    permitted_actions: list[Literal["reconcile", "retry", "acknowledge_interrupted"]]
    review_message: str


class OperationReconciledOut(Schema):
    """The operation took the journal's exact terminal outcome."""

    operation_id: str
    reconciled: Literal[True]


class OperationRetriedOut(Schema):
    """A new attempt of the operation was queued."""

    operation_id: str
    previous_operation_id: str


class OperationReleasedOut(Schema):
    """The operation was released; its resources were kept."""

    operation_id: str
    released: Literal[True]
    resources_preserved: Literal[True]
