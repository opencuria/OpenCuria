"""Runners and their host metrics samples."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from django.db import models

from apps.runners.enums import RunnerStatus
from common.models import creation_timestamp, update_timestamp, uuid_primary_key

from .fields import VmMetricsColumn, optional_timestamp

if TYPE_CHECKING:
    from apps.organizations.models import Organization


class Runner(models.Model):
    """
    A registered runner instance that manages workspace VMs.

    Runners connect via WebSocket and authenticate with an API token.
    The backend tracks their connection state and capabilities.
    """

    id = uuid_primary_key()
    name: models.CharField[str, str] = models.CharField(
        max_length=255, blank=True, default=""
    )
    api_token_hash: models.CharField[str, str] = models.CharField(
        max_length=64,
        unique=True,
        help_text="SHA-256 hash of the runner's API token.",
    )
    qemu_min_vcpus: models.PositiveSmallIntegerField[int, int] = (
        models.PositiveSmallIntegerField(default=1)
    )
    qemu_max_vcpus: models.PositiveSmallIntegerField[int, int] = (
        models.PositiveSmallIntegerField(default=8)
    )
    qemu_default_vcpus: models.PositiveSmallIntegerField[int, int] = (
        models.PositiveSmallIntegerField(default=2)
    )
    qemu_min_memory_mb: models.PositiveIntegerField[int, int] = (
        models.PositiveIntegerField(default=1024)
    )
    qemu_max_memory_mb: models.PositiveIntegerField[int, int] = (
        models.PositiveIntegerField(default=16384)
    )
    qemu_default_memory_mb: models.PositiveIntegerField[int, int] = (
        models.PositiveIntegerField(default=4096)
    )
    qemu_min_disk_size_gb: models.PositiveIntegerField[int, int] = (
        models.PositiveIntegerField(default=20)
    )
    qemu_max_disk_size_gb: models.PositiveIntegerField[int, int] = (
        models.PositiveIntegerField(default=200)
    )
    qemu_default_disk_size_gb: models.PositiveIntegerField[int, int] = (
        models.PositiveIntegerField(default=50)
    )
    qemu_max_active_vcpus: models.PositiveIntegerField[int | None, int | None] = (
        models.PositiveIntegerField(
            null=True,
            blank=True,
            help_text=(
                "Optional cap for total vCPUs across active (running) QEMU workspaces."
            ),
        )
    )
    qemu_max_active_memory_mb: models.PositiveIntegerField[int | None, int | None] = (
        models.PositiveIntegerField(
            null=True,
            blank=True,
            help_text="Optional cap for total RAM (MiB) across active QEMU workspaces.",
        )
    )
    qemu_max_active_disk_size_gb: models.PositiveIntegerField[
        int | None, int | None
    ] = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text=(
            "Optional cap for total disk size (GiB) across active QEMU workspaces."
        ),
    )
    status: models.CharField[str, str] = models.CharField(
        max_length=20,
        choices=RunnerStatus.choices,
        default=RunnerStatus.OFFLINE,
    )
    sid: models.CharField[str, str] = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Socket.IO session ID for sending targeted messages.",
    )
    connected_at = optional_timestamp()
    disconnected_at = optional_timestamp()
    last_heartbeat_at = optional_timestamp(
        help_text="Timestamp of the last heartbeat received from this runner."
    )
    organization: models.ForeignKey[Organization | None] = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="runners",
        help_text=(
            "The organization that owns the runner. Null: an instance runner, "
            "managed by the instance admins and used by every organization."
        ),
    )
    organization_id: uuid.UUID | None
    created_at = creation_timestamp()
    updated_at = update_timestamp()

    class Meta:
        db_table = "runners_runner"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        label = self.name or str(self.id)[:8]
        return f"Runner({label}, {self.status})"

    @property
    def is_online(self) -> bool:
        """Whether the runner is connected now."""
        return self.status == RunnerStatus.ONLINE.value

    @property
    def is_instance_runner(self) -> bool:
        """Whether the runner belongs to the instance instead of one organization."""
        return self.organization_id is None

    def serves(self, organization_id: uuid.UUID) -> bool:
        """Whether workspaces of *organization_id* may run on this runner."""
        return self.organization_id is None or self.organization_id == organization_id


class RunnerSystemMetrics(models.Model):
    """
    Point-in-time system resource snapshot reported by a runner.

    Logged every minute by each runner. The ``timestamp`` field is the
    primary lookup key — it is indexed (via ``db_index=True``) so that
    range queries (e.g. "last N minutes") remain efficient.
    """

    id: int
    runner: models.ForeignKey[Runner] = models.ForeignKey(
        Runner,
        on_delete=models.CASCADE,
        related_name="system_metrics",
    )
    runner_id: uuid.UUID
    timestamp: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        db_index=True,
        help_text="UTC timestamp when these metrics were recorded.",
    )
    cpu_usage_percent: models.FloatField[float, float] = models.FloatField(
        help_text="Mean CPU utilisation across all cores (0\u2013100).",
    )
    ram_used_bytes: models.BigIntegerField[int, int] = models.BigIntegerField(
        help_text="RAM currently in use (bytes).",
    )
    ram_total_bytes: models.BigIntegerField[int, int] = models.BigIntegerField(
        help_text="Total installed RAM (bytes).",
    )
    disk_used_bytes: models.BigIntegerField[int, int] = models.BigIntegerField(
        help_text="Disk space used on the root filesystem (bytes).",
    )
    disk_total_bytes: models.BigIntegerField[int, int] = models.BigIntegerField(
        help_text="Total disk capacity of the root filesystem (bytes).",
    )
    vm_metrics: models.JSONField[VmMetricsColumn | None, VmMetricsColumn | None] = (
        models.JSONField(
            null=True,
            blank=True,
            help_text="Per-VM usage metrics keyed by workspace ID.",
        )
    )

    class Meta:
        db_table = "runners_system_metrics"
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["runner", "-timestamp"], name="runner_metrics_ts_idx"),
        ]

    def __str__(self) -> str:
        return f"RunnerSystemMetrics(runner={self.runner_id}, ts={self.timestamp})"
