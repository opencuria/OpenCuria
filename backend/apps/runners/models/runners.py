"""Runners and their host metrics samples."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from django.db import models

from apps.runners.domain import runner_presence, runner_update
from apps.runners.enums import RunnerStatus, RunnerUpdateState
from common.models import creation_timestamp, update_timestamp, uuid_primary_key
from common.versions import Version

from .fields import VmMetricsColumn, optional_timestamp

if TYPE_CHECKING:
    from apps.organizations.models import Organization

#: What ``Runner.presence`` reads, for queries of workspaces that load no other
#: fields of their runner.
RUNNER_PRESENCE_FIELDS = tuple(
    f"runner__{name}"
    for name in (
        "sid",
        "status",
        "capabilities",
        "process_epoch",
        "connected_at",
        "disconnected_at",
        "last_heartbeat_at",
    )
)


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
    version: models.CharField[str, str] = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_default="",
        help_text="Version the runner last registered with; empty before 1.0.",
    )
    capabilities: models.JSONField[list[str], list[str]] = models.JSONField(
        blank=True,
        default=list,
        db_default=[],
        help_text="Optional behaviour the runner last registered with.",
    )
    process_epoch: models.CharField[str, str] = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_default="",
        help_text=(
            "Identity of the runner process that registered on the current "
            "session; empty until it did."
        ),
    )
    auto_update: models.BooleanField[bool, bool] = models.BooleanField(
        default=False,
        db_default=False,
        help_text="Update the runner by itself whenever the backend is newer.",
    )
    update_state: models.CharField[str, str] = models.CharField(
        max_length=16,
        choices=RunnerUpdateState.choices,
        blank=True,
        default="",
        db_default="",
        help_text="State of the last self-update; empty before the first.",
    )
    update_target: models.CharField[str, str] = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_default="",
        help_text="Version the last self-update installs.",
    )
    update_reason: models.CharField[str, str] = models.CharField(
        max_length=500,
        blank=True,
        default="",
        db_default="",
        help_text="Why the last self-update failed.",
    )
    update_requested_at = optional_timestamp(
        help_text="When the runner was told to update; empty once it reported."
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
    def resumes_work(self) -> bool:
        """Whether the runner's streams and requests outlive a connection."""
        return runner_presence.resumes_work(self.capabilities)

    @property
    def attaches_terminals(self) -> bool:
        """Whether terminals go on without a client, which can return to them."""
        return runner_presence.attaches_terminals(self.capabilities)

    def update_status(
        self, backend: Version, *, now: datetime
    ) -> runner_update.RunnerUpdateStatus:
        """Return how the runner's update to the version of *backend* stands."""
        connected = self.presence(now=now) is runner_presence.RunnerPresence.CONNECTED
        facts = runner_update.RunnerFacts(
            version=self.version,
            # A connected runner registers right away; one that is away did.
            has_registered=bool(self.process_epoch)
            or (self.connected_at is not None and not self.is_online),
            updates_itself=connected
            and runner_update.updates_itself(self.capabilities),
            auto_update=self.auto_update,
            reported=runner_update.ReportedUpdate(
                self.update_state, self.update_target, self.update_reason
            ),
            requested_at=self.update_requested_at,
        )
        return runner_update.update_status(facts, backend, now=now)

    def presence(self, *, now: datetime) -> runner_presence.RunnerPresence:
        """Return whether the runner is connected, away for a moment or gone."""
        session = runner_presence.RunnerSession(
            connected=self.is_online and bool(self.sid),
            resumes=self.resumes_work,
            process_epoch=self.process_epoch,
            connected_at=self.connected_at,
            disconnected_at=self.disconnected_at,
            last_heartbeat_at=self.last_heartbeat_at,
        )
        return runner_presence.presence(session, now=now)

    def takes_work(self, *, now: datetime) -> bool:
        """Whether work for the runner can begin: it is connected or back soon."""
        away = self.presence(now=now) is runner_presence.RunnerPresence.AWAY
        return self.is_online or away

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
