"""Runner storage inventory snapshots, resources and their dependency edges."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from django.db import models
from django.utils import timezone
from pydantic import JsonValue

from .fields import JsonObject, counter
from .images import ImageInstance
from .runners import Runner
from .workspaces import Workspace

if TYPE_CHECKING:
    from django.db.models.fields.related_descriptors import RelatedManager


class InventorySnapshot(models.Model):
    """Authenticated observation; partial scans never replace complete evidence."""

    id: int
    runner: models.ForeignKey[Runner] = models.ForeignKey(
        Runner, on_delete=models.CASCADE
    )
    runner_id: uuid.UUID
    session: models.CharField[str, str] = models.CharField(max_length=255)
    epoch: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField()
    sequence: models.PositiveBigIntegerField[int, int] = (
        models.PositiveBigIntegerField()
    )
    received_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        default=timezone.now
    )
    complete: models.BooleanField[bool, bool] = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["runner", "session", "epoch", "sequence"],
                name="inventory_unique_sequence",
            )
        ]

    def __str__(self) -> str:
        return f"InventorySnapshot({self.runner_id}, seq={self.sequence})"


class InventoryRuntime(models.Model):
    """One runtime's scan inside a snapshot (QEMU today)."""

    id: int
    snapshot: models.ForeignKey[InventorySnapshot] = models.ForeignKey(
        InventorySnapshot, on_delete=models.CASCADE, related_name="runtimes"
    )
    snapshot_id: int
    collected_at: models.DateTimeField[datetime, datetime] = models.DateTimeField()
    complete: models.BooleanField[bool, bool] = models.BooleanField(default=False)
    errors: models.JSONField[list[str], list[str]] = models.JSONField(default=list)
    filesystems: models.JSONField[list[JsonValue], list[JsonValue]] = models.JSONField(
        default=list
    )
    foreign_resource_count = counter()
    resources: RelatedManager[InventoryResource]

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["snapshot"], name="inventory_unique_scan")
        ]

    def __str__(self) -> str:
        return f"InventoryRuntime(snapshot={self.snapshot_id})"


class InventoryResource(models.Model):
    """A physical storage resource a runtime reported."""

    id: int
    runtime: models.ForeignKey[InventoryRuntime] = models.ForeignKey(
        InventoryRuntime, on_delete=models.CASCADE, related_name="resources"
    )
    runtime_id: int
    physical_id: models.TextField[str, str] = models.TextField()
    kind: models.CharField[str, str] = models.CharField(max_length=40)
    managed: models.BooleanField[bool, bool] = models.BooleanField(default=False)
    state: models.CharField[str, str] = models.CharField(
        max_length=40, default="unknown"
    )
    allocated_bytes: models.PositiveBigIntegerField[int | None, int | None] = (
        models.PositiveBigIntegerField(null=True)
    )
    logical_bytes: models.PositiveBigIntegerField[int | None, int | None] = (
        models.PositiveBigIntegerField(null=True)
    )
    virtual_bytes: models.PositiveBigIntegerField[int | None, int | None] = (
        models.PositiveBigIntegerField(null=True)
    )
    shared_bytes: models.PositiveBigIntegerField[int | None, int | None] = (
        models.PositiveBigIntegerField(null=True)
    )
    reclaimable_bytes: models.PositiveBigIntegerField[int | None, int | None] = (
        models.PositiveBigIntegerField(null=True)
    )
    provenance: models.TextField[str, str] = models.TextField(blank=True)
    metadata: models.JSONField[JsonObject, JsonObject] = models.JSONField(default=dict)
    image: models.ForeignKey[ImageInstance | None] = models.ForeignKey(
        ImageInstance, null=True, on_delete=models.SET_NULL
    )
    image_id: uuid.UUID | None
    workspace: models.ForeignKey[Workspace | None] = models.ForeignKey(
        Workspace, null=True, on_delete=models.SET_NULL
    )
    workspace_id: uuid.UUID | None
    aliases: RelatedManager[InventoryAlias]
    dependencies: RelatedManager[InventoryEdge]
    dependents: RelatedManager[InventoryEdge]

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["runtime", "physical_id"], name="inventory_unique_resource"
            )
        ]

    def __str__(self) -> str:
        return f"InventoryResource({self.kind}, {self.physical_id})"


class InventoryAlias(models.Model):
    """Another reference (path, name) under which a resource is known."""

    id: int
    resource: models.ForeignKey[InventoryResource] = models.ForeignKey(
        InventoryResource, on_delete=models.CASCADE, related_name="aliases"
    )
    resource_id: int
    reference: models.TextField[str, str] = models.TextField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["resource", "reference"], name="inventory_unique_alias"
            )
        ]

    def __str__(self) -> str:
        return f"InventoryAlias({self.resource_id}, {self.reference})"


class InventoryEdge(models.Model):
    """Missing dependency endpoints are stored as unknown resources, not discarded."""

    id: int
    source: models.ForeignKey[InventoryResource] = models.ForeignKey(
        InventoryResource, on_delete=models.CASCADE, related_name="dependencies"
    )
    source_id: int
    target: models.ForeignKey[InventoryResource] = models.ForeignKey(
        InventoryResource, on_delete=models.CASCADE, related_name="dependents"
    )
    target_id: int

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["source", "target"], name="inventory_unique_edge"
            )
        ]

    def __str__(self) -> str:
        return f"InventoryEdge({self.source_id} -> {self.target_id})"


class InventoryRefresh(models.Model):
    """Coalesced durable full-scan request, satisfied only by a newer complete scan."""

    runner: models.OneToOneField[Runner] = models.OneToOneField(
        Runner, primary_key=True, on_delete=models.CASCADE
    )
    runner_id: uuid.UUID
    requested_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        default=timezone.now
    )
    next_delivery_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        default=timezone.now
    )
    fulfilled_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True)
    )

    def __str__(self) -> str:
        return f"InventoryRefresh({self.runner_id})"
