"""Builders for licensing tests: users, images and workspaces in real flows."""

from __future__ import annotations

import uuid
from typing import Any

from apps.organizations.models import Organization
from apps.runners.enums import TaskType
from apps.runners.models.images import ImageInstance
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from apps.runners.repositories.workspaces import NewWorkspace
from apps.runners.services.workspace_capacity import WorkspaceCapacityService
from apps.runners.services.workspace_configuration import (
    WorkspaceConfigurationService,
    WorkspaceSelection,
)
from common.guest_os import WINDOWS
from tests.apps.accounts.factories import create_user
from tests.apps.runners.factories import create_image, owner_of


def product_key(number: int) -> str:
    """A syntactically valid, unique product key."""
    return f"K{number:04d}-AAAAA-BBBBB-CCCCC-DDDDD"


def make_user(email_prefix: str, *, first_name: str = "") -> Any:
    """Create a user with a unique email."""
    return create_user(
        email=f"{email_prefix}-{uuid.uuid4().hex[:8]}@example.com",
        password="secret",
        first_name=first_name,
    )


def image(
    runner: Runner,
    owner: Any,
    guest_os: str = WINDOWS,
    *,
    organization: Organization | None = None,
) -> ImageInstance:
    """A ready captured image (v1 of a new line) owned by ``owner``."""
    return create_image(runner, owner, guest_os=guest_os, organization=organization)


def create(
    runner: Runner,
    owner: Any,
    guest_os: str = WINDOWS,
    *,
    task_type: TaskType = TaskType.CREATE_WORKSPACE,
    organization: Organization | None = None,
) -> Workspace:
    """Create (or clone) a workspace through the transactional create service.

    It belongs to ``organization``, by default the runner's.
    """
    workspace_id = uuid.uuid4()
    organization_id = owner_of(runner, organization).id
    workspace, _ = WorkspaceConfigurationService().create(
        NewWorkspace(
            workspace_id=workspace_id,
            runner=runner,
            organization_id=organization_id,
            name="Licensed workspace",
            created_by=owner,
            base_image_instance=image(
                runner, owner, guest_os, organization=organization
            ),
            qemu_vcpus=runner.qemu_default_vcpus,
            qemu_memory_mb=runner.qemu_default_memory_mb,
            qemu_disk_size_gb=64,
        ),
        WorkspaceSelection(
            organization_id=organization_id, credentials=[], plugin_ids=[]
        ),
        task_id=uuid.uuid4(),
        task_type=task_type,
        operation_payload={"workspace_id": str(workspace_id)},
    )
    return workspace


def settle(workspace: Workspace, status: str) -> Workspace:
    """Finish the workspace's operation in ``status`` (as a runner result would)."""
    Workspace.objects.filter(pk=workspace.pk).update(
        status=status, current_task=None, active_operation=None
    )
    workspace.refresh_from_db()
    return workspace


def start(workspace: Workspace) -> Workspace:
    """Start a stopped workspace through the transactional resume service."""
    started, _ = WorkspaceCapacityService.resume(workspace.id, uuid.uuid4())
    started.refresh_from_db()
    return started
