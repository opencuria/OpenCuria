"""Runner REST schemas: registration, settings, metrics, storage and activity."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from ninja import Schema


class RunnerOut(Schema):
    """Response schema for a runner."""

    id: uuid.UUID
    name: str
    status: str
    organization_id: uuid.UUID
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


class RunnerSystemMetricsOut(Schema):
    """Response schema for a runner system metrics snapshot."""

    runner_id: uuid.UUID
    timestamp: datetime
    cpu_usage_percent: float
    ram_used_bytes: int
    ram_total_bytes: int
    disk_used_bytes: int
    disk_total_bytes: int
    vm_metrics: dict[str, Any] | None = None


class RunnerCreateIn(Schema):
    """Request schema for registering a new runner."""

    name: str = ""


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


class StorageWorkspaceOut(Schema):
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


class StorageRuntimeOut(Schema):
    fresh: bool
    snapshot_id: int | None
    epoch: str | None
    sequence: int | None
    collected_at: datetime | None
    received_at: datetime | None
    filesystems: list[dict[str, Any]]
    resources: list[StorageResourceOut]
    diagnostics: dict[str, Any] | None


class StorageGenerationOut(Schema):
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
    retention: str | None = None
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


class RunnerStorageOut(Schema):
    runner_id: str
    runner_online: bool
    latest_snapshot_id: int | None
    latest_complete: bool
    runtimes: list[StorageRuntimeOut]
    generations: list[StorageGenerationOut]
    capture_requests: list[dict[str, Any]]
    operations: list[dict[str, Any]]
    activities: list[RunnerActivityOut] = []
