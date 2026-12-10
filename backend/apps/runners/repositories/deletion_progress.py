"""Deletion progress: graph reservations and evidence-gated child allocation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import structlog
from django.db import transaction
from django.utils import timezone

from apps.runners.domain.deletion import DeletionGraph, GraphResource
from apps.runners.enums import TaskType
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

from .deletion_graph import (
    DONE,
    LIVE_TASK_STATUSES,
    DeletionGraphRepository,
    request_target,
)
from .image_lines import ImageLineRepository
from .lifecycle import NewTask, OperationRepository, TaskRepository

log = structlog.get_logger(__name__)

#: Statuses of image resources that no longer exist.
TERMINAL = ["deleted", "removed"]
#: Command phases of a child whose runner failure is final.
FINISHED_PHASES = {"result", "disposed"}
#: Runner failures retried per child before the request fails.
MAX_CHILD_RETRIES = 2


def _model_of(key: str) -> type[Workspace] | type[ImageInstance]:
    return Workspace if key.startswith("workspace:") else ImageInstance


def _completed_children(plan: ImageDeletionRequest) -> set[str]:
    return {
        key
        for key, task_id in plan.children.items()
        if Task.objects.get(pk=task_id).status == "completed"
    }


@dataclass(frozen=True)
class _PhysicalGraph:
    """The resources, edges and pins a force deletion compares."""

    resources: list[GraphResource]
    edges: list[list[str]]
    pins: list[list[str]]

    @classmethod
    def remaining(cls, plan: ImageDeletionRequest) -> _PhysicalGraph:
        """Return the approved graph without the children already removed."""
        completed = _completed_children(plan)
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
            if "workspace:" + p[0] not in completed and "image:" + p[1] not in completed
        ]
        return cls(resources, edges, pins)

    def matches(self, graph: DeletionGraph) -> bool:
        return (
            graph["resources"] == self.resources
            and graph["edges"] == self.edges
            and graph["pins"] == self.pins
        )


def _blocked_keys(graph: DeletionGraph) -> set[str]:
    """Children that still have a dependent inside the graph or a pin."""
    owners = {
        r["key"]: (
            "workspace:" + r["workspace_id"]
            if r["workspace_id"]
            else "image:" + str(r["image_id"])
        )
        for r in graph["resources"]
    }
    blocked = {owners[b] for a, b in graph["edges"] if owners[a] != owners[b]}
    return blocked | {"image:" + image for _workspace, image in graph["pins"]}


def _has_dependents(graph: DeletionGraph) -> bool:
    return bool(graph["workspaces"]) or bool(
        {i["id"] for i in graph["images"]} - set(graph["roots"])
    )


class _Progress:
    """One evidence-gated step of a locked deletion request."""

    def __init__(self, plan: ImageDeletionRequest, graph: DeletionGraph) -> None:
        self.plan = plan
        self.graph = graph

    def park(self, phase: str, diagnostic: str) -> bool:
        """Record why the request waits; always True so steps can stop."""
        self.plan.phase, self.plan.diagnostic = phase, diagnostic
        self.plan.save(update_fields=["phase", "diagnostic", "updated_at"])
        return True

    def run(self) -> None:
        steps = (
            self.consume_children,
            self.require_fresh_inventory,
            self.confirm_removals,
            self.check_graph,
            self.check_dependents,
            self.finish_or_release,
        )
        for step in steps:
            if step():
                return

    def consume_children(self) -> bool:
        """Consume exact terminal child results, never storage absence alone."""
        for key, task_id in self.plan.children.items():
            task = Task.objects.get(pk=task_id)
            if task.status == "failed":
                return self._consume_failure(key, task)
            if task.status != "completed":
                command = LifecycleCommand.objects.get(task=task)
                if command.deliveries or command.heartbeat_at:
                    return self.park(
                        "executing", "Waiting for task-bound removal confirmation"
                    )
                # A never-delivered child may be held while reconfirmed new
                # leaves are removed. Retain its exact identity for reuse.
                continue
            pk = key.split(":", 1)[1]
            if not _model_of(key).objects.filter(pk=pk, status__in=TERMINAL).exists():
                return self.park(
                    "attention_required",
                    "Removal succeeded without its matching resource tombstone. "
                    "An administrator must repair the inconsistent resource "
                    "record; OpenCuria will verify it again automatically.",
                )
        return False

    def _consume_failure(self, key: str, task: Task) -> bool:
        command = LifecycleCommand.objects.get(task=task)
        counts = self.plan.approval.get("retry_counts", {})
        if command.phase in FINISHED_PHASES and counts.get(key, 0) < MAX_CHILD_RETRIES:
            # Only a finished runner failure, never a timeout/ambiguous
            # handler, permits bounded new execution identities.
            self._retry_child(key, task, counts)
            return self.park(
                "waiting_inventory",
                "Finished failure; bounded retry waits for fresh inventory",
            )
        if command.phase in FINISHED_PHASES:
            return self.park(
                "failed",
                "Deletion failed after three attempts. Retry deletion "
                "after resolving the runner or storage error: " + task.error,
            )
        if command.phase == "attention_required":
            return self.park("attention_required", task.error)
        return self.park(
            "intervention",
            "Child failure requires exact runtime reconciliation: " + task.error,
        )

    def _retry_child(self, key: str, task: Task, counts: dict[str, int]) -> None:
        pk = key.split(":", 1)[1]
        _model_of(key).objects.filter(pk=pk, status="delete_failed").update(
            status="pending_deletion"
        )
        counts[key] = counts.get(key, 0) + 1
        history = [*self.plan.approval.get("failed_children", []), str(task.id)]
        self.plan.approval = {
            **self.plan.approval,
            "retry_counts": counts,
            "failed_children": history,
        }
        self.plan.children = {k: v for k, v in self.plan.children.items() if k != key}
        self.plan.save(update_fields=["children", "approval"])

    def _stale_scan(self, task_ids: list[str]) -> bool:
        """Refuse scans predating a confirmed removal of these children."""
        for task_id in task_ids:
            task = Task.objects.get(pk=task_id)
            if not task.completed_at:
                continue
            scan_ids = [
                s["snapshot_id"]
                for s in self.graph["snapshots"]
                if s["runner_id"] == str(task.runner_id)
            ]
            if (
                scan_ids
                and InventorySnapshot.objects.get(pk=scan_ids[0]).received_at
                <= task.completed_at
            ):
                return self.park(
                    "waiting_inventory", "Fresh post-removal inventory required"
                )
        return False

    def require_fresh_inventory(self) -> bool:
        return self._stale_scan(
            [
                *self.plan.children.values(),
                *self.plan.approval.get("failed_children", []),
            ]
        )

    def confirm_removals(self) -> bool:
        for key, child_id in self.plan.children.items():
            if Task.objects.get(pk=child_id).status != "completed":
                continue
            kind, pk = key.split(":", 1)
            lookup = {"workspace_id" if kind == "workspace" else "image_id": pk}
            for snapshot in self.graph["snapshots"]:
                if InventoryResource.objects.filter(
                    runtime__snapshot_id=snapshot["snapshot_id"], **lookup
                ).exists():
                    return self.park(
                        "intervention",
                        "Confirmed removal still present in actual inventory",
                    )
        return False

    def check_graph(self) -> bool:
        blockers = self.graph["blockers"]
        if blockers:
            phase = "waiting_offline" if "offline" in blockers else "waiting_inventory"
            return self.park(phase, "; ".join(blockers))
        if DeletionGraphRepository.has_physical_dependency_cycle(self.graph):
            return self.park(
                "attention_required",
                "Complete runner inventory proves a physical dependency cycle. "
                "Repair the backing chain on the runner; OpenCuria will check "
                "again automatically. The request can be cancelled before "
                "deletion has started.",
            )
        return False

    def check_dependents(self) -> bool:
        if self.plan.mode == "force":
            if not _PhysicalGraph.remaining(self.plan).matches(self.graph):
                return self.park(
                    "reconfirmation_required",
                    "Physical graph or logical pins changed; new preview required",
                )
            return False
        if _has_dependents(self.graph):
            return self.park(
                "waiting_dependency", "Dependents retained until confirmed removal"
            )
        return False

    def finish_or_release(self) -> bool:
        force = self.plan.mode == "force"
        images = (
            {i["id"] for i in self.graph["images"]}
            if force
            else set(self.graph["roots"])
        )
        workspaces = (
            {w["id"] for w in self.graph["workspaces"]} if force else set[str]()
        )
        if not images and not workspaces:
            return self._complete()
        # Allocate one leaf, then demand a subsequent complete scan before
        # allocating the next. Multiple physical resources can name one ws.
        blocked = _blocked_keys(self.graph)
        candidates = sorted(
            ["workspace:" + w for w in workspaces] + ["image:" + i for i in images],
            key=lambda x: (not x.startswith("workspace:"), x),
        )
        for key in candidates:
            if key not in blocked:
                return self._release(key)
        return self.park("intervention", "Cyclic or unresolved physical dependencies")

    def _complete(self) -> bool:
        scope = DeletionGraphRepository.resolve(request_target(self.plan))
        ImageBuildJob.objects.filter(pk__in=[j.id for j in scope.jobs]).update(
            status="deleted", delete_confirmed_at=timezone.now()
        )
        if self.plan.target_type == "definition":
            ImageDefinition.objects.filter(pk=self.plan.target_id).update(
                status="deleted"
            )
        if self.plan.target_type == "captured_image":
            ImageLineRepository.finalize_captured(self.plan.target_id)
        return self.park("completed", "")

    def _release(self, key: str) -> bool:
        if key in self.plan.children:
            return self.park(
                "executing", "Reusing prepared child after prerequisite confirmation"
            )
        kind, pk = key.split(":", 1)
        if kind == "workspace":
            workspace = (
                Workspace.objects.select_for_update()
                .select_related("runner")
                .get(pk=pk)
            )
            if workspace.current_task_id:
                return self.park(
                    "waiting_dependency", "Workspace has unresolved lifecycle operation"
                )
            return self._stale_scan(
                list(self.plan.children.values())
            ) or self._remove_workspace(key, workspace)
        image = (
            ImageInstance.objects.select_for_update()
            .select_related("runner")
            .get(pk=pk)
        )
        if (
            image.creating_task_id
            and Task.objects.filter(
                pk=image.creating_task_id, status__in=LIVE_TASK_STATUSES
            ).exists()
        ):
            return self.park("waiting_dependency", "Image publication still unresolved")
        return self._stale_scan(
            list(self.plan.children.values())
        ) or self._delete_image(key, image)

    def _remove_workspace(self, key: str, workspace: Workspace) -> bool:
        task = TaskRepository.create(
            NewTask(
                task_id=uuid.uuid4(),
                runner=workspace.runner,
                task_type=TaskType.REMOVE_WORKSPACE,
                workspace=workspace,
            )
        )
        Workspace.objects.filter(pk=workspace.id).update(status="deleting")
        OperationRepository.prepare(
            str(task.id),
            runner_events.TASK_REMOVE_WORKSPACE,
            {"task_id": str(task.id), "workspace_id": str(workspace.id)},
        )
        return self._executing(key, task)

    def _delete_image(self, key: str, image: ImageInstance) -> bool:
        if (
            not image.runner_ref
            and not image.creating_task_id
            and self.plan.previous.get(key) == "failed"
        ):
            ImageInstance.objects.filter(pk=image.id).update(
                status="deleted", delete_confirmed_at=timezone.now()
            )
            return self.park(
                "waiting_inventory",
                "Never-created placeholder retired without physical command",
            )
        task = TaskRepository.create(
            NewTask(
                task_id=uuid.uuid4(),
                runner=image.runner,
                task_type=TaskType.DELETE_IMAGE,
            )
        )
        ImageInstance.objects.filter(pk=image.id).update(
            status="deleting", deleting_task=task
        )
        OperationRepository.prepare(
            str(task.id),
            runner_events.TASK_DELETE_IMAGE_INSTANCE,
            {
                "task_id": str(task.id),
                "image_instance_id": str(image.id),
                "image_ref": image.runner_ref,
            },
        )
        return self._executing(key, task)

    def _executing(self, key: str, task: Task) -> bool:
        self.plan.children = {**self.plan.children, key: str(task.id)}
        self.plan.released_at = self.plan.released_at or timezone.now()
        self.plan.phase = "executing"
        self.plan.diagnostic = ""
        self.plan.save()
        return True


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
                # Loop boundary: one broken request must not stall the others.
                log.exception(
                    "deletion_advance_failed",
                    request_id=str(identity),
                    secret_safe=True,
                )

    @staticmethod
    def advance(identity: uuid.UUID) -> None:
        """Take the next evidence-gated step of one deletion request."""
        with transaction.atomic():
            plan = ImageDeletionRequest.objects.get(pk=identity)
            target = request_target(plan)
            DeletionGraphRepository.lock_runners(target)
            plan = ImageDeletionRequest.objects.select_for_update().get(pk=identity)
            if plan.phase in DONE:
                return
            _Progress(plan, DeletionGraphRepository.graph(target)).run()

    @staticmethod
    def delivery_allowed(task_id: uuid.UUID | str) -> bool:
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
            graph = DeletionGraphRepository.graph(request_target(plan))
            if graph["blockers"]:
                return False
            child_key = next(k for k, v in plan.children.items() if v == str(task_id))
            if plan.mode == "deferred":
                return not _has_dependents(graph)
            if not _PhysicalGraph.remaining(plan).matches(graph):
                plan.phase = "reconfirmation_required"
                plan.diagnostic = "Graph changed before delivery; command withheld"
                plan.save(update_fields=["phase", "diagnostic"])
                return False
            return child_key not in _blocked_keys(graph)
