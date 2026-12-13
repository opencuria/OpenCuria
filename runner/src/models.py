"""Lightweight dataclasses for in-memory workspace state.

Physical workspace state is derived from libvirt and cached through these
dataclasses. Durable operation outcomes, delivery fences and credential
checkpoints are stored separately in the runner's SQLite journal.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from typing_extensions import NotRequired, TypedDict


@dataclass
class WorkspaceInfo:
    """In-memory representation of a workspace managed by this runner.

    Populated from runtime metadata on startup and updated
    as workspace lifecycle events occur.
    """

    workspace_id: uuid.UUID
    instance_id: str
    status: str  # "running", "exited", "creating", etc.
    credentials_present: bool | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class DesktopSession:
    """In-memory representation of an active KasmVNC desktop session.

    The Xvnc process is shared. Independent leases decide whether it
    stays up: viewer, computer-use, and MCP owners are projected from the
    durable lease store. The process stops only when no holders remain.

    ``generation`` identifies the Xvnc process incarnation: it is 0 for
    unknown/recovered sessions and increments on every fresh Xvnc
    start. Callers compare it by identity to detect stale restarts
    (recovery/cold start) versus idempotent reuse of the same process.
    """

    workspace_id: uuid.UUID
    instance_id: str
    display: str = ":1"
    port: int = 6901
    viewer_held: bool = False
    computeruse_run_ids: set[str] = field(default_factory=set[str])
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    generation: int = 0
    mcp_active: bool = False
    holder_count: int = 0


class CredentialFile(TypedDict):
    """A credential file to persist in the workspace (``~`` paths allowed)."""

    target_path: str
    mode: NotRequired[int]
    content: NotRequired[str]


@dataclass(frozen=True)
class WorkspaceCredentials:
    """Credential material persisted in a workspace until a controlled stop."""

    # Secret material: never part of a repr (a log line or an f-string).
    env_vars: dict[str, str] = field(default_factory=dict[str, str], repr=False)
    files: list[CredentialFile] = field(
        default_factory=list[CredentialFile], repr=False
    )
    ssh_keys: list[str] = field(default_factory=list[str], repr=False)

    @property
    def empty(self) -> bool:
        """Whether there is nothing to persist."""
        return not self.env_vars and not self.files and not self.ssh_keys


@dataclass(frozen=True)
class QemuResources:
    """Requested VM resources; ``None`` leaves a value to the runtime default."""

    vcpus: int | None = None
    memory_mb: int | None = None
    disk_size_gb: int | None = None


@dataclass(frozen=True)
class WorkspaceSetup:
    """How to size and provision a new workspace."""

    resources: QemuResources = field(default_factory=QemuResources)
    credentials: WorkspaceCredentials = field(
        default_factory=WorkspaceCredentials, repr=False
    )
    #: Guest OS the control plane expects; the image manifest is authoritative.
    guest_os: str | None = None


@dataclass(frozen=True)
class WorkspaceCreation:
    """A workspace to create from a base image, with repositories to clone."""

    base_image_path: str | None
    repos: list[str] = field(default_factory=list[str])
    setup: WorkspaceSetup = field(default_factory=WorkspaceSetup)
