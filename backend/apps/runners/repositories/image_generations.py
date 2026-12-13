"""Image generation requests, results and version selection."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.db import transaction
from django.db.models import Max, Q, QuerySet, Value
from django.db.models.functions import Concat, Right
from django.utils import timezone

from apps.runners.domain.guest_os import guest_os_for_distro
from apps.runners.domain.image_results import BuildResult, CaptureResult, ReportedId
from apps.runners.enums import TaskStatus, TaskType
from apps.runners.models.images import (
    CapturedImage,
    ImageBuildJob,
    ImageDefinition,
    ImageInstance,
    ImageRevision,
)
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Task, Workspace
from apps.runners.repositories.locking import lock_runner
from common.exceptions import ConflictError
from common.generated import realtime_runner as runner_events

from .image_lines import ImageLineRepository
from .images import (
    ASSIGNMENT_REMOVAL_STATES,
    ImageAssignmentRepository,
    ImageBuildJobRepository,
    ImageInstanceRepository,
)
from .lifecycle import NewTask, OperationRepository, TaskRepository
from .workspaces import WorkspaceRepository

if TYPE_CHECKING:
    from apps.accounts.models import User


class ImageGenerationRepository:
    """Atomic generation allocation and task-bound monotonic completion."""

    #: Characters of build output kept per build job. The log is a rolling
    #: tail: lines are appended atomically in the database and the stored value
    #: is trimmed to its last BUILD_LOG_MAX_CHARS characters, which bounds the
    #: per-line SQL size and the per-poll response size, so long image builds
    #: (10k+ lines) cannot grow process memory without bound. The list endpoint
    #: omits build_log entirely (ImageBuildJobListOut, the dedicated /log/ endpoint).
    BUILD_LOG_MAX_CHARS = 200_000

    RECIPE_FIELDS = (
        "base_distro",
        "packages",
        "env_vars",
        "custom_init_script",
    )

    @staticmethod
    def request(
        *,
        definition: ImageDefinition,
        runner: Runner,
        rendered_input: dict[str, str],
        created_by: User | None = None,
        message: str = "",
    ) -> tuple[ImageBuildJob, ImageInstance, Task]:
        """Allocate a fresh generation without touching any previous image."""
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
            if job.status in ASSIGNMENT_REMOVAL_STATES:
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
                NewTask(
                    task_id=uuid.uuid4(), runner=runner, task_type=TaskType.BUILD_IMAGE
                )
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
            current = job.current_generation
            if current is None or (
                job.status == "failed" and current.status != "ready"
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
            return ImageBuildJobRepository.require(job.id), image, task

    @staticmethod
    def finish(result: BuildResult) -> bool:
        """Accept only the exact live creation task and immutable runner target."""
        ids = _parse_ids(result.task_id, result.build_job_id)
        if ids is None:
            return False
        task_id, build_job_id = ids
        with transaction.atomic():
            attempt = _lock_build_attempt(task_id, build_job_id)
            if attempt is None or not _accepts_build(attempt, result):
                return False
            image = attempt.image
            retiring = image.status == ImageInstance.Status.PENDING_DELETION.value
            image.status = (
                "pending_deletion"
                if retiring
                else ("ready" if result.error is None else "failed")
            )
            floor = result.min_disk_size_gb
            if result.error is None and isinstance(floor, int):
                image.min_disk_size_gb = max(image.min_disk_size_gb or 0, floor)
            image.save(update_fields=["status", "min_disk_size_gb", "updated_at"])
            _finish_task(attempt.task, result.error)
            ImageGenerationRepository.reconcile_assignment(attempt.job)
            if result.error is not None:
                # Admins read the log: it ends with the reason (its coded
                # wording), after reconcile saved the job row it had loaded.
                _append_build_log(
                    ImageBuildJob.objects.filter(id=attempt.job.id),
                    f"Build failed: {result.error}",
                    ImageGenerationRepository.BUILD_LOG_MAX_CHARS,
                )
            return True

    @staticmethod
    def reconcile_assignment(job: ImageBuildJob) -> None:
        """Apply the shared task-bound assignment projection."""
        ImageAssignmentRepository.reconcile(job)

    @staticmethod
    def validate_selection(image_id: uuid.UUID) -> ImageInstance:
        """Lock and revalidate a selection in the workspace creation transaction."""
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
    def progress(
        *,
        build_job_id: ReportedId,
        task_id: ReportedId | None,
        runner_id: str | None,
        line: str,
        max_chars: int,
    ) -> None:
        """Progress is bound to the latest live attempt, never a completed job."""
        ids = _parse_ids(build_job_id, task_id)
        if ids is None:
            return
        job_id, task_uuid = ids
        queryset = ImageBuildJob.objects.filter(
            id=job_id,
            build_task_id=task_uuid,
            pending_generation__creating_task_id=task_uuid,
            pending_generation__status="building",
            build_task__status__in=["pending", "in_progress"],
        )
        if runner_id is not None:
            queryset = queryset.filter(runner_id=runner_id)
        _append_build_log(queryset, line, max_chars)

    @staticmethod
    def capture_result(result: CaptureResult) -> bool:
        """Serialize capture callbacks against deletion and terminal task state."""
        ids = _parse_ids(result.task_id)
        if ids is None:
            return False
        with transaction.atomic():
            attempt = _lock_task_attempt(
                ids[0], creating_task_id=ids[0], origin_type="workspace_capture"
            )
            if attempt is None or not _accepts_capture(attempt, result):
                return False
            task, image = attempt.task, attempt.image
            if result.error is not None:
                image.status = (
                    "pending_deletion"
                    if image.status == "pending_deletion"
                    else "failed"
                )
                image.save(update_fields=["status"])
                TaskRepository.fail(task, result.error)
            elif _valid_capture(result):
                _complete_capture(task, image, result)
            else:
                return False
            if task.workspace:
                WorkspaceRepository.update_active_operation(task.workspace, None)
            return True

    @staticmethod
    def delete_result(
        *,
        task_id: ReportedId,
        runner_id: ReportedId | None,
        image_id: ReportedId = "",
        runner_ref: str = "",
        error: str | None = None,
    ) -> ImageInstance | None:
        """Never correlate deletion by naked runner ref or a creation task."""
        ids = _parse_ids(task_id)
        if ids is None:
            return None
        with transaction.atomic():
            attempt = _lock_task_attempt(
                ids[0],
                deleting_task_id=ids[0],
                status__in=["deleting", "pending_deletion"],
            )
            if attempt is None:
                return None
            task, image = attempt.task, attempt.image
            if task.type != TaskType.DELETE_IMAGE.value or not _live_on_image_runner(
                task, image, runner_id
            ):
                return None
            if (image_id and str(image.id) != str(image_id)) or (
                runner_ref and runner_ref != image.runner_ref
            ):
                return None
            if error is None:
                ImageInstanceRepository.mark_deleted(image.id)
            else:
                ImageInstanceRepository.mark_delete_failed(image.id, error=error)
            _finish_task(task, error)
            return image


#: Task states in which a runner report still counts.
_LIVE_TASK_STATUSES = frozenset({TaskStatus.PENDING, TaskStatus.IN_PROGRESS})


@dataclass(frozen=True)
class _Attempt:
    """The locked rows one runner report is about."""

    task: Task
    image: ImageInstance


@dataclass(frozen=True)
class _BuildAttempt(_Attempt):
    """The locked rows of a build report, with the build's assignment."""

    job: ImageBuildJob


def _parse_ids(*values: ReportedId | None) -> list[uuid.UUID] | None:
    """Parse reported ids; None when any of them is not a UUID."""
    try:
        return [uuid.UUID(str(value)) for value in values]
    except (ValueError, TypeError):
        return None


def _reported_by(runner_id: ReportedId | None, owner_id: uuid.UUID) -> bool:
    """Tell whether a report without a runner id or from the owner may apply."""
    return runner_id is None or str(owner_id) == str(runner_id)


def _valid_disk_floor(min_disk_size_gb: object) -> bool:
    """Tell whether a reported disk floor is absent or a positive integer."""
    return min_disk_size_gb is None or (
        type(min_disk_size_gb) is int and min_disk_size_gb > 0
    )


def _append_build_log(jobs: QuerySet[ImageBuildJob], line: str, max_chars: int) -> None:
    """Append one line to the build logs of ``jobs``, keeping their last ``max_chars``."""
    cleaned = (line or "").replace("\x00", "").rstrip("\n")[:8000] + "\n"
    jobs.update(
        build_log=Right(Concat("build_log", Value(cleaned)), max_chars),
        updated_at=timezone.now(),
    )


def _finish_task(task: Task, error: str | None) -> None:
    """Complete the task of a successful report, fail it with the error otherwise."""
    if error is None:
        TaskRepository.complete(task)
    else:
        TaskRepository.fail(task, error)


def _lock_build_attempt(
    task_id: uuid.UUID, build_job_id: uuid.UUID
) -> _BuildAttempt | None:
    """Lock the runner, assignment, image and task of a build report."""
    identity = Task.objects.filter(id=task_id).values("runner_id").first()
    if identity is None:
        return None
    lock_runner(identity["runner_id"])
    job = ImageBuildJob.objects.select_for_update().filter(id=build_job_id).first()
    task = Task.objects.filter(id=task_id).first()
    image = (
        ImageInstance.objects.select_for_update()
        .filter(build_job_id=build_job_id, creating_task_id=task_id)
        .first()
    )
    if task:
        task = Task.objects.select_for_update().get(pk=task.id)
    if not job or not task or not image:
        return None
    return _BuildAttempt(task, image, job)


def _lock_task_attempt(task_id: uuid.UUID, **image_filter: object) -> _Attempt | None:
    """Lock the runner and workspace of a task, then its image and the task."""
    identity = (
        Task.objects.filter(id=task_id).values("runner_id", "workspace_id").first()
    )
    if identity is None:
        return None
    lock_runner(identity["runner_id"])
    if identity["workspace_id"]:
        Workspace.objects.select_for_update().get(pk=identity["workspace_id"])
    task = Task.objects.filter(id=task_id).first()
    image = ImageInstance.objects.select_for_update().filter(**image_filter).first()
    if task:
        task = Task.objects.select_for_update().get(pk=task.id)
    if not task or not image:
        return None
    return _Attempt(task, image)


def _live_on_image_runner(
    task: Task, image: ImageInstance, runner_id: ReportedId | None
) -> bool:
    """Tell whether a live task of the image's runner sent the report."""
    return (
        task.runner_id == image.runner_id
        and _reported_by(runner_id, task.runner_id)
        and task.status in _LIVE_TASK_STATUSES
    )


def _accepts_build(attempt: _BuildAttempt, result: BuildResult) -> bool:
    """Tell whether a build report matches its live attempt and target."""
    task, image, job = attempt.task, attempt.image, attempt.job
    if (
        task.type != TaskType.BUILD_IMAGE.value
        or job.runner_id != task.runner_id
        or not _live_on_image_runner(task, image, result.runner_id)
        or image.status
        not in (ImageInstance.Status.BUILDING, ImageInstance.Status.PENDING_DELETION)
    ):
        return False
    if result.error is None and (
        not result.runner_ref or result.runner_ref != image.runner_ref
    ):
        return False
    return _valid_disk_floor(result.min_disk_size_gb)


def _accepts_capture(attempt: _Attempt, result: CaptureResult) -> bool:
    """Tell whether a capture report matches its live capture task."""
    task, image = attempt.task, attempt.image
    return (
        task.type == TaskType.CREATE_IMAGE_INSTANCE.value
        and str(task.workspace_id) == str(result.workspace_id)
        and _live_on_image_runner(task, image, result.runner_id)
        and image.status in ("capturing", "pending_deletion")
    )


def _valid_capture(result: CaptureResult) -> bool:
    """Tell whether a successful capture names its image and plausible sizes."""
    size = result.size_bytes
    return (
        bool(result.runner_ref)
        and (size is None or (type(size) is int and size >= 0))
        and _valid_disk_floor(result.min_disk_size_gb)
    )


def _complete_capture(task: Task, image: ImageInstance, result: CaptureResult) -> None:
    """Store the captured image and raise the workspace's disk to its floor."""
    image.runner_ref = result.runner_ref
    image.size_bytes = result.size_bytes if isinstance(result.size_bytes, int) else None
    floor = result.min_disk_size_gb
    if isinstance(floor, int):
        image.min_disk_size_gb = max(image.min_disk_size_gb or 0, floor)
        Workspace.objects.filter(pk=task.workspace_id).filter(
            Q(qemu_disk_size_gb__lt=floor) | Q(qemu_disk_size_gb__isnull=True)
        ).update(qemu_disk_size_gb=floor, updated_at=timezone.now())
    image.status = "pending_deletion" if image.status == "pending_deletion" else "ready"
    image.save(update_fields=["runner_ref", "size_bytes", "status", "min_disk_size_gb"])
    TaskRepository.complete(task)
