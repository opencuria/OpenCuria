"""Runner storage inventory snapshots, resources and their dependency edges."""

from __future__ import annotations

from django.db import models
from django.utils import timezone

from .images import ImageInstance
from .runners import Runner
from .workspaces import Workspace


class InventorySnapshot(models.Model):
    """Authenticated observation; partial scans never replace complete evidence."""

    runner = models.ForeignKey(Runner, on_delete=models.CASCADE)
    session = models.CharField(max_length=255)
    epoch = models.UUIDField()
    sequence = models.PositiveBigIntegerField()
    received_at = models.DateTimeField(default=timezone.now)
    complete = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["runner", "session", "epoch", "sequence"],
                name="inventory_unique_sequence",
            )
        ]


class InventoryRuntime(models.Model):
    snapshot = models.ForeignKey(
        InventorySnapshot, on_delete=models.CASCADE, related_name="runtimes"
    )
    collected_at = models.DateTimeField()
    complete = models.BooleanField(default=False)
    errors = models.JSONField(default=list)
    filesystems = models.JSONField(default=list)
    foreign_resource_count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["snapshot"], name="inventory_unique_scan")
        ]


class InventoryResource(models.Model):
    runtime = models.ForeignKey(
        InventoryRuntime, on_delete=models.CASCADE, related_name="resources"
    )
    physical_id = models.TextField()
    kind = models.CharField(max_length=40)
    managed = models.BooleanField(default=False)
    state = models.CharField(max_length=40, default="unknown")
    allocated_bytes = models.PositiveBigIntegerField(null=True)
    logical_bytes = models.PositiveBigIntegerField(null=True)
    virtual_bytes = models.PositiveBigIntegerField(null=True)
    shared_bytes = models.PositiveBigIntegerField(null=True)
    reclaimable_bytes = models.PositiveBigIntegerField(null=True)
    provenance = models.TextField(blank=True)
    metadata = models.JSONField(default=dict)
    image = models.ForeignKey(ImageInstance, null=True, on_delete=models.SET_NULL)
    workspace = models.ForeignKey(Workspace, null=True, on_delete=models.SET_NULL)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["runtime", "physical_id"], name="inventory_unique_resource"
            )
        ]


class InventoryAlias(models.Model):
    resource = models.ForeignKey(
        InventoryResource, on_delete=models.CASCADE, related_name="aliases"
    )
    reference = models.TextField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["resource", "reference"], name="inventory_unique_alias"
            )
        ]


class InventoryEdge(models.Model):
    """Missing dependency endpoints are stored as unknown resources, not discarded."""

    source = models.ForeignKey(
        InventoryResource, on_delete=models.CASCADE, related_name="dependencies"
    )
    target = models.ForeignKey(
        InventoryResource, on_delete=models.CASCADE, related_name="dependents"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["source", "target"], name="inventory_unique_edge"
            )
        ]


class InventoryRefresh(models.Model):
    """Coalesced durable full-scan request, satisfied only by a newer complete scan."""

    runner = models.OneToOneField(Runner, primary_key=True, on_delete=models.CASCADE)
    requested_at = models.DateTimeField(default=timezone.now)
    next_delivery_at = models.DateTimeField(default=timezone.now)
    fulfilled_at = models.DateTimeField(null=True)
