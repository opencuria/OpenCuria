"""Deletion approval: previews, fingerprint-approved requests and cancellation."""

from __future__ import annotations

import builtins
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, TypedDict

from django.db import transaction
from django.utils import timezone

from apps.runners.domain.deletion import DeletionTarget
from apps.runners.models.images import (
    CapturedImage,
    ImageBuildJob,
    ImageDefinition,
    ImageDeletionRequest,
    ImageInstance,
)
from apps.runners.models.workspaces import Task, Workspace
from common.exceptions import ConflictError

from .deletion_graph import (
    DONE,
    DeletionGraph,
    DeletionGraphRepository,
    request_target,
)
from .image_generations import ImageGenerationRepository

if TYPE_CHECKING:
    from apps.accounts.models import User

#: Deletion modes: retire now and wait for dependents, or cascade now.
DELETION_MODES = ["deferred", "force"]


class DeletionRequestView(TypedDict):
    """A persisted deletion request and the graph it was approved with."""

    id: str
    target_type: str
    target_id: str
    mode: str
    phase: str
    diagnostic: str
    fingerprint: str
    can_cancel: bool
    released_at: datetime | None
    created_at: datetime
    updated_at: datetime
    children: dict[str, str]
    #: The approved graph; retries add their bookkeeping keys.
    approval: DeletionGraph


def can_cancel(plan: ImageDeletionRequest) -> bool:
    """Tell whether a request can still be undone: nothing released, not finished."""
    return not plan.released_at and not plan.children and plan.phase not in DONE


def _retry_failed_children(old: ImageDeletionRequest) -> None:
    """Reopen the failed leaves of a request that failed after its retries.

    A completed bounded retry series is a normal retryable failure. Keep the
    original dependency approval and completed children; a repeated delete
    request retries failed leaves.
    """
    failed = {
        key: task_id
        for key, task_id in old.children.items()
        if Task.objects.filter(pk=task_id, status="failed").exists()
    }
    for key in failed:
        resource_type, identity = key.split(":", 1)
        model = Workspace if resource_type == "workspace" else ImageInstance
        model.objects.filter(pk=identity, status="delete_failed").update(
            status="pending_deletion"
        )
    old.approval = {
        **old.approval,
        "retry_counts": {},
        "failed_children": old.approval.get("failed_children", [])
        + list(failed.values()),
    }
    old.children = {
        key: task_id for key, task_id in old.children.items() if key not in failed
    }
    old.phase, old.diagnostic = "waiting_inventory", ""
    old.save()


class DeletionRepository:
    """Approve, retire and cancel image deletion requests atomically."""

    @staticmethod
    def preview(target: DeletionTarget) -> DeletionGraph:
        """Read-only accurate graph; force is refused whenever blockers exist."""
        return DeletionGraphRepository.graph(target)

    @staticmethod
    def request(
        target: DeletionTarget,
        user: User | None,
        *,
        mode: str = "deferred",
        fingerprint: str = "",
    ) -> DeletionRequestView:
        """Retire immediately; approval and reservations commit together."""
        if mode not in DELETION_MODES:
            raise ConflictError("Mode must be deferred or force")
        with transaction.atomic():
            DeletionGraphRepository.lock_runners(target)
            old = (
                ImageDeletionRequest.objects.filter(
                    organization_id=target.organization_id,
                    target_type=target.kind,
                    target_id=target.target_id,
                )
                .exclude(phase__in=DONE)
                .first()
            )
            graph = DeletionGraphRepository.graph(target)
            if mode == "force" and (
                graph["blockers"] or fingerprint != graph["fingerprint"]
            ):
                raise ConflictError(
                    "Fresh unblocked preview and matching fingerprint required"
                )
            if old is None:
                plan = ImageDeletionRequest.objects.create(
                    organization_id=target.organization_id,
                    requested_by=user,
                    target_type=target.kind,
                    target_id=target.target_id,
                    mode=mode,
                    approval=graph,
                    fingerprint=fingerprint,
                )
                DeletionRepository._retire(plan, graph)
                return DeletionRepository.output(plan)
            if old.phase == "failed":
                _retry_failed_children(old)
            if mode == "force" and (
                old.phase == "reconfirmation_required"
                or (old.mode == "deferred" and not old.released_at)
            ):
                old.mode = "force"
                old.approval = graph
                old.fingerprint = fingerprint
                old.phase = "waiting_dependency"
                old.save()
                DeletionRepository._retire(old, graph)
            return DeletionRepository.output(old)

    @staticmethod
    def _retire(plan: ImageDeletionRequest, graph: DeletionGraph) -> None:
        jobs = DeletionGraphRepository.resolve(request_target(plan)).jobs
        image_ids = (
            graph["roots"]
            if plan.mode == "deferred"
            else [i["id"] for i in graph["images"]]
        )
        # Workspace -> image -> task order; runner serializes allocation paths.
        if plan.mode == "force":
            list(
                Workspace.objects.select_for_update()
                .filter(pk__in=[w["id"] for w in graph["workspaces"]])
                .order_by("id")
            )
        active = ImageDeletionRequest.objects.exclude(pk=plan.id).exclude(
            phase__in=DONE
        )
        for other in active:
            overlap = set(image_ids) & {
                key.split(":", 1)[1]
                for key in other.previous
                if key.startswith("image:")
            }
            if overlap:
                raise ConflictError(
                    "Image already reserved by another deletion request"
                )
        previous = dict(plan.previous)
        for image in (
            ImageInstance.objects.select_for_update()
            .filter(pk__in=image_ids)
            .order_by("id")
        ):
            key = "image:" + str(image.id)
            previous.setdefault(key, image.status)
            if image.status not in ["deleted", "deleting"]:
                image.status = "pending_deletion"
                image.delete_requested_at = timezone.now()
                image.save(update_fields=["status", "delete_requested_at"])
        for job in jobs:
            previous.setdefault("assignment:" + str(job.id), job.status)
            ImageBuildJob.objects.filter(pk=job.id).update(status="pending_deletion")
        if plan.target_type == "definition":
            definition = ImageDefinition.objects.get(pk=plan.target_id)
            previous.setdefault("definition:" + str(definition.id), definition.status)
            ImageDefinition.objects.filter(pk=definition.id).update(
                status="pending_deletion"
            )
        if plan.target_type == "captured_image":
            line = CapturedImage.objects.get(pk=plan.target_id)
            previous.setdefault("captured_image:" + str(line.id), line.status)
            CapturedImage.objects.filter(pk=line.id).update(status="pending_deletion")
        plan.previous = previous
        plan.save(update_fields=["previous"])

    @staticmethod
    def cancel(
        organization_id: uuid.UUID | None, request_id: uuid.UUID | str
    ) -> DeletionRequestView:
        """Cancel a request; possible only before releasing any physical child."""
        with transaction.atomic():
            plan = ImageDeletionRequest.objects.get(
                pk=request_id, organization_id=organization_id
            )
            DeletionGraphRepository.lock_runners(request_target(plan))
            plan = ImageDeletionRequest.objects.select_for_update().get(pk=plan.id)
            if plan.released_at or plan.children:
                raise ConflictError("Physical deletion has begun; no undo")
            if plan.phase not in DONE:
                jobs = _lock_reserved_jobs(plan)
                _restore_previous_states(plan)
                plan.phase = "cancelled"
                plan.diagnostic = ""
                plan.save()
                for job in jobs:
                    job.refresh_from_db()
                    ImageGenerationRepository.reconcile_assignment(job)
            return DeletionRepository.output(plan)

    @staticmethod
    def output(plan: ImageDeletionRequest) -> DeletionRequestView:
        """Stable API/MCP contract, with child task identities and idle diagnostics."""
        return {
            "id": str(plan.id),
            "target_type": plan.target_type,
            "target_id": str(plan.target_id),
            "mode": plan.mode,
            "phase": plan.phase,
            "diagnostic": plan.diagnostic,
            "fingerprint": plan.fingerprint,
            "can_cancel": can_cancel(plan),
            "released_at": plan.released_at,
            "created_at": plan.created_at,
            "updated_at": plan.updated_at,
            "children": plan.children,
            "approval": plan.approval,
        }

    @staticmethod
    def list(
        organization_id: uuid.UUID | None, request_id: uuid.UUID | None = None
    ) -> builtins.list[DeletionRequestView]:
        """List an owner's deletion requests, newest first, or one of them.

        Owner ``None`` lists the instance's requests.
        """
        rows = ImageDeletionRequest.objects.filter(
            organization_id=organization_id
        ).order_by("-created_at")
        if request_id:
            rows = rows.filter(pk=request_id)
        return [DeletionRepository.output(p) for p in rows]

    @staticmethod
    def list_for_runner(runner_id: uuid.UUID) -> builtins.list[DeletionRequestView]:
        """List every owner's requests that remove something on the runner."""
        return [
            request
            for request in map(
                DeletionRepository.output,
                ImageDeletionRequest.objects.order_by("-created_at"),
            )
            if any(
                item["runner_id"] == str(runner_id)
                for item in (
                    request["approval"].get("images", [])
                    + request["approval"].get("workspaces", [])
                )
            )
        ]


def _reserved_keys(plan: ImageDeletionRequest, prefix: str) -> list[str]:
    return [key.split(":", 1)[1] for key in plan.previous if key.startswith(prefix)]


def _lock_reserved_jobs(plan: ImageDeletionRequest) -> list[ImageBuildJob]:
    """Lock runner assignments: runner -> assignment -> image -> task order.

    This matches the build callbacks.
    """
    image_ids = _reserved_keys(plan, "image:")
    job_ids = set(_reserved_keys(plan, "assignment:")) | {
        str(identity)
        for identity in ImageInstance.objects.filter(
            pk__in=image_ids, build_job__isnull=False
        ).values_list("build_job_id", flat=True)
    }
    return list(
        ImageBuildJob.objects.select_for_update().filter(pk__in=job_ids).order_by("id")
    )


_RESERVED_MODELS: dict[
    str,
    type[ImageInstance]
    | type[ImageBuildJob]
    | type[ImageDefinition]
    | type[CapturedImage],
] = {
    "image": ImageInstance,
    "assignment": ImageBuildJob,
    "definition": ImageDefinition,
    "captured_image": CapturedImage,
}


def _restored_image_state(identity: str, state: str) -> str:
    """Never resurrect bytes: a finished creation decides the restored state."""
    if state not in ["building", "capturing"]:
        return state
    image = ImageInstance.objects.get(pk=identity)
    child = Task.objects.filter(pk=image.creating_task_id).first()
    if child and child.status == "completed":
        return "ready"
    if child and child.status == "failed":
        return "failed"
    return state


def _restore_previous_states(plan: ImageDeletionRequest) -> None:
    """Restore retired objects other live requests do not reserve.

    Never overwrite a later user/worker state or resurrect bytes.
    """
    reserved = {
        key
        for other in ImageDeletionRequest.objects.exclude(pk=plan.id).exclude(
            phase__in=DONE
        )
        for key in other.previous
    }
    for key, previous in plan.previous.items():
        if key in reserved:
            continue
        kind, identity = key.split(":", 1)
        state = (
            _restored_image_state(identity, previous) if kind == "image" else previous
        )
        _RESERVED_MODELS[kind].objects.filter(
            pk=identity, status="pending_deletion"
        ).update(status=state)
