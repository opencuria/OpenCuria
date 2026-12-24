"""Runner storage inventory snapshots, resources and refreshes."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.runners.domain.json_guards import is_array, is_object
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

#: Age up to which a scan may update the image records it observed.
FRESH_SCAN = timedelta(minutes=5)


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
    def record(runner_id: str, session: str, payload: Mapping[str, object]) -> bool:
        """Reject obsolete sessions/sequences atomically; malformed scans roll back."""
        if payload.get("schema_version") != 1:
            return False
        try:
            epoch = uuid.UUID(_text(payload["inventory_epoch"]))
            sequence = payload["inventory_sequence"]
            if type(sequence) is not int or sequence < 0:
                return False
            with transaction.atomic():
                runner = Runner.objects.select_for_update().get(pk=runner_id)
                if runner.sid != session or not _next_in_session(
                    runner, epoch, sequence
                ):
                    return False
                scans = [_json_object(scan) for scan in _json_list(payload["runtimes"])]
                if len(scans) != 1:
                    return False
                snapshot = InventorySnapshot.objects.create(
                    runner=runner,
                    session=session,
                    epoch=epoch,
                    sequence=sequence,
                    complete=bool(payload.get("complete"))
                    and all(scan.get("complete") is True for scan in scans),
                )
                owned = _OwnedRows(
                    images=list(ImageInstance.objects.filter(runner=runner)),
                    workspaces={
                        str(w.id): w for w in Workspace.objects.filter(runner=runner)
                    },
                )
                for scan in scans:
                    _RuntimeRecorder.start(snapshot, owned, scan).record()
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
    def request_refresh(runner: Runner) -> dict[str, object]:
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
    def refresh_candidates() -> list[InventoryRefresh]:
        """Lease pending requests with bounded polling; reconnect uses current SID."""
        now = timezone.now()
        due = InventoryRefresh.objects.filter(
            fulfilled_at__isnull=True,
            next_delivery_at__lte=now,
            runner__status="online",
        ).exclude(runner__sid="")
        # Idle polling must not acquire SQLite's single writer reservation.
        if not due.exists():
            return []
        with transaction.atomic():
            rows = list(
                due.select_for_update(of=("self",)).select_related("runner")[:100]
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
                else InventoryResource.objects.none()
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


def _json_object(value: object) -> dict[str, object]:
    """Return a JSON object of a scan; anything else makes the scan malformed."""
    if not is_object(value):
        raise TypeError("Inventory entry must be an object")
    return {str(key): item for key, item in value.items()}


def _json_list(value: object) -> list[object]:
    """Return a JSON array of a scan; anything else makes the scan malformed."""
    if not is_array(value):
        raise TypeError("Inventory entry must be an array")
    return list(value)


def _text(value: object) -> str:
    """Return a JSON string of a scan; anything else makes the scan malformed."""
    if not isinstance(value, str):
        raise TypeError("Inventory entry must be a string")
    return value


def _texts(value: object) -> list[str]:
    """Return a JSON array of strings of a scan."""
    return [_text(item) for item in _json_list(value)]


def _next_in_session(runner: Runner, epoch: uuid.UUID, sequence: int) -> bool:
    """Tell whether a scan follows the session's last one in the same epoch."""
    previous = (
        InventorySnapshot.objects.filter(runner=runner, session=runner.sid)
        .order_by("-id")
        .first()
    )
    # Epoch changes require a new authenticated connection.
    return previous is None or (
        previous.epoch == epoch and sequence > previous.sequence
    )


def _fresh(collected: datetime) -> bool:
    """Tell whether a scan is recent enough to update observed image records."""
    now = timezone.now()
    return now - FRESH_SCAN < collected <= now


@dataclass(frozen=True)
class _ReportedResource:
    """One resource of a runner scan, with the types the graph stores."""

    resource_id: str
    kind: str
    managed: bool
    state: str
    provenance: str
    aliases: list[str]
    dependencies: list[str]
    metadata: dict[str, object]
    sizes: dict[str, int | None]

    @classmethod
    def parse(cls, value: object) -> _ReportedResource:
        """Check one reported resource; raise ``ValueError``/``TypeError`` if bad."""
        item = _json_object(value)
        sizes: dict[str, int | None] = {}
        for key in SIZES:
            size = item.get(key)
            if size is not None and (type(size) is not int or size < 0):
                raise ValueError("Invalid resource size")
            sizes[key] = size
        managed = item["managed"]
        if type(managed) is not bool:
            raise TypeError("Inventory managed flag must be a boolean")
        return cls(
            resource_id=_text(item["resource_id"]),
            kind=_text(item["kind"]),
            managed=managed,
            state=_text(item.get("state", "unknown")),
            provenance=_text(item.get("provenance", "")),
            aliases=_texts(item.get("aliases", [])),
            dependencies=_texts(item.get("dependencies", [])),
            metadata=_json_object(item.get("metadata", {})),
            sizes=sizes,
        )

    @property
    def references(self) -> list[str]:
        """Return the physical id and every alias of the resource."""
        return [self.resource_id, *self.aliases]

    @property
    def invalid_publication(self) -> bool:
        """Tell whether the runner rejected the disk as a corrupt publication."""
        return (
            self.kind == "disk"
            and self.metadata.get("diagnostic_code") == "invalid_publication"
        )

    def identifies(self, image: ImageInstance) -> bool:
        """Tell whether this resource names *image* by identity and reference."""
        asserted = self.metadata.get("image_instance_id")
        invalid = self.invalid_publication
        if not invalid and not (
            str(image.id) == asserted
            and image.creating_task_id is not None
            and str(image.creating_task_id) == self.metadata.get("operation_id")
        ):
            return False
        if image.runner_ref and image.runner_ref in self.references:
            return True
        return not invalid and str(image.id) == asserted


@dataclass(frozen=True)
class _OwnedRows:
    """The runner's image versions and workspaces a scan may reference."""

    images: list[ImageInstance]
    workspaces: dict[str, Workspace]


@dataclass
class _RuntimeRecorder:
    """Persist one runtime scan: resources, aliases, dependency edges."""

    snapshot: InventorySnapshot
    owned: _OwnedRows
    runtime: InventoryRuntime
    collected: datetime
    items: list[_ReportedResource]
    resources: dict[str, InventoryResource] = field(
        default_factory=dict[str, InventoryResource]
    )
    mapped_images: set[uuid.UUID] = field(default_factory=set[uuid.UUID])

    @classmethod
    def start(
        cls, snapshot: InventorySnapshot, owned: _OwnedRows, scan: dict[str, object]
    ) -> _RuntimeRecorder:
        """Create the runtime row of *scan* and check its resources."""
        collected = parse_datetime(_text(scan["collected_at"]))
        if collected is None or timezone.is_naive(collected):
            raise ValueError("Inventory timestamp requires timezone")
        foreign = scan.get("foreign_resource_count", 0)
        if type(foreign) is not int:
            raise TypeError("Foreign resource count must be an integer")
        items = [
            _ReportedResource.parse(item) for item in _json_list(scan["resources"])
        ]
        runtime = InventoryRuntime.objects.create(
            snapshot=snapshot,
            collected_at=collected,
            complete=scan.get("complete") is True,
            errors=_texts(scan.get("errors", [])),
            filesystems=scan.get("filesystems", []),
            foreign_resource_count=foreign,
        )
        return cls(snapshot, owned, runtime, collected, items)

    def record(self) -> None:
        """Persist every resource, then the dependency edges between them."""
        for item in self.items:
            self.resources[item.resource_id] = self._record_resource(item)
        for item in self.items:
            for target_id in set(item.dependencies):
                if target_id not in self.resources:
                    self.resources[target_id] = InventoryResource.objects.create(
                        runtime=self.runtime,
                        physical_id=target_id,
                        kind="unknown",
                        managed=False,
                    )
                InventoryEdge.objects.create(
                    source=self.resources[item.resource_id],
                    target=self.resources[target_id],
                )

    def _record_resource(self, item: _ReportedResource) -> InventoryResource:
        image = self._match_image(item)
        workspace_id = item.metadata.get("workspace_id")
        resource = InventoryResource.objects.create(
            runtime=self.runtime,
            physical_id=item.resource_id,
            kind=item.kind,
            managed=item.managed,
            state=item.state,
            **item.sizes,
            provenance=item.provenance,
            metadata=item.metadata,
            image=image,
            workspace=self.owned.workspaces.get(str(workspace_id)),
        )
        if image is not None and item.invalid_publication:
            self._reject_publication(image, resource)
        InventoryAlias.objects.bulk_create(
            [
                InventoryAlias(resource=resource, reference=alias)
                for alias in set(item.aliases)
            ]
        )
        if image is not None:
            self._observe_image(image, resource)
        return resource

    def _match_image(self, item: _ReportedResource) -> ImageInstance | None:
        """Return the one image version the resource proves, if any."""
        if item.kind != "image" and not item.invalid_publication:
            return None
        candidates = [image for image in self.owned.images if item.identifies(image)]
        image = candidates[0] if len(candidates) == 1 else None
        if image is None:
            return None
        asserted = item.metadata.get("image_instance_id")
        if asserted and str(image.id) != asserted and not item.invalid_publication:
            return None
        if item.invalid_publication and not self._uniquely_referenced(image):
            # Exact references establish association, not publication.
            # Shared aliases cannot identify a unique physical object.
            return None
        if image.id in self.mapped_images:
            raise ValueError("Ambiguous physical generation identity")
        self.mapped_images.add(image.id)
        return image

    def _uniquely_referenced(self, image: ImageInstance) -> bool:
        return bool(image.runner_ref) and (
            sum(image.runner_ref in other.references for other in self.items) == 1
        )

    def _reject_publication(
        self, image: ImageInstance, resource: InventoryResource
    ) -> None:
        """Fail a ready version whose disk the runner proved corrupt."""
        if not (
            resource.managed
            and self.snapshot.complete
            and self.runtime.complete
            and _fresh(self.collected)
        ):
            return
        # Unique physical association is enough to reject
        # corrupt publication, never to publish or delete it.
        ImageInstance.objects.filter(pk=image.id, status="ready").update(
            status="failed", updated_at=timezone.now()
        )
        ImageBuildJob.objects.filter(
            current_generation_id=image.id,
            runner_id=self.snapshot.runner_id,
            current_generation__status="failed",
            pending_generation__isnull=True,
            status="active",
        ).update(status="failed", updated_at=timezone.now())

    def _observe_image(self, image: ImageInstance, resource: InventoryResource) -> None:
        """Store the measured size and disk floor of an observed version."""
        if not (
            resource.managed
            and self.runtime.complete
            and resource.state != "unknown"
            and _fresh(self.collected)
        ):
            return
        updates: dict[str, int | None] = {"size_bytes": resource.allocated_bytes}
        virtual = resource.virtual_bytes
        if virtual:
            updates["min_disk_size_gb"] = max(
                image.min_disk_size_gb or 0, (virtual + (1 << 30) - 1) // (1 << 30)
            )
        ImageInstance.objects.filter(pk=image.id).update(**updates)
