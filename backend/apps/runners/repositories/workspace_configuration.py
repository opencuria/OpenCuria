"""Workspace configuration transactions and the relations workspace reads load."""

from __future__ import annotations

import uuid
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.db import transaction
from django.db.models import prefetch_related_objects

from apps.runners.models.images import ImageInstance
from apps.runners.models.workspaces import Workspace
from apps.runners.repositories.locking import lock_runner
from common.exceptions import NotFoundError

from .image_generations import ImageGenerationRepository
from .processes import WorkspaceProcessRepository
from .workspaces import NewWorkspace, WorkspaceRepository

if TYPE_CHECKING:
    from apps.credentials.models import Credential


#: Marks a read whose query did not annotate the runner's liveness.
_NOT_ANNOTATED = object()


class WorkspaceConfigurationRepository:
    """Keep configuration validation and writes within the same runner lock."""

    @staticmethod
    @contextmanager
    def creating(
        runner_id: uuid.UUID, image_id: uuid.UUID
    ) -> Generator[ImageInstance, None, None]:
        """Lock runner then image selection until creation commits or rolls back."""
        with transaction.atomic():
            lock_runner(runner_id)
            yield ImageGenerationRepository.validate_selection(image_id)

    @staticmethod
    @contextmanager
    def updating(workspace_id: uuid.UUID) -> Generator[Workspace, None, None]:
        """Reload under runner → workspace locks and hold them through validation.

        The initial read finds the runner only. Policy must use the second read,
        since ownership, reservations or existence may change before locking.
        """
        with transaction.atomic():
            existing = WorkspaceRepository.get_by_id(workspace_id)
            if existing is None:
                raise NotFoundError("Workspace", str(workspace_id))
            lock_runner(existing.runner_id)
            workspace = WorkspaceRepository.get_by_id(workspace_id, lock=True)
            if workspace is None:
                raise NotFoundError("Workspace", str(workspace_id))
            yield workspace

    @staticmethod
    def initialize(
        new: NewWorkspace,
        *,
        credentials: list[Credential],
        credentials_present: bool,
    ) -> Workspace:
        """Persist workspace-owned state inside the creation scope."""
        workspace = WorkspaceRepository.create(new)
        WorkspaceProcessRepository.restore_definitions(
            workspace,
            new.base_image_instance.process_definitions,
            created_by=new.created_by,
        )
        WorkspaceRepository.set_credentials(workspace, credentials)
        if credentials_present:
            WorkspaceRepository.update_credentials_present(workspace, present=True)
            return WorkspaceRepository.get_by_id(workspace.id) or workspace
        return workspace


@dataclass(frozen=True)
class WorkspaceReadRelations:
    """Runner facts and image records needed by the workspace read service."""

    annotated_runner_online: bool | None
    runner_status: str | None
    auto_stop_timeout_minutes: int | None
    base_image: ImageInstance | None
    pending_base_image: ImageInstance | None
    base_image_definition_name: str | None


class WorkspaceReadRepository:
    """Resolve potentially lazy foreign keys within the persistence boundary."""

    @staticmethod
    def load_relations_many(
        workspaces: list[Workspace],
    ) -> dict[uuid.UUID, WorkspaceReadRelations]:
        """Preload read relations while retaining request-local annotations."""
        prefetch_related_objects(
            workspaces,
            "runner__organization",
            "base_image_instance__origin_definition",
            "pending_base_image_instance",
        )
        return {
            workspace.id: WorkspaceReadRepository.load_relations(workspace)
            for workspace in workspaces
        }

    @staticmethod
    def load_relations(
        workspace: Workspace, *, include_pending_image: bool = True
    ) -> WorkspaceReadRelations:
        """Read related facts without replacing request-local workspace annotations."""
        runner = getattr(workspace, "runner", None)
        organization = getattr(runner, "organization", None)
        base_image = getattr(workspace, "base_image_instance", None)
        definition = getattr(base_image, "origin_definition", None)
        # Only list queries annotate the runner's liveness.
        online = getattr(workspace, "runner_is_online", _NOT_ANNOTATED)
        return WorkspaceReadRelations(
            annotated_runner_online=(
                None if online is _NOT_ANNOTATED else bool(online)
            ),
            runner_status=runner.status if runner is not None else None,
            auto_stop_timeout_minutes=(
                organization.workspace_auto_stop_timeout_minutes
                if organization is not None
                else None
            ),
            base_image=base_image,
            pending_base_image=(
                getattr(workspace, "pending_base_image_instance", None)
                if include_pending_image
                else None
            ),
            base_image_definition_name=getattr(definition, "name", None),
        )
