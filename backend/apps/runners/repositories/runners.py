"""Runner rows and host metrics samples."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from apps.runners.domain.runner_presence import RECORDED_SILENCE, RunnerRegistration
from apps.runners.enums import RunnerStatus
from apps.runners.models.images import (
    CapturedImage,
    ImageBuildJob,
    ImageDeletionRequest,
    ImageInstance,
)
from apps.runners.models.runners import Runner, RunnerSystemMetrics
from apps.runners.models.workspaces import Workspace
from apps.runners.repositories.locking import lock_runner
from apps.runners.repositories.tenancy import serving_runners
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceStatus

if TYPE_CHECKING:
    from apps.organizations.models import Organization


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
        organization: Organization | None = None,
    ) -> Runner:
        """Create a new runner record."""
        return Runner.objects.create(
            name=name,
            api_token_hash=api_token_hash,
            organization=organization,
        )

    @staticmethod
    def ensure(
        *, organization: Organization | None, name: str, api_token_hash: str
    ) -> Runner:
        """Return the runner *name* of *organization* with exactly *api_token_hash*.

        Organization ``None`` names an instance runner.
        """
        runner, created = Runner.objects.get_or_create(
            organization=organization,
            name=name,
            defaults={"api_token_hash": api_token_hash},
        )
        if not created and runner.api_token_hash != api_token_hash:
            runner.api_token_hash = api_token_hash
            runner.save(update_fields=["api_token_hash"])
        return runner

    @staticmethod
    def set_online(
        runner: Runner,
        *,
        sid: str,
    ) -> Runner:
        """Mark a runner as online with its Socket.IO session ID.

        Its process is unknown until it registers on that session.
        """
        runner.status = RunnerStatus.ONLINE
        runner.sid = sid
        runner.process_epoch = ""
        runner.last_heartbeat_at = timezone.now()
        runner.connected_at = timezone.now()
        runner.disconnected_at = None
        runner.save(
            update_fields=[
                "status",
                "sid",
                "process_epoch",
                "last_heartbeat_at",
                "connected_at",
                "disconnected_at",
                "updated_at",
            ]
        )
        return runner

    @staticmethod
    def set_registration(
        runner_id: uuid.UUID, sid: str, registration: RunnerRegistration
    ) -> Runner | None:
        """Store what the runner on session *sid* registered with.

        Returns ``None`` when the runner is connected on another session by now.
        """
        now = timezone.now()
        updated = Runner.objects.filter(
            pk=runner_id, sid=sid, status=RunnerStatus.ONLINE
        ).update(
            version=registration.version,
            capabilities=list(registration.capabilities),
            process_epoch=registration.process_epoch,
            last_heartbeat_at=now,
            updated_at=now,
        )
        return Runner.objects.filter(pk=runner_id).first() if updated else None

    @staticmethod
    def set_offline(sid: str) -> Runner | None:
        """Mark the runner connected on *sid* as offline.

        Returns ``None`` when no runner is connected on it: the runner may
        already be back on another session, even of another API process, and
        stays online.
        """
        runner = Runner.objects.filter(sid=sid, status=RunnerStatus.ONLINE).first()
        if runner is None:
            return None
        now = timezone.now()
        offline = {
            "status": RunnerStatus.OFFLINE,
            "sid": "",
            "disconnected_at": now,
            "updated_at": now,
        }
        if not Runner.objects.filter(pk=runner.pk, sid=sid).update(**offline):
            return None
        for name, value in offline.items():
            setattr(runner, name, value)
        return runner

    @staticmethod
    def set_silent_offline() -> list[uuid.UUID]:
        """Mark runners as offline whose connection ended without a record.

        The API server that held it died. The grace of their work starts now: until
        now nobody looked (the clock may have jumped, the database been away), and a
        runner that lives is back with its next heartbeat, for which it keeps its
        session. Returns these runners.
        """
        now = timezone.now()
        latest = now - RECORDED_SILENCE
        silent = Runner.objects.filter(status=RunnerStatus.ONLINE).filter(
            Q(last_heartbeat_at__lt=latest)
            | Q(last_heartbeat_at__isnull=True, connected_at__lt=latest)
        )
        # One by one: whoever holds several runners locks them in their order.
        return [
            runner_id
            for runner_id in silent.values_list("id", flat=True)
            if silent.filter(pk=runner_id).update(
                status=RunnerStatus.OFFLINE, disconnected_at=now, updated_at=now
            )
        ]

    @staticmethod
    def list_by_ids(runner_ids: Collection[uuid.UUID]) -> list[Runner]:
        """Return the runners that still exist."""
        return list(Runner.objects.filter(pk__in=runner_ids))

    @staticmethod
    def list_serving(organization_id: uuid.UUID) -> QuerySet[Runner]:
        """Return the organization's runners and the instance runners."""
        return Runner.objects.filter(serving_runners(organization_id))

    @staticmethod
    def set_organization(
        runner_id: uuid.UUID, organization: Organization | None
    ) -> Runner:
        """Hand the runner to *organization*, or to the instance (``None``).

        What other organizations hold on the runner would be stranded on a
        runner they no longer reach, and in-flight image deletions keep the
        owner they were approved for.

        Raises:
            ConflictError: Another organization still has live workspaces,
                captured images or recipe builds on the runner, or image
                deletions touching it are in progress.
        """
        with transaction.atomic():
            runner = lock_runner(runner_id)
            if organization is not None and _held_by_others(runner, organization):
                raise ConflictError(
                    "Other organizations still have workspaces or images on "
                    "this runner.",
                    code="runner_in_use",
                )
            if _deletions_in_progress(runner):
                raise ConflictError(
                    "Wait until the image deletions on this runner finish.",
                    code="runner_in_use",
                )
            runner.organization = organization
            runner.save(update_fields=["organization", "updated_at"])
            return runner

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
    def replace_token(runner_id: uuid.UUID, token_hash: str) -> tuple[Runner, str]:
        """Store a new token hash and fence the session the old token opened.

        Returns the runner and the Socket.IO session it was connected on
        (empty when it was not connected).
        """
        with transaction.atomic():
            runner = lock_runner(runner_id)
            previous_sid = runner.sid
            runner.api_token_hash = token_hash
            fields = ["api_token_hash", "updated_at"]
            if previous_sid or runner.status == RunnerStatus.ONLINE.value:
                runner.status = RunnerStatus.OFFLINE
                runner.sid = ""
                runner.disconnected_at = timezone.now()
                fields += ["status", "sid", "disconnected_at"]
            runner.save(update_fields=fields)
        return runner, previous_sid

    @staticmethod
    def delete_unused(runner_id: uuid.UUID) -> str:
        """Delete a runner that never hosted a workspace.

        Its build jobs, images, tasks, metrics and inventory go with it.
        Returns the Socket.IO session it was connected on (or empty).

        Raises:
            ConflictError: Workspace rows (whose chats must survive) or an
                image deletion in progress still reference the runner.
        """
        with transaction.atomic():
            runner = lock_runner(runner_id)
            if Workspace.objects.filter(runner_id=runner_id).exists():
                raise ConflictError(
                    "This runner hosted workspaces, so it cannot be deleted. "
                    "Rotate its token to revoke the host.",
                    code="runner_in_use",
                )
            deleting = (
                ImageInstance.Status.PENDING_DELETION,
                ImageInstance.Status.DELETING,
            )
            if ImageInstance.objects.filter(
                runner_id=runner_id, status__in=deleting
            ).exists():
                raise ConflictError(
                    "Wait until the image deletions on this runner finish.",
                    code="runner_in_use",
                )
            previous_sid = runner.sid
            # Build jobs protect their images, images protect their captured
            # lines and built images must keep their build job: unlink the
            # jobs, delete the images, then let the runner cascade.
            ImageBuildJob.objects.filter(runner_id=runner_id).update(
                current_generation=None, pending_generation=None
            )
            ImageInstance.objects.filter(runner_id=runner_id).delete()
            runner.delete()
        return previous_sid

    @staticmethod
    def update_qemu_settings(runner: Runner, **fields: int | None) -> Runner:
        """Update QEMU resource settings on a runner."""
        for key, value in fields.items():
            setattr(runner, key, value)
        runner.save(update_fields=[*fields.keys(), "updated_at"])
        return runner


def _held_by_others(runner: Runner, organization: Organization) -> bool:
    """Whether organizations other than *organization* hold live rows on *runner*."""
    workspaces = (
        Workspace.objects.filter(runner=runner)
        .exclude(organization=organization)
        .exclude(status=WorkspaceStatus.DELETED)
    )
    captures = (
        CapturedImage.objects.filter(runner=runner)
        .exclude(organization=organization)
        .exclude(status=CapturedImage.Status.DELETED)
    )
    builds = (
        ImageBuildJob.objects.filter(
            runner=runner, image_definition__organization__isnull=False
        )
        .exclude(image_definition__organization=organization)
        .exclude(status=ImageBuildJob.Status.DELETED)
    )
    return workspaces.exists() or captures.exists() or builds.exists()


def _deletions_in_progress(runner: Runner) -> bool:
    """Whether a live image deletion removes something on *runner*."""
    live = ImageDeletionRequest.objects.exclude(phase__in=["completed", "cancelled"])
    runner_id = str(runner.id)
    return any(
        item["runner_id"] == runner_id
        for approval in live.values_list("approval", flat=True)
        for item in [*approval.get("images", []), *approval.get("workspaces", [])]
    )


@dataclass(frozen=True)
class MetricsSample:
    """One host metrics sample of a runner, taken at server time."""

    timestamp: datetime
    cpu_usage_percent: float
    ram_used_bytes: int
    ram_total_bytes: int
    disk_used_bytes: int
    disk_total_bytes: int
    #: Known numeric counters per workspace id.
    vm_metrics: dict[str, dict[str, float]] | None = None


class RunnerSystemMetricsRepository:
    """Data access for RunnerSystemMetrics records."""

    @staticmethod
    def create(runner: Runner, sample: MetricsSample) -> RunnerSystemMetrics:
        """Persist a new system metrics snapshot."""
        return RunnerSystemMetrics.objects.create(
            runner=runner,
            timestamp=sample.timestamp,
            cpu_usage_percent=sample.cpu_usage_percent,
            ram_used_bytes=sample.ram_used_bytes,
            ram_total_bytes=sample.ram_total_bytes,
            disk_used_bytes=sample.disk_used_bytes,
            disk_total_bytes=sample.disk_total_bytes,
            vm_metrics=sample.vm_metrics,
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
        cutoff = timezone.now() - timedelta(hours=keep_hours)
        deleted, _ = RunnerSystemMetrics.objects.filter(
            runner_id=runner_id, timestamp__lt=cutoff
        ).delete()
        return deleted
