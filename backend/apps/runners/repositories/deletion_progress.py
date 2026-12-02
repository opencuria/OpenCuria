"""Deletion progress: graph reservations and evidence-gated child allocation."""

from __future__ import annotations

import uuid

import structlog
from django.db import transaction
from django.utils import timezone

from apps.runners.models.images import (
    ImageBuildJob,
    ImageDefinition,
    ImageDeletionRequest,
    ImageInstance,
)
from apps.runners.models.inventory import InventoryResource, InventorySnapshot
from apps.runners.models.workspaces import LifecycleCommand, Task, Workspace
from apps.runners.repositories.locking import lock_runner
from common.generated import realtime_runner as runner_events

from .deletion_graph import DONE, DeletionGraphRepository
from .image_lines import ImageLineRepository
from .lifecycle import OperationRepository, TaskRepository

#: Statuses of image resources that no longer exist.
TERMINAL = ["deleted", "removed"]


class DeletionProgressRepository:
    """Advance approved deletions one evidence-gated child task at a time."""

    @staticmethod
    def tick() -> None:
        """Independent progression; waiting creates no Task and no busy spinner."""
        for identity in ImageDeletionRequest.objects.exclude(
            phase__in=DONE
        ).values_list("id", flat=True):
            try:
                DeletionProgressRepository.advance(identity)
            except Exception:
                structlog.get_logger(__name__).exception(
                    "deletion_advance_failed", request_id=str(identity)
                )

    @staticmethod
    def advance(identity) -> None:
        with transaction.atomic():
            plan = ImageDeletionRequest.objects.get(pk=identity)
            DeletionGraphRepository.lock_runners(
                plan.organization_id, plan.target_type, plan.target_id
            )
            plan = ImageDeletionRequest.objects.select_for_update().get(pk=identity)
            if plan.phase in DONE:
                return
            graph = DeletionGraphRepository.graph(
                plan.organization_id, plan.target_type, plan.target_id
            )

            def wait(phase, diagnostic) -> None:
                plan.phase, plan.diagnostic = phase, diagnostic
                plan.save(update_fields=["phase", "diagnostic", "updated_at"])

            # Consume exact terminal child results, never storage absence alone.
            for key, task_id in plan.children.items():
                task = Task.objects.get(pk=task_id)
                if task.status == "failed":
                    command = LifecycleCommand.objects.get(task=task)
                    counts = plan.approval.get("retry_counts", {})
                    if (
                        command.phase in {"result", "disposed"}
                        and counts.get(key, 0) < 2
                    ):
                        # Only a finished runner failure, never a timeout/ambiguous
                        # handler, permits bounded new execution identities.
                        kind, pk = key.split(":", 1)
                        model = Workspace if kind == "workspace" else ImageInstance
                        model.objects.filter(pk=pk, status="delete_failed").update(
                            status="pending_deletion"
                        )
                        counts[key] = counts.get(key, 0) + 1
                        history = [
                            *plan.approval.get("failed_children", []),
                            str(task.id),
                        ]
                        plan.approval = {
                            **plan.approval,
                            "retry_counts": counts,
                            "failed_children": history,
                        }
                        plan.children = {
                            k: v for k, v in plan.children.items() if k != key
                        }
                        plan.save(update_fields=["children", "approval"])
                        wait(
                            "waiting_inventory",
                            "Finished failure; bounded retry waits for fresh inventory",
                        )
                    elif command.phase in {"result", "disposed"}:
                        wait(
                            "failed",
                            "Deletion failed after three attempts. Retry deletion "
                            "after resolving the runner or storage error: "
                            + task.error,
                        )
                    elif command.phase == "attention_required":
                        wait("attention_required", task.error)
                    else:
                        wait(
                            "intervention",
                            "Child failure requires exact runtime reconciliation: "
                            + task.error,
                        )
                    return
                if task.status != "completed":
                    command = LifecycleCommand.objects.get(task=task)
                    if command.deliveries or command.heartbeat_at:
                        wait("executing", "Waiting for task-bound removal confirmation")
                        return
                    # A never-delivered child may be held while reconfirmed new
                    # leaves are removed. Retain its exact identity for reuse.
                    continue
                kind, pk = key.split(":", 1)
                model = Workspace if kind == "workspace" else ImageInstance
                if not model.objects.filter(pk=pk, status__in=TERMINAL).exists():
                    wait(
                        "attention_required",
                        "Removal succeeded without its matching resource tombstone. "
                        "An administrator must repair the inconsistent resource "
                        "record; OpenCuria will verify it again automatically.",
                    )
                    return
            for task_id in [
                *plan.children.values(),
                *plan.approval.get("failed_children", []),
            ]:
                task = Task.objects.get(pk=task_id)
                if not task.completed_at:
                    continue
                scan_ids = [
                    s["snapshot_id"]
                    for s in graph["snapshots"]
                    if s["runner_id"] == str(task.runner_id)
                ]
                if (
                    scan_ids
                    and InventorySnapshot.objects.get(pk=scan_ids[0]).received_at
                    <= task.completed_at
                ):
                    wait("waiting_inventory", "Fresh post-removal inventory required")
                    return
            for key, child_id in plan.children.items():
                if Task.objects.get(pk=child_id).status != "completed":
                    continue
                kind, pk = key.split(":", 1)

                for snapshot in graph["snapshots"]:
                    lookup = {"workspace_id" if kind == "workspace" else "image_id": pk}
                    if InventoryResource.objects.filter(
                        runtime__snapshot_id=snapshot["snapshot_id"], **lookup
                    ).exists():
                        wait(
                            "intervention",
                            "Confirmed removal still present in actual inventory",
                        )
                        return
            if graph["blockers"]:
                phase = (
                    "waiting_offline"
                    if "offline" in graph["blockers"]
                    else "waiting_inventory"
                )
                wait(phase, "; ".join(graph["blockers"]))
                return
            if DeletionGraphRepository.has_physical_dependency_cycle(graph):
                wait(
                    "attention_required",
                    "Complete runner inventory proves a physical dependency cycle. "
                    "Repair the backing chain on the runner; OpenCuria will check "
                    "again automatically. The request can be cancelled before "
                    "deletion has started.",
                )
                return
            if plan.mode == "force":
                completed = {
                    k
                    for k, v in plan.children.items()
                    if Task.objects.get(pk=v).status == "completed"
                }
                approved_resources = [
                    r
                    for r in plan.approval["resources"]
                    if (
                        "image:" + str(r["image_id"]) not in completed
                        and "workspace:" + str(r["workspace_id"]) not in completed
                    )
                ]
                keys = {r["key"] for r in approved_resources}
                expected = {k: plan.approval[k] for k in ["resources", "edges", "pins"]}
                expected["resources"] = approved_resources
                expected["edges"] = [
                    e for e in expected["edges"] if all(x in keys for x in e)
                ]
                expected["pins"] = [
                    p
                    for p in expected["pins"]
                    if "workspace:" + p[0] not in completed
                    and "image:" + p[1] not in completed
                ]
                if any(graph[k] != expected[k] for k in expected):
                    wait(
                        "reconfirmation_required",
                        "Physical graph or logical pins changed; new preview required",
                    )
                    return
            elif graph["workspaces"] or {i["id"] for i in graph["images"]} - set(
                graph["roots"]
            ):
                wait(
                    "waiting_dependency", "Dependents retained until confirmed removal"
                )
                return
            images = (
                {i["id"] for i in graph["images"]}
                if plan.mode == "force"
                else set(graph["roots"])
            )
            workspaces = (
                {w["id"] for w in graph["workspaces"]}
                if plan.mode == "force"
                else set()
            )
            if not images and not workspaces:
                _, _, jobs = DeletionGraphRepository.target(
                    plan.organization_id, plan.target_type, plan.target_id
                )
                ImageBuildJob.objects.filter(pk__in=[j.id for j in jobs]).update(
                    status="deleted", delete_confirmed_at=timezone.now()
                )
                if plan.target_type == "definition":
                    ImageDefinition.objects.filter(pk=plan.target_id).update(
                        status="deleted"
                    )
                if plan.target_type == "captured_image":
                    ImageLineRepository.finalize_captured(plan.target_id)
                wait("completed", "")
                return
            # Allocate one leaf, then demand a subsequent complete scan before
            # allocating the next. Multiple physical resources can name one ws.
            resources = {
                r["key"]: (
                    "workspace:" + r["workspace_id"]
                    if r["workspace_id"]
                    else "image:" + r["image_id"]
                )
                for r in graph["resources"]
            }
            blocked = {
                resources[b] for a, b in graph["edges"] if resources[a] != resources[b]
            }
            blocked |= {"image:" + image for ws, image in graph["pins"]}
            candidates = sorted(
                ["workspace:" + w for w in workspaces] + ["image:" + i for i in images],
                key=lambda x: (not x.startswith("workspace:"), x),
            )
            for key in candidates:
                if key in blocked:
                    continue
                if key in plan.children:
                    wait(
                        "executing",
                        "Reusing prepared child after prerequisite confirmation",
                    )
                    return
                kind, pk = key.split(":", 1)
                ws = (
                    Workspace.objects.select_for_update()
                    .select_related("runner")
                    .get(pk=pk)
                    if kind == "workspace"
                    else None
                )
                image = (
                    ImageInstance.objects.select_for_update()
                    .select_related("runner")
                    .get(pk=pk)
                    if kind == "image"
                    else None
                )
                obj = ws or image
                if ws and ws.current_task_id:
                    wait(
                        "waiting_dependency",
                        "Workspace has unresolved lifecycle operation",
                    )
                    return
                if (
                    image
                    and image.creating_task_id
                    and Task.objects.filter(
                        pk=image.creating_task_id, status__in=["pending", "in_progress"]
                    ).exists()
                ):
                    wait("waiting_dependency", "Image publication still unresolved")
                    return
                # Refuse stale scans predating our own previous confirmed removal.
                for task_id in plan.children.values():
                    task = Task.objects.get(pk=task_id)
                    if not task.completed_at:
                        continue
                    scan_ids = [
                        s["snapshot_id"]
                        for s in graph["snapshots"]
                        if s["runner_id"] == str(task.runner_id)
                    ]
                    if (
                        scan_ids
                        and InventorySnapshot.objects.get(pk=scan_ids[0]).received_at
                        <= task.completed_at
                    ):
                        wait(
                            "waiting_inventory", "Fresh post-removal inventory required"
                        )
                        return
                if (
                    image
                    and not image.runner_ref
                    and not image.creating_task_id
                    and plan.previous.get(key) == "failed"
                ):
                    ImageInstance.objects.filter(pk=image.id).update(
                        status="deleted", delete_confirmed_at=timezone.now()
                    )
                    wait(
                        "waiting_inventory",
                        "Never-created placeholder retired without physical command",
                    )
                    return
                task = TaskRepository.create(
                    task_id=uuid.uuid4(),
                    runner=obj.runner,
                    task_type="remove_workspace" if ws else "delete_image",
                    workspace=ws,
                )
                payload = {"task_id": str(task.id)}
                if ws:
                    payload["workspace_id"] = str(ws.id)
                    Workspace.objects.filter(pk=ws.id).update(status="deleting")
                else:
                    payload.update(
                        image_instance_id=str(image.id),
                        image_ref=image.runner_ref,
                    )
                    ImageInstance.objects.filter(pk=image.id).update(
                        status="deleting", deleting_task=task
                    )
                OperationRepository.prepare(
                    str(task.id),
                    runner_events.TASK_REMOVE_WORKSPACE
                    if ws
                    else runner_events.TASK_DELETE_IMAGE_INSTANCE,
                    payload,
                )
                plan.children = {**plan.children, key: str(task.id)}
                plan.released_at = plan.released_at or timezone.now()
                plan.phase = "executing"
                plan.diagnostic = ""
                plan.save()
                return
            wait("intervention", "Cyclic or unresolved physical dependencies")

    @staticmethod
    def delivery_allowed(task_id):
        """Recheck graph/freshness at every outbox release."""
        task = Task.objects.get(pk=task_id)
        with transaction.atomic():
            lock_runner(task.runner_id)
            plan = next(
                (
                    p
                    for p in ImageDeletionRequest.objects.exclude(phase__in=DONE)
                    if str(task_id) in p.children.values()
                ),
                None,
            )
            if plan is None:
                return True  # Other lifecycle commands retain existing policy.
            graph = DeletionGraphRepository.graph(
                plan.organization_id, plan.target_type, plan.target_id
            )
            if graph["blockers"]:
                return False
            resources_by_key = {
                r["key"]: (
                    "workspace:" + r["workspace_id"]
                    if r["workspace_id"]
                    else "image:" + str(r["image_id"])
                )
                for r in graph["resources"]
            }
            blocked = {
                resources_by_key[b]
                for a, b in graph["edges"]
                if resources_by_key[a] != resources_by_key[b]
            }
            blocked |= {"image:" + i for w, i in graph["pins"]}
            child_key = next(k for k, v in plan.children.items() if v == str(task_id))
            if plan.mode == "deferred":
                return not graph["workspaces"] and not (
                    {i["id"] for i in graph["images"]} - set(graph["roots"])
                )
            completed = {
                k
                for k, v in plan.children.items()
                if Task.objects.get(pk=v).status == "completed"
            }
            resources = [
                r
                for r in plan.approval["resources"]
                if "image:" + str(r["image_id"]) not in completed
                and "workspace:" + str(r["workspace_id"]) not in completed
            ]
            keys = {r["key"] for r in resources}
            edges = [e for e in plan.approval["edges"] if all(k in keys for k in e)]
            pins = [
                p
                for p in plan.approval["pins"]
                if "workspace:" + p[0] not in completed
                and "image:" + p[1] not in completed
            ]
            if (
                graph["resources"] != resources
                or graph["edges"] != edges
                or graph["pins"] != pins
            ):
                plan.phase = "reconfirmation_required"
                plan.diagnostic = "Graph changed before delivery; command withheld"
                plan.save(update_fields=["phase", "diagnostic"])
                return False
            return child_key not in blocked
