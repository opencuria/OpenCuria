"""Deletion targets and their dependency graph.

Edges point from a consumer to its dependency. Only reverse reachability from
image resources cascades: neither provenance nor shared dependency layers do.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TypedDict

from django.db.models import QuerySet
from django.utils import timezone

from apps.runners.domain.deletion import DeletionTarget
from apps.runners.models.images import (
    CapturedImage,
    ImageBuildJob,
    ImageDefinition,
    ImageDeletionRequest,
    ImageInstance,
)
from apps.runners.models.inventory import (
    InventoryEdge,
    InventoryResource,
    InventoryRuntime,
    InventorySnapshot,
)
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Task, Workspace
from apps.runners.repositories.locking import lock_runner
from common.exceptions import ConflictError, NotFoundError
from common.user_labels import owner_label

from .image_lines import ImageLineRepository

#: Phases of deletion requests that no longer reserve their graph.
DONE = ["completed", "cancelled"]
#: Inventory older than this no longer proves the physical graph.
INVENTORY_MAX_AGE = timedelta(minutes=5)
#: Task states of a creation that may still publish bytes.
LIVE_TASK_STATUSES = ["pending", "in_progress"]


class GraphEntity(TypedDict):
    """An image version or workspace the deletion removes."""

    id: str
    runner_id: str
    owner_id: str | None
    owner_label: str
    name: str


class GraphResource(TypedDict):
    """A physical runner resource inside the cascade."""

    key: str
    image_id: str | None
    workspace_id: str | None
    kind: str
    managed: bool
    aliases: list[str]


class GraphSnapshot(TypedDict):
    """The inventory snapshot that proved one runner's resources."""

    runner_id: str
    snapshot_id: int


class GraphCounts(TypedDict):
    """Number of images and workspaces the deletion removes."""

    images: int
    workspaces: int


class DeletionGraph(TypedDict):
    """Structural approval; observation times do not affect its fingerprint."""

    roots: list[str]
    images: list[GraphEntity]
    workspaces: list[GraphEntity]
    resources: list[GraphResource]
    edges: list[list[str]]
    pins: list[list[str]]
    blockers: list[str]
    snapshots: list[GraphSnapshot]
    counts: GraphCounts
    fingerprint: str


DeletionSubject = ImageInstance | ImageBuildJob | ImageDefinition | CapturedImage


def request_target(request: ImageDeletionRequest) -> DeletionTarget:
    """Return the target a stored deletion request approved."""
    return DeletionTarget(
        request.organization_id, request.target_type, request.target_id
    )


@dataclass(frozen=True)
class DeletionScope:
    """A resolved target with its root image versions and runner assignments."""

    subject: DeletionSubject
    images: list[ImageInstance]
    jobs: list[ImageBuildJob]

    @property
    def runner_ids(self) -> set[uuid.UUID]:
        """Runners whose graph rows the deletion reads or changes."""
        ids = {i.runner_id for i in self.images} | {j.runner_id for j in self.jobs}
        if not isinstance(self.subject, ImageDefinition):
            ids.add(self.subject.runner_id)
        return ids


_Resolved = tuple[
    DeletionSubject | None, QuerySet[ImageInstance], QuerySet[ImageBuildJob]
]


def _image_scope(target: DeletionTarget) -> _Resolved:
    subject = (
        ImageInstance.objects.select_related("runner")
        .filter(pk=target.target_id, runner__organization_id=target.organization_id)
        .first()
    )
    images = ImageInstance.objects.filter(pk=target.target_id)
    return subject, images, ImageBuildJob.objects.none()


def _assignment_scope(target: DeletionTarget) -> _Resolved:
    subject = (
        ImageBuildJob.objects.select_related("runner")
        .filter(pk=target.target_id, runner__organization_id=target.organization_id)
        .first()
    )
    images = ImageInstance.objects.filter(build_job_id=target.target_id)
    return subject, images, ImageBuildJob.objects.filter(pk=target.target_id)


def _definition_scope(target: DeletionTarget) -> _Resolved:
    subject = ImageDefinition.objects.filter(
        pk=target.target_id, organization_id=target.organization_id
    ).first()
    jobs = ImageBuildJob.objects.filter(
        image_definition_id=target.target_id,
        runner__organization_id=target.organization_id,
    )
    return subject, ImageInstance.objects.filter(build_job__in=jobs), jobs


def _captured_image_scope(target: DeletionTarget) -> _Resolved:
    subject = CapturedImage.objects.filter(
        pk=target.target_id, organization_id=target.organization_id
    ).first()
    # Versions already owned by another live request (e.g. retention) stay
    # with that request instead of conflicting with the line.
    reserved = ImageLineRepository.reserved_image_ids(
        exclude_target=(target.kind, target.target_id)
    )
    images = ImageInstance.objects.filter(captured_image_id=target.target_id).exclude(
        pk__in=reserved
    )
    return subject, images, ImageBuildJob.objects.none()


_SCOPES: dict[str, Callable[[DeletionTarget], _Resolved]] = {
    "image": _image_scope,
    "assignment": _assignment_scope,
    "definition": _definition_scope,
    "captured_image": _captured_image_scope,
}


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True)


def _entity(identity: str, row: ImageInstance | Workspace) -> GraphEntity:
    return {
        "id": identity,
        "runner_id": str(row.runner_id),
        "owner_id": str(row.created_by_id) if row.created_by_id else None,
        "owner_label": owner_label(row.created_by),
        "name": row.name,
    }


def _creation_is_live(image: ImageInstance) -> bool:
    return bool(
        image.creating_task_id
        and Task.objects.filter(
            pk=image.creating_task_id, status__in=LIVE_TASK_STATUSES
        ).exists()
    )


def _missing_root_is_absent(image: ImageInstance) -> bool:
    """Tell whether a root without inventory resource is proven absent.

    A missing ref is not proof of no artifact, except for failed versions.
    Never-issued failed placeholders are removed without bytes; a failed build
    whose task ended gets a runner delete command, which rescans and confirms
    the artifact is absent.
    """
    failed = image.status == "failed" or any(
        request.previous.get("image:" + str(image.id)) == "failed"
        for request in ImageDeletionRequest.objects.exclude(phase__in=DONE)
    )
    placeholder = not image.runner_ref and not image.creating_task_id
    build_ended = bool(
        image.runner_ref and image.creating_task_id and not _creation_is_live(image)
    )
    return failed and (placeholder or build_ended)


def _proven_scans(
    runner: Runner,
) -> tuple[InventorySnapshot, list[InventoryRuntime]] | None:
    """Return the latest complete, fresh inventory of an online runner."""
    latest = InventorySnapshot.objects.filter(runner=runner).order_by("-id").first()
    if latest is None:
        return None
    now = timezone.now()
    oldest = now - INVENTORY_MAX_AGE
    if not (
        runner.is_online
        and latest.complete
        and latest.session == runner.sid
        and latest.received_at > oldest
    ):
        return None
    scans = list(InventoryRuntime.objects.filter(snapshot=latest))
    if not scans or not all(
        scan.complete and oldest < scan.collected_at <= now for scan in scans
    ):
        return None
    return latest, scans


@dataclass
class _Scan:
    """One runtime scan of a runner: its resources and dependency edges."""

    runner_id: uuid.UUID
    resources: list[InventoryResource]
    edges: list[tuple[int, int]]
    by_id: dict[int, InventoryResource] = field(init=False)

    def __post_init__(self) -> None:
        self.by_id = {resource.id: resource for resource in self.resources}

    @classmethod
    def load(cls, runner_id: uuid.UUID, runtime: InventoryRuntime) -> _Scan:
        resources = list(runtime.resources.select_related("image", "workspace__runner"))
        edges = [
            (source, target)
            for source, target in InventoryEdge.objects.filter(
                source__runtime=runtime
            ).values_list("source_id", "target_id")
        ]
        return cls(runner_id, resources, edges)

    def key(self, resource: InventoryResource) -> str:
        return f"{self.runner_id}:qemu:{resource.physical_id}"

    def consumers(
        self, root_ids: set[uuid.UUID]
    ) -> tuple[set[int], list[Workspace], set[uuid.UUID]]:
        """Close the root resources over their consumers and pinning workspaces.

        Logical pins are consumers even when their physical identity is missing.
        """
        chosen = {r.id for r in self.resources if r.image_id in root_ids}
        while True:
            extra = {source for source, target in self.edges if target in chosen}
            selected = [self.by_id[x] for x in chosen]
            image_ids = {r.image_id for r in selected if r.image_id} | root_ids
            pinned = list(ImageLineRepository.pinning_workspaces(image_ids))
            workspace_ids = {w.id for w in pinned} | {
                r.workspace_id for r in selected if r.workspace_id
            }
            extra |= {r.id for r in self.resources if r.workspace_id in workspace_ids}
            if extra.issubset(chosen):
                return chosen, pinned, image_ids
            chosen |= extra


@dataclass
class _GraphBuilder:
    """Collect the cascade of a deletion target runner by runner."""

    organization_id: uuid.UUID
    roots: list[ImageInstance]
    blockers: list[str] = field(default_factory=list[str])
    snapshots: list[GraphSnapshot] = field(default_factory=list[GraphSnapshot])
    resources: list[GraphResource] = field(default_factory=list[GraphResource])
    edges: list[list[str]] = field(default_factory=list[list[str]])
    pins: list[list[str]] = field(default_factory=list[list[str]])
    images: dict[str, ImageInstance] = field(init=False)
    workspaces: dict[str, Workspace] = field(default_factory=dict[str, Workspace])

    def __post_init__(self) -> None:
        self.images = {str(image.id): image for image in self.roots}

    def add_runner(self, runner_id: uuid.UUID) -> None:
        runner = Runner.objects.get(pk=runner_id)
        proven = _proven_scans(runner)
        if proven is None:
            self.blockers.append("offline" if not runner.is_online else "inventory")
            return
        snapshot, runtimes = proven
        self.snapshots.append({"runner_id": str(runner_id), "snapshot_id": snapshot.id})
        for runtime in runtimes:
            self._add_scan(_Scan.load(runner_id, runtime))

    def _add_scan(self, scan: _Scan) -> None:
        root_ids = {i.id for i in self.roots if i.runner_id == scan.runner_id}
        for image in self.roots:
            if (
                image.id in root_ids
                and not any(r.image_id == image.id for r in scan.resources)
                and not _missing_root_is_absent(image)
            ):
                self.blockers.append("missing_image:" + str(image.id))
        chosen, pinned, image_ids = scan.consumers(root_ids)
        self._add_pins(scan, pinned, image_ids)
        for resource_id in chosen:
            resource = scan.by_id[resource_id]
            self._add_resource(scan, resource)
            self._add_dependencies(scan, resource, chosen)

    def _add_pins(
        self, scan: _Scan, pinned: list[Workspace], image_ids: set[uuid.UUID]
    ) -> None:
        for workspace in pinned:
            self.workspaces[str(workspace.id)] = workspace
            pin = (
                workspace.base_image_instance_id
                if workspace.base_image_instance_id in image_ids
                else workspace.pending_base_image_instance_id
            )
            self.pins.append([str(workspace.id), str(pin)])
            if not any(r.workspace_id == workspace.id for r in scan.resources):
                self.blockers.append("missing_workspace:" + str(workspace.id))

    def _add_resource(self, scan: _Scan, resource: InventoryResource) -> None:
        key = scan.key(resource)
        aliases = sorted(resource.aliases.values_list("reference", flat=True))
        self.resources.append(
            {
                "key": key,
                "image_id": str(resource.image_id) if resource.image_id else None,
                "workspace_id": (
                    str(resource.workspace_id) if resource.workspace_id else None
                ),
                "kind": resource.kind,
                "managed": resource.managed,
                "aliases": aliases,
            }
        )
        if (
            not resource.managed
            or resource.state == "unknown"
            or not (resource.image_id or resource.workspace_id)
        ):
            self.blockers.append("unknown_or_foreign:" + key)
        if resource.image_id:
            self._add_image_resource(scan, resource, key, aliases)
        if resource.workspace_id:
            if resource.workspace.runner.organization_id != self.organization_id:
                self.blockers.append("outside_org:" + key)
            self.workspaces[str(resource.workspace_id)] = resource.workspace

    def _add_image_resource(
        self, scan: _Scan, resource: InventoryResource, key: str, aliases: list[str]
    ) -> None:
        if (
            ImageInstance.objects.filter(
                runner_id=scan.runner_id,
                runner_ref__in=[resource.physical_id, *aliases],
            )
            .exclude(pk=resource.image_id)
            .exclude(status="deleted")
            .exists()
        ):
            self.blockers.append("ambiguous_shared_identity:" + key)
        if resource.image.runner.organization_id != self.organization_id:
            self.blockers.append("outside_org:" + key)
        self.images[str(resource.image_id)] = resource.image

    def _add_dependencies(
        self, scan: _Scan, resource: InventoryResource, chosen: set[int]
    ) -> None:
        """Fence cleanup on unknown dependencies; keep edges inside the graph.

        A dependency endpoint outside the managed graph is not deleted, but an
        unknown backing identity still fences cleanup.
        """
        for source, target in scan.edges:
            if source != resource.id:
                continue
            dependency = scan.by_id[target]
            if (
                not dependency.managed
                or dependency.kind == "unknown"
                or dependency.state == "unknown"
            ):
                self.blockers.append("unknown_dependency:" + dependency.physical_id)
            if target in chosen:
                self.edges.append([scan.key(resource), scan.key(dependency)])

    def build(self) -> DeletionGraph:
        for image in self.images.values():
            if _creation_is_live(image):
                self.blockers.append("publication_pending:" + str(image.id))
        images = sorted(
            (_entity(k, i) for k, i in self.images.items()), key=lambda x: x["id"]
        )
        workspaces = sorted(
            (_entity(k, w) for k, w in self.workspaces.items()), key=lambda x: x["id"]
        )
        graph: DeletionGraph = {
            "roots": sorted(str(i.id) for i in self.roots),
            "images": images,
            "workspaces": workspaces,
            "resources": sorted(self.resources, key=_canonical),
            "edges": sorted(self.edges, key=_canonical),
            "pins": sorted(self.pins, key=_canonical),
            "blockers": sorted(self.blockers, key=_canonical),
            "snapshots": self.snapshots,
            "counts": {"images": len(images), "workspaces": len(workspaces)},
            "fingerprint": "",
        }
        graph["fingerprint"] = _fingerprint(graph)
        return graph


def _fingerprint(graph: DeletionGraph) -> str:
    """Digest the structure; names, labels and observations stay outside."""

    def identity(entity: GraphEntity) -> dict[str, str | None]:
        return {
            "id": entity["id"],
            "runner_id": entity["runner_id"],
            "owner_id": entity["owner_id"],
        }

    structural = {
        "roots": graph["roots"],
        "images": [identity(i) for i in graph["images"]],
        "workspaces": [identity(w) for w in graph["workspaces"]],
        "resources": graph["resources"],
        "edges": graph["edges"],
        "pins": graph["pins"],
        "blockers": graph["blockers"],
    }
    return hashlib.sha256(_canonical(structural).encode()).hexdigest()


class DeletionGraphRepository:
    """Resolve deletion targets, their cascade graph and the runners to lock."""

    @staticmethod
    def has_physical_dependency_cycle(graph: DeletionGraph) -> bool:
        """Prove a cycle only inside an otherwise complete physical graph."""
        if graph["blockers"] or not graph["snapshots"]:
            return False
        nodes = {resource["key"] for resource in graph["resources"]}
        outgoing: dict[str, set[str]] = {key: set() for key in nodes}
        incoming = dict.fromkeys(nodes, 0)
        for source, target in graph["edges"]:
            if source not in nodes or target not in nodes:
                return False  # An incomplete graph is not a cycle proof.
            if target not in outgoing[source]:
                outgoing[source].add(target)
                incoming[target] += 1
        leaves = [key for key, count in incoming.items() if count == 0]
        visited = 0
        while leaves:
            current = leaves.pop()
            visited += 1
            for dependency in outgoing[current]:
                incoming[dependency] -= 1
                if incoming[dependency] == 0:
                    leaves.append(dependency)
        return visited != len(nodes)

    @staticmethod
    def resolve(target: DeletionTarget) -> DeletionScope:
        """Resolve only same-organization targets (global recipes are read-only)."""
        scope = _SCOPES.get(target.kind)
        if scope is None:
            raise ConflictError("Unknown deletion target type")
        subject, images, jobs = scope(target)
        if subject is None:
            raise NotFoundError("Deletion target", str(target.target_id))
        return DeletionScope(
            subject, list(images.exclude(status="deleted")), list(jobs)
        )

    @staticmethod
    def graph(target: DeletionTarget) -> DeletionGraph:
        """Return structural approval; observation times do not affect its digest."""
        scope = DeletionGraphRepository.resolve(target)
        builder = _GraphBuilder(target.organization_id, scope.images)
        for runner_id in sorted(scope.runner_ids, key=str):
            builder.add_runner(runner_id)
        return builder.build()

    @staticmethod
    def lock_runners(target: DeletionTarget) -> None:
        """Lock every runner of the target's graph in a stable order."""
        for runner_id in sorted(DeletionGraphRepository.resolve(target).runner_ids):
            lock_runner(runner_id)
