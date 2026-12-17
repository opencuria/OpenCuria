"""Persistence of plugin setups in workspaces (state rows and claims)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.plugins.enums import PluginSetupStatus
from apps.plugins.models import Plugin, WorkspacePluginSetup

PENDING = PluginSetupStatus.PENDING.value
RUNNING = PluginSetupStatus.RUNNING.value
READY = PluginSetupStatus.READY.value
FAILED = PluginSetupStatus.FAILED.value


@dataclass(frozen=True)
class SetupKey:
    """One plugin's setup in one workspace for one stamp."""

    workspace_id: uuid.UUID
    plugin_id: uuid.UUID
    stamp: str


class WorkspacePluginSetupRepository:
    """Data access for WorkspacePluginSetup records."""

    @staticmethod
    def for_workspace(workspace_id: uuid.UUID) -> dict[uuid.UUID, WorkspacePluginSetup]:
        """Return the setup rows of a workspace, by plugin."""
        return {
            row.plugin_id: row
            for row in WorkspacePluginSetup.objects.filter(workspace_id=workspace_id)
        }

    @staticmethod
    def get(
        workspace_id: uuid.UUID, plugin_id: uuid.UUID
    ) -> WorkspacePluginSetup | None:
        """Return one setup row."""
        return WorkspacePluginSetup.objects.filter(
            workspace_id=workspace_id, plugin_id=plugin_id
        ).first()

    @staticmethod
    def request(
        workspace_id: uuid.UUID, plugin_id: uuid.UUID, *, stamp: str, force: bool
    ) -> None:
        """Mark a setup as due for *stamp* unless it is ready (or running) for it.

        *force* runs it again even when it is ready for the stamp.
        """
        with transaction.atomic():
            row, created = (
                WorkspacePluginSetup.objects.select_for_update().get_or_create(
                    workspace_id=workspace_id,
                    plugin_id=plugin_id,
                    defaults={"stamp": stamp, "status": PENDING},
                )
            )
            if created:
                return
            same = row.stamp == stamp
            if same and row.status == RUNNING:
                return
            if same and row.status == READY and not force:
                return
            if same and row.status == PENDING:
                return
            row.stamp = stamp
            row.status = PENDING
            row.attempts = 0
            row.save(update_fields=["stamp", "status", "attempts", "updated_at"])

    @staticmethod
    def claim(
        workspace_id: uuid.UUID,
        plugin_id: uuid.UUID,
        *,
        stamp: str,
        lease: timedelta,
        now: datetime | None = None,
    ) -> bool:
        """Take the setup of *stamp* to run it; False when someone else runs it.

        A running claim whose lease expired (a crashed worker) is taken over.
        """
        now = now or timezone.now()
        with transaction.atomic():
            row, _ = WorkspacePluginSetup.objects.select_for_update().get_or_create(
                workspace_id=workspace_id,
                plugin_id=plugin_id,
                defaults={"stamp": stamp, "status": PENDING},
            )
            if (
                row.status == RUNNING
                and row.claimed_until is not None
                and row.claimed_until > now
            ):
                return False
            row.stamp = stamp
            row.status = RUNNING
            row.claimed_until = now + lease
            row.started_at = now
            row.finished_at = None
            row.exit_code = None
            row.log = ""
            row.attempts += 1
            row.save()
            return True

    @staticmethod
    def finish(key: SetupKey, *, ready: bool, exit_code: int | None, log: str) -> None:
        """Record the outcome of a claimed run (ignored if the stamp moved on)."""
        WorkspacePluginSetup.objects.filter(
            workspace_id=key.workspace_id,
            plugin_id=key.plugin_id,
            stamp=key.stamp,
            status=RUNNING,
        ).update(
            status=READY if ready else FAILED,
            exit_code=exit_code,
            log=log,
            claimed_until=None,
            finished_at=timezone.now(),
            updated_at=timezone.now(),
        )

    @staticmethod
    def due(
        *, now: datetime | None = None, limit: int = 20
    ) -> list[WorkspacePluginSetup]:
        """Return pending setups and running ones whose claim expired."""
        now = now or timezone.now()
        return list(
            WorkspacePluginSetup.objects.filter(
                Q(status=PENDING) | Q(status=RUNNING, claimed_until__lt=now)
            ).order_by("updated_at")[:limit]
        )

    @staticmethod
    def reset_for_workspace(workspace_id: uuid.UUID) -> int:
        """Forget every setup of a workspace whose system was replaced."""
        return WorkspacePluginSetup.objects.filter(workspace_id=workspace_id).update(
            stamp="", status=PENDING, attempts=0, claimed_until=None
        )

    @staticmethod
    def delete_except(workspace_id: uuid.UUID, plugin_ids: Iterable[uuid.UUID]) -> None:
        """Drop the setup rows of plugins the workspace no longer has."""
        WorkspacePluginSetup.objects.filter(workspace_id=workspace_id).exclude(
            plugin_id__in=list(plugin_ids)
        ).delete()

    @staticmethod
    def request_enabled(
        workspace_id: uuid.UUID, plugin_ids: Iterable[uuid.UUID]
    ) -> None:
        """Queue the setups of plugins just enabled (their stamp is computed later)."""
        with_setup = list(
            Plugin.objects.filter(id__in=list(plugin_ids))
            .filter(~Q(setup_script_linux="") | ~Q(setup_script_windows=""))
            .values_list("id", flat=True)
        )
        for plugin_id in with_setup:
            WorkspacePluginSetup.objects.update_or_create(
                workspace_id=workspace_id,
                plugin_id=plugin_id,
                defaults={
                    "stamp": "",
                    "status": PENDING,
                    "attempts": 0,
                    "claimed_until": None,
                },
            )

    @staticmethod
    def delete_for(workspace_id: uuid.UUID, plugin_ids: Iterable[uuid.UUID]) -> None:
        """Drop the setup rows of plugins a workspace disabled."""
        WorkspacePluginSetup.objects.filter(
            workspace_id=workspace_id, plugin_id__in=list(plugin_ids)
        ).delete()

    @staticmethod
    def request_again(plugin_id: uuid.UUID) -> int:
        """Run a plugin's setup again wherever it ran (its scripts changed)."""
        return WorkspacePluginSetup.objects.filter(plugin_id=plugin_id).update(
            status=PENDING, attempts=0, claimed_until=None, updated_at=timezone.now()
        )

    @staticmethod
    def postpone(workspace_id: uuid.UUID, plugin_id: uuid.UUID) -> None:
        """Push a pending setup back in the queue (its workspace is not running)."""
        WorkspacePluginSetup.objects.filter(
            workspace_id=workspace_id, plugin_id=plugin_id, status=PENDING
        ).update(updated_at=timezone.now())
