"""Runner rows and host metrics samples."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from django.db.models import QuerySet
from django.utils import timezone

from ..enums import (
    RunnerStatus,
)
from ..models.runners import (
    Runner,
    RunnerSystemMetrics,
)


class RunnerRepository:
    """Data access for Runner records."""

    @staticmethod
    def get_by_id(runner_id: uuid.UUID) -> Runner | None:
        """Fetch a runner by its ID, or None if not found."""
        return Runner.objects.filter(id=runner_id).first()

    @staticmethod
    def get_by_token_hash(token_hash: str) -> Runner | None:
        """Fetch a runner by its hashed API token."""
        return Runner.objects.filter(api_token_hash=token_hash).first()

    @staticmethod
    def get_online_by_sid(sid: str) -> Runner | None:
        """Fetch the online runner on this session, or None when it is stale."""
        try:
            return Runner.objects.get(sid=sid, status=RunnerStatus.ONLINE)
        except Runner.DoesNotExist:
            return None

    @staticmethod
    def has_session(runner_id: str, sid: str, *, online_only: bool = True) -> bool:
        """Return whether *sid* is the runner's current Socket.IO session."""
        query = Runner.objects.filter(pk=runner_id, sid=sid)
        if online_only:
            query = query.filter(status=RunnerStatus.ONLINE)
        return query.exists()

    @staticmethod
    def list_all() -> QuerySet[Runner]:
        """Return all runners ordered by creation date."""
        return Runner.objects.all()

    @staticmethod
    def create(
        *,
        name: str = "",
        api_token_hash: str,
        organization=None,
    ) -> Runner:
        """Create a new runner record."""
        return Runner.objects.create(
            name=name,
            api_token_hash=api_token_hash,
            organization=organization,
        )

    @staticmethod
    def set_online(
        runner: Runner,
        *,
        sid: str,
    ) -> Runner:
        """Mark a runner as online with its Socket.IO session ID."""
        runner.status = RunnerStatus.ONLINE
        runner.sid = sid
        runner.last_heartbeat_at = timezone.now()
        runner.connected_at = timezone.now()
        runner.disconnected_at = None
        runner.save(
            update_fields=[
                "status",
                "sid",
                "last_heartbeat_at",
                "connected_at",
                "disconnected_at",
                "updated_at",
            ]
        )
        return runner

    @staticmethod
    def set_offline(runner: Runner) -> Runner:
        """Mark a runner as offline."""
        runner.status = RunnerStatus.OFFLINE
        runner.sid = ""
        runner.disconnected_at = timezone.now()
        runner.save(update_fields=["status", "sid", "disconnected_at", "updated_at"])
        return runner

    @staticmethod
    def list_by_organization(organization_id: uuid.UUID) -> QuerySet[Runner]:
        """Return all runners for a specific organization."""
        return Runner.objects.filter(organization_id=organization_id)

    @staticmethod
    def update_heartbeat(runner: Runner) -> Runner:
        """Update the last heartbeat timestamp for a runner."""
        runner.last_heartbeat_at = timezone.now()
        # Fence against reconnect/disconnect racing the authenticated handler.
        Runner.objects.filter(pk=runner.pk, sid=runner.sid).exclude(sid="").update(
            last_heartbeat_at=runner.last_heartbeat_at,
            status=RunnerStatus.ONLINE,
            disconnected_at=None,
            updated_at=timezone.now(),
        )
        return runner

    @staticmethod
    def update_qemu_settings(runner: Runner, **fields) -> Runner:
        """Update QEMU resource settings on a runner."""
        for key, value in fields.items():
            setattr(runner, key, value)
        runner.save(update_fields=[*fields.keys(), "updated_at"])
        return runner


class RunnerSystemMetricsRepository:
    """Data access for RunnerSystemMetrics records."""

    @staticmethod
    def create(
        *,
        runner: Runner,
        timestamp,
        cpu_usage_percent: float,
        ram_used_bytes: int,
        ram_total_bytes: int,
        disk_used_bytes: int,
        disk_total_bytes: int,
        vm_metrics: dict[str, Any] | None = None,
    ) -> RunnerSystemMetrics:
        """Persist a new system metrics snapshot."""
        return RunnerSystemMetrics.objects.create(
            runner=runner,
            timestamp=timestamp,
            cpu_usage_percent=cpu_usage_percent,
            ram_used_bytes=ram_used_bytes,
            ram_total_bytes=ram_total_bytes,
            disk_used_bytes=disk_used_bytes,
            disk_total_bytes=disk_total_bytes,
            vm_metrics=vm_metrics,
        )

    @staticmethod
    def get_latest(runner_id: uuid.UUID) -> RunnerSystemMetrics | None:
        """Return the most recent metrics snapshot for the given runner."""
        return (
            RunnerSystemMetrics.objects.filter(runner_id=runner_id)
            .order_by("-timestamp")
            .first()
        )

    @staticmethod
    def get_history(
        runner_id: uuid.UUID, since: datetime
    ) -> QuerySet[RunnerSystemMetrics]:
        """Return all metrics since a given timestamp."""
        return RunnerSystemMetrics.objects.filter(
            runner_id=runner_id,
            timestamp__gte=since,
        ).order_by("timestamp")

    @staticmethod
    def purge_old(runner_id: uuid.UUID, keep_hours: int = 24) -> int:
        """Delete metrics older than *keep_hours* hours. Returns count deleted."""
        from datetime import timedelta

        from django.utils import timezone as tz

        cutoff = tz.now() - timedelta(hours=keep_hours)
        deleted, _ = RunnerSystemMetrics.objects.filter(
            runner_id=runner_id, timestamp__lt=cutoff
        ).delete()
        return deleted
