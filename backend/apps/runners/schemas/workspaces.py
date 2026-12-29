"""Workspace REST schemas: workspaces, tasks, processes, terminal and desktop."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from ninja import Schema
from pydantic import ConfigDict, Field, field_validator, model_validator

from apps.licensing.models import WindowsActivationStatus, WindowsLicenseKind
from apps.plugins.schemas import PluginSettingOut
from apps.runners.domain.desktop import (
    DEFAULT_DESKTOP_HEIGHT,
    DEFAULT_DESKTOP_WIDTH,
    validate_desktop_dimension,
)
from apps.runners.enums import ProcessKind, ProcessStatus, TaskStatus, TaskType
from common.guest_os import GuestOs
from common.workspace_lifecycle import WorkspaceOperation, WorkspaceStatus
from common.workspace_sharing import WorkspaceAccess, WorkspaceSharing


class ImageVersionRefOut(Schema):
    """The image version a workspace is (or is being) based on."""

    id: uuid.UUID
    line_kind: Literal["captured", "definition"] | None = None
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

    kind: WindowsLicenseKind
    activation_status: WindowsActivationStatus
    activation_code: str = ""


class WorkspaceOut(Schema):
    """Response schema for a workspace."""

    id: uuid.UUID
    runner_id: uuid.UUID
    status: WorkspaceStatus
    active_operation: WorkspaceOperation | None = None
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
    #: How far the owner shares the workspace with the organization's members.
    sharing: WorkspaceSharing = WorkspaceSharing.PRIVATE
    #: What the requesting user may do in it; each level includes the ones before.
    access: WorkspaceAccess = WorkspaceAccess.OWNER
    #: The owner's display name (never an email).
    owner_label: str = ""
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
    windows_license: WorkspaceWindowsLicenseOut | None = None


class WorkspaceRecreateIn(Schema):
    """Recreate a workspace on its own version (reset) or the latest (update)."""

    image_id: uuid.UUID


class WorkspaceRecreateOut(Schema):
    """Response after a recreate was accepted."""

    workspace_id: uuid.UUID
    task_id: uuid.UUID
    active_operation: WorkspaceOperation | None = None


class WorkspaceCreateIn(Schema):
    """Request schema for creating a workspace."""

    name: str
    credential_ids: list[uuid.UUID] = []
    plugin_ids: list[uuid.UUID] = []
    runner_id: uuid.UUID | None = None
    qemu_vcpus: int | None = None
    qemu_memory_mb: int | None = None
    qemu_disk_size_gb: int | None = None
    desktop_width: int = DEFAULT_DESKTOP_WIDTH
    desktop_height: int = DEFAULT_DESKTOP_HEIGHT
    image_instance_id: uuid.UUID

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
    #: Only the owner shares a workspace.
    sharing: WorkspaceSharing | None = None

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
    active_operation: WorkspaceOperation | None = None
    intervention_required: bool = False
    lifecycle_diagnostic: str = ""
    credential_ids: list[uuid.UUID] = []
    plugin_ids: list[uuid.UUID] = []
    credentials_present: bool = False
    credential_sync_status: Literal["synced", "pending", "failed", "not_required"] = (
        "not_required"
    )
    credential_sync_detail: str | None = None
    qemu_vcpus: int
    qemu_memory_mb: int
    qemu_disk_size_gb: int
    desktop_width: int = DEFAULT_DESKTOP_WIDTH
    desktop_height: int = DEFAULT_DESKTOP_HEIGHT
    sharing: WorkspaceSharing = WorkspaceSharing.PRIVATE


class WorkspaceCreateOut(Schema):
    """Response schema after workspace creation is dispatched."""

    workspace_id: uuid.UUID
    task_id: uuid.UUID
    status: str
    plugin_ids: list[uuid.UUID] = []


class TaskOut(Schema):
    """Response schema for a task."""

    id: uuid.UUID
    runner_id: uuid.UUID
    workspace_id: uuid.UUID | None
    type: TaskType
    status: TaskStatus
    error: str
    created_at: datetime
    completed_at: datetime | None


class ProcessOut(Schema):
    """Response schema for a workspace background process."""

    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    command: str
    workdir: str
    pid: int | None = None
    log_path: str = ""
    status: ProcessStatus
    exit_code: int | None = None
    run_count: int = 0
    kind: ProcessKind = ProcessKind.PERSISTENT
    #: Web preview of a persistent process (``PREVIEW_DOMAIN``/``PREVIEW_PORTS``);
    #: opening it needs the owner's login.
    preview_url: str | None = None
    started_at: datetime
    ended_at: datetime | None = None
    updated_at: datetime


class TerminalStartIn(Schema):
    """Request schema for starting an interactive terminal."""

    cols: int = 80
    rows: int = 24
    client_id: str | None = Field(
        default=None,
        max_length=128,
        description=(
            "Socket.IO connection id of the client that receives the terminal "
            "at once. Without it every connection of the user that watches the "
            "workspace does."
        ),
    )


class TerminalStartOut(Schema):
    """Response schema after terminal start is dispatched."""

    task_id: uuid.UUID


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
    #: A user controls the desktop input; agents' desktop actions wait.
    user_control: bool = False
    #: This client's viewer is the one in control.
    own_control: bool = False


class DesktopViewerIn(Schema):
    """The authenticated user's viewer tab."""

    viewer_client_id: uuid.UUID


class DesktopControlOut(Schema):
    """Who controls the desktop input after taking it or giving it back."""

    user_control: bool
    own_control: bool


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


class WorkspacePluginSetupOut(Schema):
    """A plugin's setup in a workspace.

    ``current``: the state belongs to the plugin's current script, settings
    and image (otherwise it runs again). ``log`` is the tail of the output.
    """

    plugin_id: uuid.UUID
    plugin_name: str
    icon_url: str | None = None
    status: Literal["pending", "running", "ready", "failed"]
    current: bool = True
    log: str = ""
    exit_code: int | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class WorkspacePluginSettingsOut(Schema):
    """An enabled plugin's settings and their values in a workspace.

    ``values`` holds every setting (defaults where none was given);
    ``missing`` names required settings without a value -- the plugin
    waits for them.
    """

    plugin_id: uuid.UUID
    plugin_name: str
    settings: list[PluginSettingOut]
    values: dict[str, str]
    missing: list[str] = []


class WorkspacePluginSettingsIn(Schema):
    """The values of an enabled plugin's settings, by key (never secrets)."""

    values: dict[str, str]
