"""Manage image definitions, builds and image instance lifecycle results."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING

import structlog
from asgiref.sync import sync_to_async

from apps.runners.domain.guest_os import is_supported_base_distro
from apps.runners.domain.image_results import BuildResult, CaptureResult
from apps.runners.exceptions import WorkspaceNotFoundError
from apps.runners.models.images import ImageDefinition, ImageInstance
from apps.runners.repositories.image_generations import ImageGenerationRepository
from apps.runners.services.capture import CaptureService
from apps.runners.services.image_recipes import ImageRecipe, render_init_script
from common.exceptions import ConflictError
from common.generated import realtime_runner as runner_events

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.runners.models.images import ImageBuildJob
    from apps.runners.models.runners import Runner
    from apps.runners.models.workspaces import Task, Workspace
    from apps.runners.services.infra.frontend_bus import FrontendBusService
    from apps.runners.services.ports import (
        HarnessGateway,
        RunnerRepositories,
        RunnerTransport,
    )

#: Definition states in which runner builds may no longer change.
_RETIRING_DEFINITION_STATES = frozenset(
    {
        ImageDefinition.Status.PENDING_DELETION,
        ImageDefinition.Status.DELETING,
        ImageDefinition.Status.DELETED,
        ImageDefinition.Status.DELETE_FAILED,
    }
)

logger = structlog.get_logger(__name__)


class ImageLifecycleService:
    """Image definition/build/instance flows with explicitly supplied collaborators."""

    def __init__(
        self,
        repositories: RunnerRepositories,
        *,
        frontend_bus: FrontendBusService,
        harness: Callable[[], HarnessGateway],
        runner_transport: RunnerTransport,
    ) -> None:
        """Compose this service without inheriting sibling behavior or state."""
        self.build_jobs = repositories.build_jobs
        self.image_definitions = repositories.image_definitions
        self.image_instances = repositories.image_instances
        self.tasks = repositories.tasks
        self.workspaces = repositories.workspaces
        self.frontend_bus = frontend_bus
        self.harness = harness
        self.runner_transport = runner_transport

    @staticmethod
    def _validate_qemu_base_distro(base_distro: str) -> None:
        """Ensure QEMU image definitions use a supported distro source."""
        if is_supported_base_distro(base_distro):
            return
        raise ConflictError(
            "Image definitions require an ubuntu:<version> or windows:11 base distro",
            code="unsupported_base_distro",
        )

    @staticmethod
    def _build_qemu_init_script_content(definition: ImageDefinition) -> str:
        """Render the build init script with the definition's guest OS renderer."""
        return render_init_script(ImageRecipe.of(definition))

    @staticmethod
    def _ensure_definition_mutable(definition: ImageDefinition) -> None:
        """Reject runner mutations while a definition is deleted or being removed."""
        if definition.status in _RETIRING_DEFINITION_STATES:
            raise ConflictError(
                f"Cannot modify image definition in state '{definition.status}'"
            )

    def deactivate_runner_image(self, build: ImageBuildJob) -> ImageBuildJob:
        """Disable assignment selection without mutating any generation."""
        self._ensure_definition_mutable(build.image_definition)
        return self.build_jobs.ensure_inactive(build.image_definition, build.runner)

    async def activate_build_job(
        self,
        build: ImageBuildJob,
        *,
        created_by: User | None = None,
        message: str = "",
    ) -> ImageBuildJob:
        """Make an existing runner image selectable, or build it if none exists."""
        self._ensure_definition_mutable(build.image_definition)
        instance = await sync_to_async(self.image_instances.get_by_build_job_id)(
            build.id
        )
        if (
            build.built_at is None
            or instance is None
            or instance.status
            not in {ImageInstance.Status.READY, ImageInstance.Status.RETIRED}
            or not instance.runner_ref
        ):
            return await self.trigger_build_job(
                image_definition=build.image_definition,
                runner=build.runner,
                activate=True,
                created_by=created_by,
                message=message,
            )

        build = await sync_to_async(self.build_jobs.activate)(build.id)
        if instance.status == ImageInstance.Status.RETIRED.value:
            await sync_to_async(self.image_instances.mark_ready_from_retired)(
                instance.id
            )
        return build

    async def trigger_build_job(
        self,
        *,
        image_definition: ImageDefinition,
        runner: Runner,
        activate: bool = True,
        created_by: User | None = None,
        message: str = "",
    ) -> ImageBuildJob:
        """Create/update runner build record and dispatch task:build_image.

        Every build is a new standalone version; ``message`` describes it.
        """
        self._ensure_definition_mutable(image_definition)
        if not activate:
            return await sync_to_async(self.build_jobs.ensure_inactive)(
                image_definition, runner
            )
        self._validate_qemu_base_distro(image_definition.base_distro)
        rendered = {
            "base_distro": image_definition.base_distro,
            "init_script": self._build_qemu_init_script_content(image_definition),
        }
        build, image, task = await sync_to_async(ImageGenerationRepository.request)(
            definition=image_definition,
            runner=runner,
            rendered_input=rendered,
            created_by=created_by,
            message=message,
        )
        payload = {
            **rendered,
            "task_id": str(task.id),
            "build_job_id": str(build.id),
            "image_instance_id": str(image.id),
        }
        payload["image_path"] = image.runner_ref
        await self.runner_transport.emit_to_runner(
            runner, runner_events.TASK_BUILD_IMAGE, payload
        )
        if runner.sid:
            await sync_to_async(self.tasks.mark_in_progress)(task)
        return build

    #: Maximum build_log size kept per runner image build (chars). The log is
    #: a rolling tail: new lines are appended atomically in the DB and the
    #: stored value is trimmed to the last BUILD_LOG_MAX_CHARS characters.
    #: This bounds the per-line SQL size and the per-poll response size so
    #: long image builds (10k+ lines) cannot grow process memory without
    #: bound. The list endpoint additionally omits build_log entirely (see
    #: ImageBuildJobListOut and the dedicated /log/ endpoint).
    BUILD_LOG_MAX_CHARS = 200_000

    def handle_image_build_progress(
        self,
        build_job_id: str,
        line: str,
        runner_id: str | None = None,
        task_id: str | None = None,
    ) -> None:
        """Append one build log line for a runner image build.

        Uses a single atomic UPDATE (Concat + Right in the database) so the
        full log is never read into Python and re-written. Per-query memory
        therefore stays proportional to the line, not to the total log.
        Unknown build jobs are ignored; runner_id mismatches are rejected.
        """
        ImageGenerationRepository.progress(
            build_job_id=build_job_id,
            task_id=task_id,
            runner_id=runner_id,
            line=line,
            max_chars=self.BUILD_LOG_MAX_CHARS,
        )

    def handle_build_result(self, result: BuildResult) -> None:
        """Settle the correlated build; a failure retains the current image."""
        ImageGenerationRepository.finish(result)

    async def create_image_instance(
        self,
        workspace_id: uuid.UUID,
        name: str = "",
        organization_id: uuid.UUID | None = None,
        captured_image_id: uuid.UUID | None = None,
        message: str = "",
    ) -> tuple[Workspace, Task]:
        """Reserve an automatic QEMU capture; recovery owns child progression.

        Without ``captured_image_id`` a new image (v1) is created; otherwise the
        capture becomes the next version of that image.
        """
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None or (
            organization_id and workspace.runner.organization_id != organization_id
        ):
            raise WorkspaceNotFoundError(str(workspace_id))
        workspace, task = await sync_to_async(CaptureService.allocate)(
            workspace_id,
            name,
            has_busy_agent=self.harness().has_busy_session,
            captured_image_id=captured_image_id,
            message=message,
        )
        await sync_to_async(self.frontend_bus.forward_workspace_operation)(
            str(workspace_id), "capturing_image"
        )
        return workspace, task

    def handle_capture_result(self, result: CaptureResult) -> None:
        """Mark the pending captured image ready or failed and release the workspace."""
        if not ImageGenerationRepository.capture_result(result):
            return
        workspace_id = str(result.workspace_id)
        if result.error is None:
            logger.info(
                "image_instance_created",
                workspace_id=workspace_id,
                runner_ref=result.runner_ref,
            )
        else:
            logger.warning(
                "image_instance_creation_failed",
                workspace_id=workspace_id,
                task_id=str(result.task_id),
                error=result.error,
            )
        self.frontend_bus.forward_workspace_operation(workspace_id, None)

    def handle_image_instance_deleted(
        self,
        task_id: str,
        image_instance_id: str = "",
        runner_ref: str = "",
        result: str = "deleted",
        runner_id: str | None = None,
    ) -> None:
        """Mark an image instance deleted after runner cleanup confirms it."""
        if result not in {"deleted", "already_absent"}:
            self.handle_image_instance_delete_failed(
                task_id=task_id,
                error=f"Delete was not confirmed: {result}",
                runner_id=runner_id,
            )
            return
        ImageGenerationRepository.delete_result(
            task_id=task_id,
            runner_id=runner_id,
            image_id=image_instance_id,
            runner_ref=runner_ref,
        )
        # Coordinator finalizes assignments after all generation confirmations.

    def handle_image_instance_delete_failed(
        self,
        task_id: str,
        error: str = "",
        runner_id: str | None = None,
    ) -> None:
        """Fail only the exact live deletion attempt."""
        image = ImageGenerationRepository.delete_result(
            task_id=task_id,
            runner_id=runner_id,
            error=error,
        )
        if image and image.build_job_id:
            self.build_jobs.mark_delete_failed(image.build_job_id, error=error)
            self._mark_definition_delete_failed(image.origin_definition_id, error=error)

    def _mark_definition_delete_failed(
        self,
        definition_id: uuid.UUID | None,
        *,
        error: str,
    ) -> None:
        """Mark a definition delete flow failed when child cleanup fails."""
        if definition_id is None:
            return
        definition = self.image_definitions.get_by_id(definition_id)
        if definition is None:
            return
        if definition.status not in {
            definition.Status.PENDING_DELETION,
            definition.Status.DELETING,
            definition.Status.DELETE_FAILED,
        }:
            return
        self.image_definitions.mark_delete_failed(definition_id, error=error)

    async def activate_image_definition(self, definition_id: uuid.UUID) -> None:
        """Re-activate a deactivated definition."""
        definition = await sync_to_async(self.image_definitions.get_by_id)(
            definition_id
        )
        if definition is None:
            raise ValueError(f"Image definition '{definition_id}' not found")
        if definition.status not in (
            ImageDefinition.Status.DEACTIVATED,
            ImageDefinition.Status.ACTIVE,
            ImageDefinition.Status.DELETE_FAILED,
        ):
            raise ConflictError(
                f"Cannot activate definition in state '{definition.status}'"
            )
        if definition.status == ImageDefinition.Status.DELETE_FAILED:
            in_progress = await sync_to_async(
                self.build_jobs.has_in_progress_deletes_for_definition
            )(definition_id)
            if in_progress:
                raise ConflictError(
                    "Cannot restore while runner image removal is still in progress"
                )
        await sync_to_async(self.image_definitions.activate)(definition_id)
        logger.info("image_definition_activated", definition_id=definition_id)
