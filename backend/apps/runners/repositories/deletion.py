"""Deletion approval: previews, fingerprint-approved requests and cancellation."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from apps.runners.models.images import (
    CapturedImage,
    ImageBuildJob,
    ImageDefinition,
    ImageDeletionRequest,
    ImageInstance,
)
from apps.runners.models.workspaces import Task, Workspace
from common.exceptions import ConflictError

from .deletion_graph import DONE, DeletionGraphRepository
from .image_generations import ImageGenerationRepository


class DeletionRepository:
    """Approve, retire and cancel image deletion requests atomically."""

    @staticmethod
    def preview(org_id, kind, target_id):
        """Read-only accurate graph; force is refused whenever blockers exist."""
        return DeletionGraphRepository.graph(org_id, kind, target_id)

    @staticmethod
    def request(org_id, user, kind, target_id, mode="deferred", fingerprint=""):
        """Retire immediately; approval and reservations commit together."""
        if mode not in ["deferred", "force"]:
            raise ConflictError("Mode must be deferred or force")
        with transaction.atomic():
            DeletionGraphRepository.lock_runners(org_id, kind, target_id)
            old = (
                ImageDeletionRequest.objects.filter(
                    organization_id=org_id, target_type=kind, target_id=target_id
                )
                .exclude(phase__in=DONE)
                .first()
            )
            graph = DeletionGraphRepository.graph(org_id, kind, target_id)
            if mode == "force" and (
                graph["blockers"] or fingerprint != graph["fingerprint"]
            ):
                raise ConflictError(
                    "Fresh unblocked preview and matching fingerprint required"
                )
            if old:
                if old.phase == "failed":
                    # A completed bounded retry series is a normal retryable
                    # failure. Keep the original dependency approval and completed
                    # children; a repeated delete request retries failed leaves.
                    failed = {
                        key: task_id
                        for key, task_id in old.children.items()
                        if Task.objects.filter(pk=task_id, status="failed").exists()
                    }
                    for key in failed:
                        resource_type, identity = key.split(":", 1)
                        model = (
                            Workspace if resource_type == "workspace" else ImageInstance
                        )
                        model.objects.filter(
                            pk=identity, status="delete_failed"
                        ).update(status="pending_deletion")
                    old.approval = {
                        **old.approval,
                        "retry_counts": {},
                        "failed_children": old.approval.get("failed_children", [])
                        + list(failed.values()),
                    }
                    old.children = {
                        key: task_id
                        for key, task_id in old.children.items()
                        if key not in failed
                    }
                    old.phase, old.diagnostic = "waiting_inventory", ""
                    old.save()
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
            plan = ImageDeletionRequest.objects.create(
                organization_id=org_id,
                requested_by=user,
                target_type=kind,
                target_id=target_id,
                mode=mode,
                approval=graph,
                fingerprint=fingerprint,
            )
            DeletionRepository._retire(plan, graph)
            return DeletionRepository.output(plan)

    @staticmethod
    def _retire(plan, graph) -> None:
        _, _roots, jobs = DeletionGraphRepository.target(
            plan.organization_id, plan.target_type, plan.target_id
        )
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
    def cancel(org_id, request_id):
        """Cancellation is possible only before releasing any physical child."""
        with transaction.atomic():
            plan = ImageDeletionRequest.objects.get(
                pk=request_id, organization_id=org_id
            )
            DeletionGraphRepository.lock_runners(
                org_id, plan.target_type, plan.target_id
            )
            plan = ImageDeletionRequest.objects.select_for_update().get(pk=plan.id)
            if plan.released_at or plan.children:
                raise ConflictError("Physical deletion has begun; no undo")
            if plan.phase not in DONE:
                # Runner -> assignment -> image -> task, matching build callbacks.
                image_ids = [
                    key.split(":", 1)[1]
                    for key in plan.previous
                    if key.startswith("image:")
                ]
                job_ids = {
                    key.split(":", 1)[1]
                    for key in plan.previous
                    if key.startswith("assignment:")
                } | {
                    str(identity)
                    for identity in ImageInstance.objects.filter(
                        pk__in=image_ids, build_job__isnull=False
                    ).values_list("build_job_id", flat=True)
                }
                jobs = list(
                    ImageBuildJob.objects.select_for_update()
                    .filter(pk__in=job_ids)
                    .order_by("id")
                )
                reserved = {
                    key
                    for other in ImageDeletionRequest.objects.exclude(
                        pk=plan.id
                    ).exclude(phase__in=DONE)
                    for key in other.previous
                }
                for key, state in plan.previous.items():
                    if key in reserved:
                        continue
                    kind, identity = key.split(":", 1)
                    model = {
                        "image": ImageInstance,
                        "assignment": ImageBuildJob,
                        "definition": ImageDefinition,
                        "captured_image": CapturedImage,
                    }[kind]
                    # Never overwrite a later user/worker state or resurrect bytes.
                    if kind == "image" and state in ["building", "capturing"]:
                        image = ImageInstance.objects.get(pk=identity)
                        child = Task.objects.filter(pk=image.creating_task_id).first()
                        if child and child.status == "completed":
                            state = "ready"
                        elif child and child.status == "failed":
                            state = "failed"
                    model.objects.filter(pk=identity, status="pending_deletion").update(
                        status=state
                    )
                plan.phase = "cancelled"
                plan.diagnostic = ""
                plan.save()
                for job in jobs:
                    job.refresh_from_db()
                    ImageGenerationRepository.reconcile_assignment(job)
            return DeletionRepository.output(plan)

    @staticmethod
    def output(plan):
        """Stable API/MCP contract, with child task identities and idle diagnostics."""
        return {
            "id": str(plan.id),
            "target_type": plan.target_type,
            "target_id": str(plan.target_id),
            "mode": plan.mode,
            "phase": plan.phase,
            "diagnostic": plan.diagnostic,
            "fingerprint": plan.fingerprint,
            "can_cancel": not plan.released_at
            and not plan.children
            and plan.phase not in DONE,
            "released_at": plan.released_at,
            "created_at": plan.created_at,
            "updated_at": plan.updated_at,
            "children": plan.children,
            "approval": plan.approval,
        }

    @staticmethod
    def list(org_id, request_id=None):
        rows = ImageDeletionRequest.objects.filter(organization_id=org_id).order_by(
            "-created_at"
        )
        if request_id:
            rows = rows.filter(pk=request_id)
        return [DeletionRepository.output(p) for p in rows]
