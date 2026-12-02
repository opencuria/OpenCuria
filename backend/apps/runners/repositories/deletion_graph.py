"""Deletion targets and their dependency graph.

Edges point from a consumer to its dependency. Only reverse reachability from
image resources cascades: neither provenance nor shared dependency layers do.
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta

from django.utils import timezone

from apps.runners.models.images import (
    CapturedImage,
    ImageBuildJob,
    ImageDefinition,
    ImageDeletionRequest,
    ImageInstance,
)
from apps.runners.models.inventory import (
    InventoryEdge,
    InventoryRuntime,
    InventorySnapshot,
)
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Task
from apps.runners.repositories.locking import lock_runner
from common.exceptions import ConflictError, NotFoundError
from common.user_labels import owner_label

from .image_lines import ImageLineRepository

#: Phases of deletion requests that no longer reserve their graph.
DONE = ["completed", "cancelled"]


class DeletionGraphRepository:
    """Resolve deletion targets, their cascade graph and the runners to lock."""

    @staticmethod
    def has_physical_dependency_cycle(graph: dict) -> bool:
        """Prove a cycle only inside an otherwise complete physical graph."""
        if graph["blockers"] or not graph["snapshots"]:
            return False
        nodes = {resource["key"] for resource in graph["resources"]}
        outgoing = {key: set() for key in nodes}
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
    def target(org_id, kind, target_id):
        """Resolve only same-organization targets (global recipes are read-only)."""
        if kind == "image":
            target = (
                ImageInstance.objects.select_related("runner")
                .filter(pk=target_id, runner__organization_id=org_id)
                .first()
            )
            images = ImageInstance.objects.filter(pk=target_id)
            jobs = ImageBuildJob.objects.none()
        elif kind == "assignment":
            target = (
                ImageBuildJob.objects.select_related("runner")
                .filter(pk=target_id, runner__organization_id=org_id)
                .first()
            )
            images = ImageInstance.objects.filter(build_job_id=target_id)
            jobs = ImageBuildJob.objects.filter(pk=target_id)
        elif kind == "definition":
            target = ImageDefinition.objects.filter(
                pk=target_id, organization_id=org_id
            ).first()
            jobs = ImageBuildJob.objects.filter(
                image_definition_id=target_id, runner__organization_id=org_id
            )
            images = ImageInstance.objects.filter(build_job__in=jobs)
        elif kind == "captured_image":
            target = CapturedImage.objects.filter(
                pk=target_id, organization_id=org_id
            ).first()
            # Versions already owned by another live request (e.g. retention)
            # stay with that request instead of conflicting with the line.
            reserved = ImageLineRepository.reserved_image_ids(
                exclude_target=(kind, target_id)
            )
            images = ImageInstance.objects.filter(captured_image_id=target_id).exclude(
                pk__in=reserved
            )
            jobs = ImageBuildJob.objects.none()
        else:
            raise ConflictError("Unknown deletion target type")
        if target is None:
            raise NotFoundError("Deletion target", str(target_id))
        return target, list(images.exclude(status="deleted")), list(jobs)

    @staticmethod
    def graph(org_id, kind, target_id):
        """Return structural approval; observation times do not affect its digest."""
        target, roots, jobs = DeletionGraphRepository.target(org_id, kind, target_id)
        result = {
            "roots": sorted(str(i.id) for i in roots),
            "images": [],
            "workspaces": [],
            "resources": [],
            "edges": [],
            "pins": [],
            "blockers": [],
            "snapshots": [],
        }
        runners = {i.runner_id for i in roots} | {j.runner_id for j in jobs}
        if kind in ["image", "assignment", "captured_image"]:
            runners.add(target.runner_id)
        selected_images = {str(i.id): i for i in roots}
        selected_ws = {}
        for runner_id in sorted(runners, key=str):
            runner = Runner.objects.get(pk=runner_id)
            latest = (
                InventorySnapshot.objects.filter(runner=runner).order_by("-id").first()
            )
            now = timezone.now()
            valid = bool(
                runner.is_online
                and latest
                and latest.complete
                and latest.session == runner.sid
                and latest.received_at > now - timedelta(minutes=5)
            )
            scans = (
                list(InventoryRuntime.objects.filter(snapshot=latest)) if latest else []
            )
            valid = (
                valid
                and bool(scans)
                and all(
                    s.complete and now - timedelta(minutes=5) < s.collected_at <= now
                    for s in scans
                )
            )
            if not valid:
                result["blockers"].append(
                    "offline" if not runner.is_online else "inventory"
                )
                continue
            result["snapshots"].append(
                {"runner_id": str(runner_id), "snapshot_id": latest.id}
            )
            for scan in scans:
                resources = list(
                    scan.resources.select_related("image", "workspace__runner")
                )
                by_id = {r.id: r for r in resources}
                edges = list(
                    InventoryEdge.objects.filter(source__runtime=scan).values_list(
                        "source_id", "target_id"
                    )
                )
                root_ids = {i.id for i in roots if i.runner_id == runner_id}
                chosen = {r.id for r in resources if r.image_id in root_ids}
                for image in roots:
                    if image.id in root_ids and not any(
                        r.image_id == image.id for r in resources
                    ):
                        # A missing ref is not proof of no artifact. Never-issued
                        # failed placeholders are removed without bytes; a failed
                        # build whose task ended gets a runner delete command,
                        # which rescans and confirms the artifact is absent.
                        failed = image.status == "failed" or any(
                            p.previous.get("image:" + str(image.id)) == "failed"
                            for p in ImageDeletionRequest.objects.exclude(
                                phase__in=DONE
                            )
                        )
                        placeholder = (
                            not image.runner_ref and not image.creating_task_id
                        )
                        build_ended = bool(
                            image.runner_ref
                            and image.creating_task_id
                            and not Task.objects.filter(
                                pk=image.creating_task_id,
                                status__in=["pending", "in_progress"],
                            ).exists()
                        )
                        if not (failed and (placeholder or build_ended)):
                            result["blockers"].append("missing_image:" + str(image.id))
                while True:
                    extra = {source for source, target in edges if target in chosen}
                    # Logical pins are consumers even when physical identity is missing.
                    image_ids = {
                        by_id[x].image_id for x in chosen if by_id[x].image_id
                    } | root_ids
                    pinned = list(ImageLineRepository.pinning_workspaces(image_ids))
                    ws_ids = {w.id for w in pinned} | {
                        by_id[x].workspace_id for x in chosen if by_id[x].workspace_id
                    }
                    extra |= {r.id for r in resources if r.workspace_id in ws_ids}
                    if extra.issubset(chosen):
                        break
                    chosen |= extra
                for w in pinned:
                    selected_ws[str(w.id)] = w
                    pin = (
                        w.base_image_instance_id
                        if w.base_image_instance_id in image_ids
                        else w.pending_base_image_instance_id
                    )
                    result["pins"].append([str(w.id), str(pin)])
                    if not any(r.workspace_id == w.id for r in resources):
                        result["blockers"].append("missing_workspace:" + str(w.id))
                for resource_id in chosen:
                    r = by_id[resource_id]
                    key = f"{runner_id}:qemu:{r.physical_id}"
                    result["resources"].append(
                        {
                            "key": key,
                            "image_id": str(r.image_id) if r.image_id else None,
                            "workspace_id": str(r.workspace_id)
                            if r.workspace_id
                            else None,
                            "kind": r.kind,
                            "managed": r.managed,
                            "aliases": sorted(
                                r.aliases.values_list("reference", flat=True)
                            ),
                        }
                    )
                    if (
                        not r.managed
                        or r.state == "unknown"
                        or not (r.image_id or r.workspace_id)
                    ):
                        result["blockers"].append("unknown_or_foreign:" + key)
                    aliases = list(r.aliases.values_list("reference", flat=True))
                    if (
                        r.image_id
                        and ImageInstance.objects.filter(
                            runner_id=runner_id,
                            runner_ref__in=[r.physical_id, *aliases],
                        )
                        .exclude(pk=r.image_id)
                        .exclude(status="deleted")
                        .exists()
                    ):
                        result["blockers"].append("ambiguous_shared_identity:" + key)
                    if r.image_id:
                        if r.image.runner.organization_id != org_id:
                            result["blockers"].append("outside_org:" + key)
                        selected_images[str(r.image_id)] = r.image
                    if r.workspace_id:
                        if r.workspace.runner.organization_id != org_id:
                            result["blockers"].append("outside_org:" + key)
                        selected_ws[str(r.workspace_id)] = r.workspace
                    # A dependency endpoint outside the managed graph is not
                    # deleted, but unknown backing identity still fences cleanup.
                    for source, target in edges:
                        if source != resource_id:
                            continue
                        dependency = by_id[target]
                        if (
                            not dependency.managed
                            or dependency.kind == "unknown"
                            or dependency.state == "unknown"
                        ):
                            result["blockers"].append(
                                "unknown_dependency:" + dependency.physical_id
                            )
                        if target in chosen:
                            result["edges"].append(
                                [
                                    key,
                                    f"{runner_id}:qemu:{dependency.physical_id}",
                                ]
                            )
        for i in selected_images.values():
            if (
                i.creating_task_id
                and Task.objects.filter(
                    pk=i.creating_task_id, status__in=["pending", "in_progress"]
                ).exists()
            ):
                result["blockers"].append("publication_pending:" + str(i.id))
        result["images"] = sorted(
            [
                {
                    "id": k,
                    "runner_id": str(i.runner_id),
                    "owner_id": str(i.created_by_id) if i.created_by_id else None,
                    "owner_label": owner_label(i.created_by),
                    "name": i.name,
                }
                for k, i in selected_images.items()
            ],
            key=lambda x: x["id"],
        )
        result["workspaces"] = sorted(
            [
                {
                    "id": k,
                    "runner_id": str(w.runner_id),
                    "owner_id": str(w.created_by_id) if w.created_by_id else None,
                    "owner_label": owner_label(w.created_by),
                    "name": w.name,
                }
                for k, w in selected_ws.items()
            ],
            key=lambda x: x["id"],
        )
        for key in ["resources", "edges", "pins", "blockers"]:
            result[key] = sorted(
                result[key], key=lambda x: json.dumps(x, sort_keys=True)
            )
        result["counts"] = {
            "images": len(result["images"]),
            "workspaces": len(result["workspaces"]),
        }
        structural = {
            k: v for k, v in result.items() if k not in ["snapshots", "counts"]
        }
        for group in ["images", "workspaces"]:
            structural[group] = [
                {k: v for k, v in item.items() if k not in {"name", "owner_label"}}
                for item in structural[group]
            ]
        result["fingerprint"] = hashlib.sha256(
            json.dumps(structural, sort_keys=True).encode()
        ).hexdigest()
        return result

    @staticmethod
    def lock_runners(org_id, kind, target_id) -> None:
        target, images, jobs = DeletionGraphRepository.target(org_id, kind, target_id)
        ids = {i.runner_id for i in images} | {j.runner_id for j in jobs}
        if kind in ["image", "assignment", "captured_image"]:
            ids.add(target.runner_id)

        for runner_id in sorted(ids):
            lock_runner(runner_id)
