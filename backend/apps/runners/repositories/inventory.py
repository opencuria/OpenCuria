"""Runner storage inventory snapshots, resources and refreshes."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.runners.models.images import ImageBuildJob, ImageInstance
from apps.runners.models.inventory import (
    InventoryAlias,
    InventoryEdge,
    InventoryRefresh,
    InventoryResource,
    InventoryRuntime,
    InventorySnapshot,
)
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace

SIZES = (
    "allocated_bytes",
    "logical_bytes",
    "virtual_bytes",
    "shared_bytes",
    "reclaimable_bytes",
)


#: Snapshots kept per runner besides its newest complete one.
KEEP_SNAPSHOTS = 3


@dataclass(frozen=True)
class InventoryObservation:
    """One loaded physical resource and its materialized graph references."""

    resource: InventoryResource
    aliases: list[str]
    dependencies: list[str]


@dataclass(frozen=True)
class InventoryInspectionData:
    """Persisted inspection inputs with all consumed relations already loaded."""

    latest: InventorySnapshot | None
    scan: InventoryRuntime | None
    diagnostic: InventoryRuntime | None
    resources: list[InventoryObservation]
    workspaces: list[Workspace]
    images: list[ImageInstance]


class InventoryRepository:
    """Persist scans without converting database intentions into physical facts."""

    @staticmethod
    def record(runner_id: str, session: str, payload: dict) -> bool:
        """Reject obsolete sessions/sequences atomically; malformed scans roll back."""
        if payload.get("schema_version") != 1:
            return False
        try:
            epoch = uuid.UUID(payload["inventory_epoch"])
            sequence = payload["inventory_sequence"]
            if type(sequence) is not int or sequence < 0:
                return False
            with transaction.atomic():
                runner = Runner.objects.select_for_update().get(pk=runner_id)
                if runner.sid != session:
                    return False
                previous = (
                    InventorySnapshot.objects.filter(runner=runner, session=session)
                    .order_by("-id")
                    .first()
                )
                if previous:
                    if previous.epoch == epoch and sequence <= previous.sequence:
                        return False
                    if previous.epoch != epoch:
                        # Epoch changes require a new authenticated connection.
                        return False
                scans = payload["runtimes"]
                if len(scans) != 1:
                    return False
                snapshot = InventorySnapshot.objects.create(
                    runner=runner,
                    session=session,
                    epoch=epoch,
                    sequence=sequence,
                    complete=bool(payload.get("complete"))
                    and bool(scans)
                    and all(scan.get("complete") is True for scan in scans),
                )
                images = list(ImageInstance.objects.filter(runner=runner))
                workspaces = {
                    str(w.id): w for w in Workspace.objects.filter(runner=runner)
                }
                for scan in scans:
                    collected = parse_datetime(scan["collected_at"])
                    if collected is None or timezone.is_naive(collected):
                        raise ValueError("Inventory timestamp requires timezone")
                    runtime = InventoryRuntime.objects.create(
                        snapshot=snapshot,
                        collected_at=collected,
                        complete=scan.get("complete") is True,
                        errors=scan.get("errors", []),
                        filesystems=scan.get("filesystems", []),
                        foreign_resource_count=scan.get("foreign_resource_count", 0),
                    )
                    resources = {}
                    mapped_images = set()
                    raw = scan["resources"]
                    for item in raw:
                        physical_id = item["resource_id"]
                        aliases = item.get("aliases", [])
                        metadata = item.get("metadata", {})
                        invalid_publication = (
                            item["kind"] == "disk"
                            and metadata.get("diagnostic_code") == "invalid_publication"
                        )
                        candidates = [
                            i
                            for i in images
                            if (item["kind"] == "image" or invalid_publication)
                            and (
                                invalid_publication
                                or (
                                    str(i.id) == metadata.get("image_instance_id")
                                    and i.creating_task_id is not None
                                    and str(i.creating_task_id)
                                    == metadata.get("operation_id")
                                )
                            )
                            and (
                                (
                                    bool(i.runner_ref)
                                    and i.runner_ref in [physical_id, *aliases]
                                )
                                or (
                                    not invalid_publication
                                    and str(i.id) == metadata.get("image_instance_id")
                                )
                            )
                        ]
                        asserted_id = metadata.get("image_instance_id")
                        image = candidates[0] if len(candidates) == 1 else None
                        if (
                            image
                            and asserted_id
                            and str(image.id) != asserted_id
                            and not invalid_publication
                        ):
                            image = None
                        if image and invalid_publication:
                            # Exact references establish association, not publication.
                            # Shared aliases cannot identify a unique physical object.
                            matches = [
                                other
                                for other in raw
                                if image.runner_ref
                                and image.runner_ref
                                in [other["resource_id"], *other.get("aliases", [])]
                            ]
                            if len(matches) != 1:
                                image = None
                        if image:
                            if image.id in mapped_images:
                                raise ValueError(
                                    "Ambiguous physical generation identity"
                                )
                            mapped_images.add(image.id)
                        ws_id = metadata.get("workspace_id")
                        workspace = workspaces.get(str(ws_id))
                        sizes = {key: item.get(key) for key in SIZES}
                        if any(
                            value is not None and (type(value) is not int or value < 0)
                            for value in sizes.values()
                        ):
                            raise ValueError("Invalid resource size")
                        resource = InventoryResource.objects.create(
                            runtime=runtime,
                            physical_id=physical_id,
                            kind=item["kind"],
                            managed=item["managed"],
                            state=item.get("state", "unknown"),
                            **sizes,
                            provenance=item.get("provenance", ""),
                            metadata=metadata,
                            image=image,
                            workspace=workspace,
                        )
                        if (
                            image
                            and invalid_publication
                            and resource.managed
                            and snapshot.complete
                            and runtime.complete
                            and timezone.now() - timedelta(minutes=5)
                            < collected
                            <= timezone.now()
                        ):
                            # Unique physical association is enough to reject
                            # corrupt publication, never to publish or delete it.
                            ImageInstance.objects.filter(
                                pk=image.id, status="ready"
                            ).update(status="failed", updated_at=timezone.now())
                            ImageBuildJob.objects.filter(
                                current_generation_id=image.id,
                                runner_id=runner.id,
                                current_generation__status="failed",
                                pending_generation__isnull=True,
                                status="active",
                            ).update(status="failed", updated_at=timezone.now())
                        resources[physical_id] = resource
                        InventoryAlias.objects.bulk_create(
                            [
                                InventoryAlias(resource=resource, reference=alias)
                                for alias in set(aliases)
                            ]
                        )
                        if (
                            image
                            and resource.managed
                            and runtime.complete
                            and resource.state != "unknown"
                            and timezone.now() - timedelta(minutes=5)
                            < collected
                            <= timezone.now()
                        ):
                            size = sizes["allocated_bytes"]
                            updates = {"size_bytes": size}
                            virtual = sizes["virtual_bytes"]
                            if virtual:
                                updates["min_disk_size_gb"] = max(
                                    image.min_disk_size_gb or 0,
                                    (virtual + (1 << 30) - 1) // (1 << 30),
                                )
                            ImageInstance.objects.filter(pk=image.id).update(**updates)
                    for item in raw:
                        for target_id in set(item.get("dependencies", [])):
                            if target_id not in resources:
                                resources[target_id] = InventoryResource.objects.create(
                                    runtime=runtime,
                                    physical_id=target_id,
                                    kind="unknown",
                                    managed=False,
                                )
                            InventoryEdge.objects.create(
                                source=resources[item["resource_id"]],
                                target=resources[target_id],
                            )
                if snapshot.complete:
                    InventoryRefresh.objects.filter(
                        runner=runner,
                        requested_at__lt=snapshot.received_at,
                        fulfilled_at__isnull=True,
                    ).update(fulfilled_at=timezone.now())
                InventoryRepository._prune(runner)
                return True
        except (ValueError, TypeError, KeyError, IntegrityError, Runner.DoesNotExist):
            return False

    @staticmethod
    def _prune(runner: Runner) -> None:
        """Keep the newest snapshots and the newest complete scan of *runner*."""
        keep = list(
            InventorySnapshot.objects.filter(runner=runner)
            .order_by("-id")
            .values_list("id", flat=True)[:KEEP_SNAPSHOTS]
        )
        complete = (
            InventoryRuntime.objects.filter(snapshot__runner=runner, complete=True)
            .order_by("-id")
            .values_list("snapshot_id", flat=True)
            .first()
        )
        if complete is not None:
            keep.append(complete)
        InventorySnapshot.objects.filter(runner=runner).exclude(id__in=keep).delete()

    @staticmethod
    def request_refresh(runner: Runner) -> dict:
        """Queue scans even offline; a partial report does not satisfy the request."""
        now = timezone.now()
        InventoryRefresh.objects.update_or_create(
            runner=runner,
            defaults={
                "requested_at": now,
                "next_delivery_at": now,
                "fulfilled_at": None,
            },
        )
        return {"requested": True, "runner_id": str(runner.id), "requested_at": now}

    @staticmethod
    def refresh_candidates() -> list:
        """Lease pending requests with bounded polling; reconnect uses current SID."""
        now = timezone.now()
        with transaction.atomic():
            rows = list(
                InventoryRefresh.objects.select_for_update(of=("self",))
                .select_related("runner")
                .filter(
                    fulfilled_at__isnull=True,
                    next_delivery_at__lte=now,
                    runner__status="online",
                )
                .exclude(runner__sid="")[:100]
            )
            for row in rows:
                row.next_delivery_at = now + timedelta(seconds=30)
                row.save(update_fields=["next_delivery_at"])
            return rows

    @staticmethod
    def load_inspection(runner: Runner) -> InventoryInspectionData:
        """Load cached observations and logical pins without deriving storage state."""
        latest = InventorySnapshot.objects.filter(runner=runner).order_by("-id").first()
        scan = (
            InventoryRuntime.objects.filter(snapshot__runner=runner, complete=True)
            .select_related("snapshot")
            .order_by("-id")
            .first()
        )
        diagnostic = (
            InventoryRuntime.objects.filter(snapshot__runner=runner)
            .order_by("-id")
            .first()
        )
        resources = [
            InventoryObservation(
                resource=resource,
                aliases=list(resource.aliases.values_list("reference", flat=True)),
                dependencies=list(
                    resource.dependencies.values_list("target__physical_id", flat=True)
                ),
            )
            for resource in (
                scan.resources.select_related("workspace__created_by", "image")
                if scan
                else []
            )
        ]
        return InventoryInspectionData(
            latest=latest,
            scan=scan,
            diagnostic=diagnostic,
            resources=resources,
            workspaces=list(
                Workspace.objects.filter(runner=runner).select_related("created_by")
            ),
            images=list(
                ImageInstance.objects.filter(runner=runner).select_related(
                    "created_by",
                    "build_job__image_definition",
                    "origin_definition",
                    "captured_image",
                )
            ),
        )
