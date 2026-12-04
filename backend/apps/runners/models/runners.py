"""Runners and their host metrics samples."""

from __future__ import annotations

import uuid

from django.db import models

from apps.runners.enums import RunnerStatus


class Runner(models.Model):
    """
    A registered runner instance that manages workspace VMs.

    Runners connect via WebSocket and authenticate with an API token.
    The backend tracks their connection state and capabilities.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255, blank=True, default="")
    api_token_hash = models.CharField(
        max_length=64,
        unique=True,
        help_text="SHA-256 hash of the runner's API token.",
    )
    qemu_min_vcpus = models.PositiveSmallIntegerField(default=1)
    qemu_max_vcpus = models.PositiveSmallIntegerField(default=8)
    qemu_default_vcpus = models.PositiveSmallIntegerField(default=2)
    qemu_min_memory_mb = models.PositiveIntegerField(default=1024)
    qemu_max_memory_mb = models.PositiveIntegerField(default=16384)
    qemu_default_memory_mb = models.PositiveIntegerField(default=4096)
    qemu_min_disk_size_gb = models.PositiveIntegerField(default=20)
    qemu_max_disk_size_gb = models.PositiveIntegerField(default=200)
    qemu_default_disk_size_gb = models.PositiveIntegerField(default=50)
    qemu_max_active_vcpus = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text=(
            "Optional cap for total vCPUs across active (running) QEMU workspaces."
        ),
    )
    qemu_max_active_memory_mb = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Optional cap for total RAM (MiB) across active QEMU workspaces.",
    )
    qemu_max_active_disk_size_gb = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text=(
            "Optional cap for total disk size (GiB) across active QEMU workspaces."
        ),
    )
    status = models.CharField(
        max_length=20,
        choices=RunnerStatus.choices,
        default=RunnerStatus.OFFLINE,
    )
    sid = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Socket.IO session ID for sending targeted messages.",
    )
    connected_at = models.DateTimeField(null=True, blank=True)
    disconnected_at = models.DateTimeField(null=True, blank=True)
    last_heartbeat_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Timestamp of the last heartbeat received from this runner.",
    )
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="runners",
    )
    organization_id: uuid.UUID
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "runners_runner"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        label = self.name or str(self.id)[:8]
        return f"Runner({label}, {self.status})"

    @property
    def is_online(self) -> bool:
        return self.status == RunnerStatus.ONLINE


class RunnerSystemMetrics(models.Model):
    """
    Point-in-time system resource snapshot reported by a runner.

    Logged every minute by each runner. The ``timestamp`` field is the
    primary lookup key — it is indexed (via ``db_index=True``) so that
    range queries (e.g. "last N minutes") remain efficient.
    """

    runner = models.ForeignKey(
        Runner,
        on_delete=models.CASCADE,
        related_name="system_metrics",
    )
    runner_id: uuid.UUID
    timestamp = models.DateTimeField(
        db_index=True,
        help_text="UTC timestamp when these metrics were recorded.",
    )
    cpu_usage_percent = models.FloatField(
        help_text="Mean CPU utilisation across all cores (0–100).",
    )
    ram_used_bytes = models.BigIntegerField(
        help_text="RAM currently in use (bytes).",
    )
    ram_total_bytes = models.BigIntegerField(
        help_text="Total installed RAM (bytes).",
    )
    disk_used_bytes = models.BigIntegerField(
        help_text="Disk space used on the root filesystem (bytes).",
    )
    disk_total_bytes = models.BigIntegerField(
        help_text="Total disk capacity of the root filesystem (bytes).",
    )
    vm_metrics = models.JSONField(
        null=True,
        blank=True,
        help_text="Per-VM usage metrics keyed by workspace ID.",
    )

    class Meta:
        db_table = "runners_system_metrics"
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["runner", "-timestamp"], name="runner_metrics_ts_idx"),
        ]

    def __str__(self) -> str:
        return f"RunnerSystemMetrics(runner={self.runner_id}, ts={self.timestamp})"
