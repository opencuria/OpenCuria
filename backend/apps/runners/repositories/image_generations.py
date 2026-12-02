"""Image generation requests, results and version selection."""

from __future__ import annotations

import uuid

from django.db import transaction
from django.db.models import Q, Value
from django.utils import timezone

from apps.runners.domain.guest_os import guest_os_for_distro
from apps.runners.enums import TaskStatus, TaskType
from apps.runners.models.images import (
    CapturedImage,
    ImageBuildJob,
    ImageDefinition,
    ImageInstance,
    ImageRevision,
)
from apps.runners.models.workspaces import Task, Workspace
from apps.runners.repositories.locking import lock_runner
from common.generated import realtime_runner as runner_events

from .image_lines import ImageLineRepository
from .images import (
    ImageAssignmentRepository,
    ImageBuildJobRepository,
    ImageInstanceRepository,
)
from .lifecycle import OperationRepository, TaskRepository
from .workspaces import WorkspaceRepository


class ImageGenerationRepository:
    """Atomic generation allocation and task-bound monotonic completion."""

    RECIPE_FIELDS = (
        "base_distro",
        "packages",
        "env_vars",
        "custom_init_script",
    )

    @staticmethod
    def request(
        *, definition, runner, rendered_input: dict, created_by=None, message: str = ""
    ):
        """Allocate a fresh generation without touching any previous image."""
        import hashlib
        import json

        from django.db.models import Max

        from common.exceptions import ConflictError

        expected_recipe = {
            key: getattr(definition, key)
            for key in ImageGenerationRepository.RECIPE_FIELDS
        }
        with transaction.atomic():
            lock_runner(runner.id)
            definition = ImageDefinition.objects.select_for_update().get(
                id=definition.id
            )
            if expected_recipe != {
                key: getattr(definition, key)
                for key in ImageGenerationRepository.RECIPE_FIELDS
            }:
                raise ConflictError("Recipe changed while rendering; retry the build")
            if definition.status not in {"active", "deactivated"}:
                raise ConflictError("Image definition is being removed")
            job, _ = ImageBuildJob.objects.get_or_create(
                image_definition=definition, runner=runner
            )
            job = ImageBuildJob.objects.select_for_update().get(id=job.id)
            if job.status in {
                "pending_deletion",
                "deleting",
                "deleted",
                "delete_failed",
            }:
                raise ConflictError("Image assignment is being removed")
            recipe = {
                key: getattr(definition, key)
                for key in ImageGenerationRepository.RECIPE_FIELDS
            }
            snapshot = {"recipe": recipe, "rendered_input": rendered_input}
            digest = hashlib.sha256(
                json.dumps(snapshot, sort_keys=True).encode()
            ).hexdigest()
            revision, _ = ImageRevision.objects.get_or_create(
                definition=definition,
                digest=digest,
                defaults={"recipe": recipe, "rendered_input": rendered_input},
            )
            number = (job.generations.aggregate(n=Max("generation"))["n"] or 0) + 1
            task = TaskRepository.create(
                task_id=uuid.uuid4(), runner=runner, task_type=TaskType.BUILD_IMAGE
            )
            image_id = uuid.uuid4()
            runner_ref = f"/var/lib/opencuria/base-images/{image_id}.qcow2"
            image = ImageInstance.objects.create(
                id=image_id,
                runner=runner,
                origin_type="definition_build",
                origin_definition=definition,
                build_job=job,
                revision=revision,
                guest_os=guest_os_for_distro(recipe["base_distro"]),
                generation=number,
                creating_task=task,
                created_by=created_by,
                name=f"{definition.name} ({runner.name})",
                runner_ref=runner_ref,
                message=(message or "").strip()[:500],
                status="building",
            )
            job.pending_generation = image
            job.build_task = task
            job.build_log = ""
            # Availability belongs to current; rebuild failure never removes it.
            if not job.current_generation_id or (
                job.status == "failed" and job.current_generation.status != "ready"
            ):
                job.status = "pending"
            job.save()

            payload = {
                **rendered_input,
                "task_id": str(task.id),
                "build_job_id": str(job.id),
                "image_instance_id": str(image.id),
            }
            payload["image_path"] = runner_ref
            OperationRepository.prepare(
                str(task.id), runner_events.TASK_BUILD_IMAGE, payload
            )
            return ImageBuildJobRepository.get_by_id(job.id), image, task

    @staticmethod
    def finish(
        *,
        task_id: str,
        build_job_id: str,
        runner_id: str | None,
        runner_ref: str = "",
        error: str | None = None,
        min_disk_size_gb: int | None = None,
    ) -> bool:
        """Accept only the exact live creation task and immutable runner target."""
        try:
            task_id, build_job_id = (
                uuid.UUID(str(task_id)),
                uuid.UUID(str(build_job_id)),
            )
        except (ValueError, TypeError):
            return False
        with transaction.atomic():
            identity = Task.objects.filter(id=task_id).values("runner_id").first()
            if identity is None:
                return False
            lock_runner(identity["runner_id"])
            job = (
                ImageBuildJob.objects.select_for_update()
                .filter(id=build_job_id)
                .first()
            )
            task = Task.objects.filter(id=task_id).first()
            image = (
                ImageInstance.objects.select_for_update()
                .filter(build_job_id=build_job_id, creating_task_id=task_id)
                .first()
            )
            if task:
                task = Task.objects.select_for_update().get(pk=task.id)
            if not job or not task or not image:
                return False
            if (
                task.type != TaskType.BUILD_IMAGE
                or task.runner_id != job.runner_id
                or image.runner_id != job.runner_id
                or (runner_id is not None and str(job.runner_id) != str(runner_id))
                or task.status not in {TaskStatus.PENDING, TaskStatus.IN_PROGRESS}
                or image.status
                not in [
                    ImageInstance.Status.BUILDING,
                    ImageInstance.Status.PENDING_DELETION,
                ]
            ):
                return False
            if error is None and (not runner_ref or runner_ref != image.runner_ref):
                return False
            if min_disk_size_gb is not None and (
                type(min_disk_size_gb) is not int or min_disk_size_gb <= 0
            ):
                return False
            retiring = image.status == "pending_deletion"
            image.status = (
                "pending_deletion"
                if retiring
                else ("ready" if error is None else "failed")
            )
            if error is None and min_disk_size_gb is not None:
                image.min_disk_size_gb = max(
                    image.min_disk_size_gb or 0, min_disk_size_gb
                )
            image.save(update_fields=["status", "min_disk_size_gb", "updated_at"])
            if error is None:
                TaskRepository.complete(task)
            else:
                TaskRepository.fail(task, error)
            ImageGenerationRepository.reconcile_assignment(job)
            return True

    @staticmethod
    def reconcile_assignment(job: ImageBuildJob) -> None:
        """Apply the shared task-bound assignment projection."""
        ImageAssignmentRepository.reconcile(job)

    @staticmethod
    def validate_selection(image_id: uuid.UUID) -> ImageInstance:
        """Lock and revalidate a selection in the workspace creation transaction."""
        from common.exceptions import ConflictError

        image = ImageInstance.objects.get(id=image_id)
        # Match allocation, retirement and callbacks: runner precedes graph rows.
        lock_runner(image.runner_id)
        if image.build_job_id:
            definition_id = ImageBuildJob.objects.values_list(
                "image_definition_id", flat=True
            ).get(id=image.build_job_id)
            ImageDefinition.objects.select_for_update().get(id=definition_id)
            ImageBuildJob.objects.select_for_update().get(id=image.build_job_id)
        image = ImageInstance.objects.select_for_update().get(id=image_id)
        ImageInstanceRepository.populate_disk_floor(image)
        if image.status != "ready" or not image.runner_ref:
            raise ConflictError("Selected image is no longer ready")
        if image.build_job_id:
            job = ImageBuildJob.objects.select_for_update().get(id=image.build_job_id)
            definition = ImageDefinition.objects.select_for_update().get(
                id=job.image_definition_id
            )
            if (
                job.current_generation_id != image.id
                or job.status != "active"
                or definition.status != "active"
            ):
                raise ConflictError("Selected image is no longer current")
        if image.captured_image_id:
            CapturedImage.objects.select_for_update().get(id=image.captured_image_id)
            latest = ImageLineRepository.latest_for(image)
            if latest is None or latest.id != image.id:
                raise ConflictError(
                    "Only the latest image version can be used for new workspaces"
                )
        return image

    @staticmethod
    def progress(*, build_job_id, task_id, runner_id, line, max_chars) -> None:
        """Progress is bound to the latest live attempt, never a completed job."""
        from django.db.models.functions import Concat, Right

        try:
            job_id, task_id = uuid.UUID(str(build_job_id)), uuid.UUID(str(task_id))
        except (ValueError, TypeError):
            return
        cleaned = (line or "").replace("\x00", "").rstrip("\n")[:8000] + "\n"
        queryset = ImageBuildJob.objects.filter(
            id=job_id,
            build_task_id=task_id,
            pending_generation__creating_task_id=task_id,
            pending_generation__status="building",
            build_task__status__in=["pending", "in_progress"],
        )
        if runner_id is not None:
            queryset = queryset.filter(runner_id=runner_id)
        queryset.update(
            build_log=Right(Concat("build_log", Value(cleaned)), max_chars),
            updated_at=timezone.now(),
        )

    @staticmethod
    def capture_result(
        *,
        task_id,
        workspace_id,
        runner_id,
        runner_ref="",
        size_bytes=None,
        error=None,
        min_disk_size_gb=None,
    ) -> bool:
        """Serialize capture callbacks against deletion and terminal task state."""
        try:
            task_id = uuid.UUID(str(task_id))
        except (TypeError, ValueError):
            return False
        with transaction.atomic():
            identity = (
                Task.objects.filter(id=task_id)
                .values("runner_id", "workspace_id")
                .first()
            )
            if identity is None:
                return None
            lock_runner(identity["runner_id"])
            if identity["workspace_id"]:
                Workspace.objects.select_for_update().get(pk=identity["workspace_id"])
            task = Task.objects.filter(id=task_id).first()
            image = (
                ImageInstance.objects.select_for_update()
                .filter(creating_task_id=task_id, origin_type="workspace_capture")
                .first()
            )
            if task:
                task = Task.objects.select_for_update().get(pk=task.id)
            if (
                not task
                or not image
                or task.type != TaskType.CREATE_IMAGE_INSTANCE
                or str(task.workspace_id) != str(workspace_id)
                or task.runner_id != image.runner_id
                or (runner_id is not None and str(task.runner_id) != str(runner_id))
                or task.status not in {"pending", "in_progress"}
                or image.status not in ["capturing", "pending_deletion"]
            ):
                return False
            if error is None:
                if not runner_ref or (size_bytes is not None and size_bytes < 0):
                    return False
                if min_disk_size_gb is not None and (
                    type(min_disk_size_gb) is not int or min_disk_size_gb <= 0
                ):
                    return False
                image.runner_ref = runner_ref
                image.size_bytes = size_bytes
                if min_disk_size_gb is not None:
                    image.min_disk_size_gb = max(
                        image.min_disk_size_gb or 0, min_disk_size_gb
                    )
                    Workspace.objects.filter(pk=task.workspace_id).filter(
                        Q(qemu_disk_size_gb__lt=min_disk_size_gb)
                        | Q(qemu_disk_size_gb__isnull=True)
                    ).update(
                        qemu_disk_size_gb=min_disk_size_gb, updated_at=timezone.now()
                    )
                image.status = (
                    "pending_deletion"
                    if image.status == "pending_deletion"
                    else "ready"
                )
                image.save(
                    update_fields=[
                        "runner_ref",
                        "size_bytes",
                        "status",
                        "min_disk_size_gb",
                    ]
                )
                TaskRepository.complete(task)
            else:
                image.status = (
                    "pending_deletion"
                    if image.status == "pending_deletion"
                    else "failed"
                )
                image.save(update_fields=["status"])
                TaskRepository.fail(task, error)
            if task.workspace:
                WorkspaceRepository.update_active_operation(task.workspace, None)
            return True

    @staticmethod
    def delete_result(
        *, task_id, runner_id, image_id="", runner_ref="", error=None
    ) -> ImageInstance | None:
        """Never correlate deletion by naked runner ref or a creation task."""
        try:
            task_id = uuid.UUID(str(task_id))
        except (TypeError, ValueError):
            return None
        with transaction.atomic():
            identity = (
                Task.objects.filter(id=task_id)
                .values("runner_id", "workspace_id")
                .first()
            )
            if identity is None:
                return None
            lock_runner(identity["runner_id"])
            if identity["workspace_id"]:
                Workspace.objects.select_for_update().get(pk=identity["workspace_id"])
            task = Task.objects.filter(id=task_id).first()
            image = (
                ImageInstance.objects.select_for_update()
                .filter(
                    deleting_task_id=task_id,
                    status__in=["deleting", "pending_deletion"],
                )
                .first()
            )
            if task:
                task = Task.objects.select_for_update().get(pk=task.id)
            if (
                not task
                or not image
                or task.type != TaskType.DELETE_IMAGE
                or task.runner_id != image.runner_id
                or task.status not in {"pending", "in_progress"}
                or (runner_id is not None and str(task.runner_id) != str(runner_id))
                or (image_id and str(image.id) != str(image_id))
                or (runner_ref and runner_ref != image.runner_ref)
            ):
                return None
            if error is None:
                ImageInstanceRepository.mark_deleted(image.id)
                TaskRepository.complete(task)
            else:
                ImageInstanceRepository.mark_delete_failed(image.id, error=error)
                TaskRepository.fail(task, error)
            return image
