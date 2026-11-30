"""
Pydantic schemas for the runners REST API.

Separated into input (In) and output (Out) schemas for clarity.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, Literal

from ninja import Schema
from pydantic import ConfigDict, Field, field_validator, model_validator

from .desktop import (
    DEFAULT_DESKTOP_HEIGHT,
    DEFAULT_DESKTOP_WIDTH,
    validate_desktop_dimension,
)
from .git_validation import (
    validate_branch,
    validate_git_args,
    validate_repo_path,
)
from .provisioning import validate_repository_urls

#: Operating system of an image and the workspaces started from it.
GuestOs = Literal["linux", "windows"]

# ---------------------------------------------------------------------------
# Runner schemas
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Workspace schemas
# ---------------------------------------------------------------------------


class ImageVersionRefOut(Schema):
    """The image version a workspace is (or is being) based on."""

    id: uuid.UUID
    line_kind: str | None = None
    line_id: uuid.UUID | None = None
    name: str
    version: int | None = None
    message: str = ""
    status: str
    latest_id: uuid.UUID | None = None
    latest_version: int | None = None
    update_available: bool = False


class WorkspaceDiskUsageOut(Schema):
    """Last observed filesystem usage inside a workspace."""

    used_bytes: int
    free_bytes: int
    total_bytes: int
    observed_at: datetime


class WorkspaceWindowsLicenseOut(Schema):
    """License state of a Windows workspace, shown to its owner."""

    kind: str
    activation_status: str
    activation_code: str = ""


class WorkspaceOut(Schema):
    """Response schema for a workspace."""

    id: uuid.UUID
    runner_id: uuid.UUID
    status: str
    active_operation: str | None = None
    intervention_required: bool = False
    lifecycle_diagnostic: str = ""
    name: str
    qemu_vcpus: int
    qemu_memory_mb: int
    qemu_disk_size_gb: int
    disk_usage: WorkspaceDiskUsageOut | None = None
    desktop_width: int = DEFAULT_DESKTOP_WIDTH
    desktop_height: int = DEFAULT_DESKTOP_HEIGHT
    created_by_id: int
    last_activity_at: datetime
    auto_stop_timeout_minutes: int | None = None
    auto_stop_at: datetime | None = None
    delete_requested_at: datetime | None = None
    delete_started_at: datetime | None = None
    delete_confirmed_at: datetime | None = None
    delete_last_error: str = ""
    delete_attempt_count: int = 0
    created_at: datetime
    updated_at: datetime
    has_active_session: bool = False
    runner_online: bool = False
    credential_ids: list[uuid.UUID] = []
    plugin_ids: list[uuid.UUID] = []
    credentials_present: bool = False
    base_image_name: str | None = None
    base_image: ImageVersionRefOut | None = None
    pending_base_image: ImageVersionRefOut | None = None
    guest_os: GuestOs = "linux"
    repos: list[str] = []
    windows_license: WorkspaceWindowsLicenseOut | None = None


class WorkspaceRecreateIn(Schema):
    """Recreate a workspace on its own version (reset) or the latest (update)."""

    image_id: uuid.UUID


class WorkspaceRecreateOut(Schema):
    """Response after a recreate was accepted."""

    workspace_id: uuid.UUID
    task_id: uuid.UUID
    active_operation: str | None = None


class WorkspaceCreateIn(Schema):
    """Request schema for creating a workspace."""

    name: str
    repos: list[str] = []
    credential_ids: list[uuid.UUID] = []
    plugin_ids: list[uuid.UUID] = []
    runner_id: uuid.UUID | None = None
    qemu_vcpus: int | None = None
    qemu_memory_mb: int | None = None
    qemu_disk_size_gb: int | None = None
    desktop_width: int = DEFAULT_DESKTOP_WIDTH
    desktop_height: int = DEFAULT_DESKTOP_HEIGHT
    image_artifact_id: uuid.UUID

    @field_validator("repos")
    @classmethod
    def _validate_repos(cls, value: list[str]) -> list[str]:
        return validate_repository_urls(value)

    @field_validator("desktop_width")
    @classmethod
    def _validate_desktop_width(cls, value: int) -> int:
        return validate_desktop_dimension(value, kind="width")

    @field_validator("desktop_height")
    @classmethod
    def _validate_desktop_height(cls, value: int) -> int:
        return validate_desktop_dimension(value, kind="height")


class WorkspaceUpdateIn(Schema):
    """Request schema for updating workspace metadata."""

    name: str | None = None
    credential_ids: list[uuid.UUID] | None = None
    plugin_ids: list[uuid.UUID] | None = None
    qemu_vcpus: int | None = None
    qemu_memory_mb: int | None = None
    qemu_disk_size_gb: int | None = None
    desktop_width: int | None = None
    desktop_height: int | None = None

    @field_validator("desktop_width")
    @classmethod
    def _validate_desktop_width(cls, value: int | None) -> int | None:
        if value is None:
            return value
        return validate_desktop_dimension(value, kind="width")

    @field_validator("desktop_height")
    @classmethod
    def _validate_desktop_height(cls, value: int | None) -> int | None:
        if value is None:
            return value
        return validate_desktop_dimension(value, kind="height")


class WorkspaceUpdateOut(Schema):
    """Response schema for workspace metadata updates."""

    id: uuid.UUID
    name: str
    updated_at: datetime
    active_operation: str | None = None
    intervention_required: bool = False
    lifecycle_diagnostic: str = ""
    credential_ids: list[uuid.UUID] = []
    plugin_ids: list[uuid.UUID] = []
    credentials_present: bool = False
    credential_sync_status: str = "not_required"
    credential_sync_detail: str | None = None
    qemu_vcpus: int
    qemu_memory_mb: int
    qemu_disk_size_gb: int
    desktop_width: int = DEFAULT_DESKTOP_WIDTH
    desktop_height: int = DEFAULT_DESKTOP_HEIGHT


class WorkspaceCreateOut(Schema):
    """Response schema after workspace creation is dispatched."""

    workspace_id: uuid.UUID
    task_id: uuid.UUID
    status: str
    plugin_ids: list[uuid.UUID] = []


# ---------------------------------------------------------------------------
# Task schemas
# ---------------------------------------------------------------------------


class TaskOut(Schema):
    """Response schema for a task."""

    id: uuid.UUID
    runner_id: uuid.UUID
    workspace_id: uuid.UUID | None
    type: str
    status: str
    error: str
    created_at: datetime
    completed_at: datetime | None


# ---------------------------------------------------------------------------
# Terminal schemas
# ---------------------------------------------------------------------------


class TerminalStartIn(Schema):
    """Request schema for starting an interactive terminal."""

    cols: int = 80
    rows: int = 24
    client_id: str | None = Field(
        default=None,
        max_length=128,
        description=(
            "Socket.IO connection id of the client that uses the terminal. "
            "The terminal closes when that connection ends."
        ),
    )


class TerminalStartOut(Schema):
    """Response schema after terminal start is dispatched."""

    task_id: uuid.UUID


# ---------------------------------------------------------------------------
# Desktop session schemas
# ---------------------------------------------------------------------------


class DesktopViewerIntentIn(Schema):
    """A tab-local viewer intent, scoped to the authenticated user."""

    viewer_client_id: uuid.UUID
    intent_revision: int = Field(gt=0, strict=True)


class DesktopRenewOut(Schema):
    """Own renewable viewer intent only."""

    viewer_lease_state: str
    revision: int | None = None
    epoch: str | None = None


class DesktopTicketOut(Schema):
    """Single-use ticket for opening the desktop viewer (``?ticket=``)."""

    ticket: str
    expires_in: int


class DesktopStartOut(Schema):
    """Response schema after desktop start is dispatched."""

    task_id: uuid.UUID


class DesktopStopOut(Schema):
    """Response schema after desktop stop is dispatched."""

    task_id: uuid.UUID


class DesktopStatusOut(Schema):
    """Response schema for desktop session status check."""

    active: bool
    proxy_url: str | None = None
    viewer_held: bool = False
    computer_use_active: bool = False
    mcp_active: bool = False
    holder_count: int = 0
    viewer_lease_state: str = "unknown"
    revision: int | None = None
    epoch: str | None = None


class DesktopTakeControlOut(Schema):
    """Response schema after taking control of the desktop from computer-use."""

    aborted_session_ids: list[uuid.UUID]


class DesktopClipboardWriteIn(Schema):
    """Request schema for writing plain text into the VM clipboard."""

    text: str


class DesktopClipboardReadIn(Schema):
    """Optional request options for reading or copying desktop text."""

    model_config = ConfigDict(extra="forbid")

    copy_selection: bool = Field(default=False, strict=True)
    shift: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def _shift_requires_selection(self) -> DesktopClipboardReadIn:
        if self.shift and not self.copy_selection:
            raise ValueError("shift requires copy_selection")
        return self


class DesktopClipboardReadOut(Schema):
    """Response schema for reading plain text from the VM clipboard."""

    text: str


# ---------------------------------------------------------------------------
# Background process schemas
# ---------------------------------------------------------------------------


class ProcessOut(Schema):
    """Response schema for a workspace background process."""

    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    command: str
    workdir: str
    pid: int | None = None
    log_path: str = ""
    status: str
    exit_code: int | None = None
    run_count: int = 0
    kind: str = "persistent"
    started_at: datetime
    ended_at: datetime | None = None
    updated_at: datetime


# ---------------------------------------------------------------------------
# Image schemas
# ---------------------------------------------------------------------------


class ImageMinimumsOut(Schema):
    """Smallest workspace resources an image supports (its guest OS and disk)."""

    vcpus: int = 1
    memory_mb: int = 1
    disk_size_gb: int = 1


class ImageArtifactOut(Schema):
    """Response schema for a concrete image artifact (one image version).

    ``workspace_count`` is the only usage fact: which workspaces use a
    version, and their names, stay private to the workspace owners.
    """

    id: uuid.UUID
    source_workspace_id: uuid.UUID | None = None
    runner_artifact_id: str
    name: str
    size_bytes: int | None
    status: str
    artifact_kind: str = "captured"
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
    retention: str | None = None
    workspace_count: int = 0
    guest_os: GuestOs = "linux"
    minimums: ImageMinimumsOut = ImageMinimumsOut()


class ImageArtifactCreateIn(Schema):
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
    versions: list[ImageArtifactOut] = []


class CapturedImageUpdateIn(Schema):
    """Rename a captured image."""

    name: str


class ImageArtifactCreateOut(Schema):
    """Response schema after artifact creation is dispatched."""

    task_id: uuid.UUID
    workspace_id: uuid.UUID


class WorkspaceFromImageArtifactIn(Schema):
    """Request schema for creating a workspace from an image artifact."""

    name: str = ""
    credential_ids: list[uuid.UUID] = []
    plugin_ids: list[uuid.UUID] = []


class WorkspaceFromImageArtifactOut(Schema):
    """Response schema after workspace creation from artifact is dispatched."""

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
    image_artifact_id: uuid.UUID | None = None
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
    image_artifact_id: uuid.UUID | None = None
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
    versions: list[ImageArtifactOut] = []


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


# ---------------------------------------------------------------------------
# Git schemas (productive git integration, whitelisted RPC)
# ---------------------------------------------------------------------------

#: Git mutations accepted by POST /git/operation/; reads have GET endpoints.
GitOperation = Literal[
    "stage_patch",
    "unstage_patch",
    "discard_patch",
    "stage",
    "unstage",
    "discard",
    "commit",
    "fetch",
    "pull",
    "push",
    "sync",
    "checkout_branch",
    "checkout_commit",
    "checkout_remote_branch",
    "create_branch",
    "rename_branch",
    "delete_branch",
    "merge_into_current",
    "merge_current_into",
    "merge_abort",
    "stash_apply",
    "stash_pop",
    "stash_drop",
    "stash_branch",
]

class GitRepoQuery(Schema):
    """Validated repository path shared by Git reads and mutations."""

    model_config = ConfigDict(extra="forbid")

    repo_path: str = Field(..., max_length=512)

    @field_validator("repo_path")
    @classmethod
    def _check_repo_path(cls, value: str) -> str:
        return validate_repo_path(value)


#: Largest editor document in UTF-8 bytes; the runner enforces the same limit.
EDITOR_MAX_BYTES = 5 * 1024 * 1024
#: Largest JSON-escaped editor document, so the relayed save fits one
#: Socket.IO frame (``common.realtime.SOCKETIO_MAX_FRAME_BYTES``).
EDITOR_MAX_ENCODED_BYTES = 12 * 1024 * 1024


class EditorFileWriteIn(Schema):
    """Complete text and the revision the editor originally read."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, max_length=4096)
    content: str = Field(..., max_length=EDITOR_MAX_BYTES)
    expected_revision: str = Field(..., min_length=7, max_length=64)

    @field_validator("content")
    @classmethod
    def _check_content_size(cls, value: str) -> str:
        if len(value.encode("utf-8", errors="surrogatepass")) > EDITOR_MAX_BYTES:
            raise ValueError("File content exceeds 5 MiB")
        if len(json.dumps(value)) > EDITOR_MAX_ENCODED_BYTES:
            raise ValueError("File content is too large to save")
        return value


class GitHistoryQuery(GitRepoQuery):
    """Query params for GET /git/history (paged per-repo commit history)."""

    history_limit: int = Field(default=50, ge=1, le=500)
    history_skip: int = Field(default=0, ge=0)
    branch: str | None = Field(default=None, max_length=255)

    @field_validator("branch")
    @classmethod
    def _check_branch(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_branch(value)


class GitOperationIn(GitRepoQuery):
    """Typed Git mutation request for POST /git/operation/.

    ``operation`` is a strict whitelist literal; all other fields are
    explicit and individually length-capped. Unknown keys are rejected
    (``extra='forbid'``). In particular there is no ``args`` dict and no
    ``env`` field. Commit identity (``author_*``) is never accepted from
    the client; the service injects it from ``request.user``. The webapp
    sends a plain ``message`` (no ``message_b64`` public API).
    """

    operation: GitOperation
    path: str | None = Field(default=None, max_length=1024)
    patch: str | None = Field(default=None, max_length=200 * 1024)
    expected_index_revision: str | None = Field(default=None, max_length=64)
    expected_worktree_revision: str | None = Field(default=None, max_length=64)
    expected_head_revision: str | None = Field(default=None, max_length=64)
    old_path: str | None = Field(default=None, max_length=1024)
    paths: list[str] | None = Field(default=None, max_length=256)
    message: str | None = Field(default=None, max_length=10000)
    branch: str | None = Field(default=None, max_length=255)
    commit: str | None = Field(default=None, max_length=64)
    target: str | None = Field(default=None, max_length=255)
    new_branch: str | None = Field(default=None, max_length=255)
    old_branch: str | None = Field(default=None, max_length=255)
    start_point: str | None = Field(default=None, max_length=255)
    remote: str | None = Field(default=None, max_length=255)
    remote_ref: str | None = Field(default=None, max_length=255)
    local_name: str | None = Field(default=None, max_length=255)
    checkout: bool | None = None
    set_upstream: bool | None = None
    stash: str | None = Field(default=None, max_length=32)

    @model_validator(mode="after")
    def _check_operation_fields(self) -> GitOperationIn:
        """Apply the same operation rules as internal runner dispatch."""
        args = self.model_dump(
            exclude={"operation", "repo_path"}, exclude_unset=True, exclude_none=True
        )
        for key, value in validate_git_args(self.operation, args).items():
            setattr(self, key, value)
        return self
