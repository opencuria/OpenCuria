"""Plugin setup: which scripts a workspace needs, their stamps and status.

A plugin's setup script installs what it needs into a workspace (an
idempotent script per guest OS; exit 0 means ready). It runs once per
workspace and *stamp* -- a hash of the script, the setting values it gets
and the workspace image -- not on every chat:

- when the plugin is enabled (in the background, right away),
- when the stamp changes (a new plugin version, other settings, an image
  update), noticed at chat start or when the plugin is saved,
- after a reset or image update (the system was replaced),
- when the owner asks for it again.

Until a plugin's setup is ready for the current stamp, the plugin is left
out of the workspace's runtime snapshot. This module decides and records;
the harness runs the scripts in the workspace.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

import structlog

from apps.plugins.models import Plugin, WorkspacePluginSetup
from apps.plugins.repositories.plugin_settings import (
    PluginSettingRepository,
    WorkspaceSettingValueRepository,
)
from apps.plugins.repositories.setups import (
    PENDING,
    READY,
    RUNNING,
    SetupKey,
    WorkspacePluginSetupRepository,
)
from apps.plugins.services.effective import (
    WorkspaceSystem,
    effective_plugins,
    verify_workspace_org,
)
from apps.plugins.services.icons import icon_url
from apps.plugins.services.serialization import LoadedComponents, setting_specs
from apps.plugins.services.setting_values import resolve_values, setup_environment

log = structlog.get_logger(__name__)

#: Where a plugin's setup stands in a workspace.
SetupState = Literal["pending", "running", "ready", "failed"]
_STATES: dict[str, SetupState] = {
    "pending": "pending",
    "running": "running",
    "ready": "ready",
    "failed": "failed",
}
#: How much of a script's output is kept (its tail).
MAX_SETUP_LOG_CHARS = 32 * 1024
#: Extra time a claim lasts beyond the script's own time limit.
CLAIM_GRACE = timedelta(minutes=2)


@dataclass(frozen=True)
class SetupJob:
    """One plugin's setup for one workspace system."""

    workspace_id: uuid.UUID
    plugin_id: uuid.UUID
    plugin_name: str
    plugin_slug: str
    guest_os: str
    script: str
    timeout_seconds: int
    env: dict[str, str]
    stamp: str

    @property
    def lease(self) -> timedelta:
        """How long a claim on this job lasts."""
        return timedelta(seconds=self.timeout_seconds) + CLAIM_GRACE


@dataclass(frozen=True)
class SetupStatus:
    """A plugin's setup state in a workspace, as the owner sees it."""

    plugin_id: uuid.UUID
    plugin_name: str
    icon_url: str | None
    status: SetupState
    current: bool
    log: str
    exit_code: int | None
    started_at: datetime | None
    finished_at: datetime | None


def _stamp(script: str, guest_os: str, image_id: str, env: dict[str, str]) -> str:
    payload = json.dumps(
        [script, guest_os, image_id, sorted(env.items())],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def tail(text: str) -> str:
    """Keep the last :data:`MAX_SETUP_LOG_CHARS` characters of a log."""
    if len(text) <= MAX_SETUP_LOG_CHARS:
        return text
    return "…\n" + text[-MAX_SETUP_LOG_CHARS:]


class PluginSetupService:
    """Decide which plugin setups a workspace needs and record their runs."""

    def __init__(self) -> None:
        self.rows = WorkspacePluginSetupRepository

    # -- Jobs ---------------------------------------------------------------

    def jobs(self, workspace: object, org_id: uuid.UUID) -> list[SetupJob]:
        """Return the setups of the workspace's effective plugins, in order."""
        return self._jobs(workspace, self._with_setup(workspace, org_id))

    @staticmethod
    def _with_setup(workspace: object, org_id: uuid.UUID) -> list[Plugin]:
        scope = verify_workspace_org(workspace, org_id)
        return [
            plugin for plugin in effective_plugins(scope, org_id) if _has_setup(plugin)
        ]

    def _jobs(self, workspace: object, plugins: list[Plugin]) -> list[SetupJob]:
        if not plugins:
            return []
        system = WorkspaceSystem.of(workspace)
        scope_id = getattr(workspace, "id", None)
        if not isinstance(scope_id, uuid.UUID):
            scope_id = uuid.UUID(str(scope_id))
        stored = WorkspaceSettingValueRepository.values_for_workspace(scope_id)
        loaded: dict[uuid.UUID, LoadedComponents] = {}
        for setting in PluginSettingRepository.list_for_plugins(
            [p.id for p in plugins]
        ):
            loaded.setdefault(setting.plugin_id, LoadedComponents()).settings.append(
                setting
            )
        jobs: list[SetupJob] = []
        for plugin in plugins:
            script = plugin.setup_script(system.guest_os)
            if not script:
                continue
            env = setup_environment(
                resolve_values(
                    setting_specs(loaded.get(plugin.id, LoadedComponents())),
                    stored.get(plugin.id),
                )
            )
            jobs.append(
                SetupJob(
                    workspace_id=scope_id,
                    plugin_id=plugin.id,
                    plugin_name=plugin.name,
                    plugin_slug=plugin.slug,
                    guest_os=system.guest_os,
                    script=script,
                    timeout_seconds=plugin.setup_timeout_seconds,
                    env=env,
                    stamp=_stamp(script, system.guest_os, system.image_id, env),
                )
            )
        return jobs

    def job(
        self, workspace: object, org_id: uuid.UUID, plugin_id: uuid.UUID
    ) -> SetupJob | None:
        """Return one plugin's setup job, or None when it needs none here."""
        return next(
            (job for job in self.jobs(workspace, org_id) if job.plugin_id == plugin_id),
            None,
        )

    def blocked_plugin_ids(
        self, workspace: object, plugins: list[Plugin]
    ) -> set[uuid.UUID]:
        """Return the plugins whose setup is not ready for its current stamp."""
        jobs = self._jobs(workspace, [p for p in plugins if _has_setup(p)])
        if not jobs:
            return set()
        rows = self.rows.for_workspace(jobs[0].workspace_id)
        return {
            job.plugin_id
            for job in jobs
            if not _ready(rows.get(job.plugin_id), job.stamp)
        }

    # -- Requests -------------------------------------------------------------

    def request(
        self,
        workspace: object,
        org_id: uuid.UUID,
        *,
        plugin_ids: set[uuid.UUID] | None = None,
        force: bool = False,
    ) -> list[SetupJob]:
        """Mark the setups that are not ready (or, with *force*, all) as due.

        Setup rows of plugins that need no setup any more are dropped.
        Returns the jobs that are now due.
        """
        jobs = self.jobs(workspace, org_id)
        scope_id = getattr(workspace, "id", None)
        if isinstance(scope_id, uuid.UUID):
            self.rows.delete_except(scope_id, [job.plugin_id for job in jobs])
        rows = (
            self.rows.for_workspace(scope_id) if isinstance(scope_id, uuid.UUID) else {}
        )
        due: list[SetupJob] = []
        for job in jobs:
            if plugin_ids is not None and job.plugin_id not in plugin_ids:
                continue
            if not force and _ready(rows.get(job.plugin_id), job.stamp):
                continue
            self.rows.request(
                job.workspace_id, job.plugin_id, stamp=job.stamp, force=force
            )
            due.append(job)
        if due:
            log.info(
                "plugin_setups_requested",
                workspace_id=str(due[0].workspace_id),
                plugins=[str(job.plugin_id) for job in due],
                force=force,
            )
        return due

    def settled(self, workspace_id: uuid.UUID, plugin_ids: set[uuid.UUID]) -> bool:
        """Whether none of *plugin_ids* is still waiting for or running its setup."""
        rows = self.rows.for_workspace(workspace_id)
        return all(
            rows[plugin_id].status not in {PENDING, RUNNING}
            for plugin_id in plugin_ids
            if plugin_id in rows
        )

    def drop(self, workspace_id: uuid.UUID, plugin_id: uuid.UUID) -> None:
        """Forget a setup the workspace no longer needs."""
        self.rows.delete_for(workspace_id, [plugin_id])

    def reset(self, workspace_id: uuid.UUID) -> None:
        """Forget the setups of a workspace whose system was replaced."""
        if self.rows.reset_for_workspace(workspace_id):
            log.info("plugin_setups_reset", workspace_id=str(workspace_id))

    # -- Runs -------------------------------------------------------------------

    def claim(self, job: SetupJob) -> bool:
        """Take *job* to run it; False while another worker runs it."""
        return self.rows.claim(
            job.workspace_id, job.plugin_id, stamp=job.stamp, lease=job.lease
        )

    def finish(self, job: SetupJob, *, exit_code: int | None, log_text: str) -> bool:
        """Record how *job* went; return whether the plugin is ready."""
        ready = exit_code == 0
        self.rows.finish(
            SetupKey(job.workspace_id, job.plugin_id, job.stamp),
            ready=ready,
            exit_code=exit_code,
            log=tail(log_text),
        )
        log.info(
            "plugin_setup_finished",
            workspace_id=str(job.workspace_id),
            plugin_id=str(job.plugin_id),
            ready=ready,
            exit_code=exit_code,
        )
        return ready

    def state(self, job: SetupJob) -> WorkspacePluginSetup | None:
        """Return the current row of *job*."""
        return self.rows.get(job.workspace_id, job.plugin_id)

    def due_rows(self, *, limit: int = 20) -> list[WorkspacePluginSetup]:
        """Return the pending setups (and running ones whose claim expired)."""
        return self.rows.due(limit=limit)

    def postpone(self, workspace_id: uuid.UUID, plugin_id: uuid.UUID) -> None:
        """Try a pending setup later (its workspace is not running)."""
        self.rows.postpone(workspace_id, plugin_id)

    # -- Status -------------------------------------------------------------

    def status(self, workspace: object, org_id: uuid.UUID) -> list[SetupStatus]:
        """Return the setup state of every plugin that needs one here."""
        plugins = self._with_setup(workspace, org_id)
        jobs = self._jobs(workspace, plugins)
        if not jobs:
            return []
        rows = self.rows.for_workspace(jobs[0].workspace_id)
        icons = {
            plugin.id: icon_url(plugin.icon.sha256) if plugin.icon else None
            for plugin in plugins
        }
        statuses: list[SetupStatus] = []
        for job in jobs:
            row = rows.get(job.plugin_id)
            current = row is not None and row.stamp == job.stamp
            statuses.append(
                SetupStatus(
                    plugin_id=job.plugin_id,
                    plugin_name=job.plugin_name,
                    icon_url=icons.get(job.plugin_id),
                    status=_STATES.get(row.status, "pending")
                    if current and row is not None
                    else "pending",
                    current=current,
                    log=row.log if row is not None else "",
                    exit_code=row.exit_code if row is not None else None,
                    started_at=row.started_at if row is not None else None,
                    finished_at=row.finished_at if row is not None else None,
                )
            )
        return statuses


def _has_setup(plugin: Plugin) -> bool:
    return bool(
        plugin.setup_script_linux.strip() or plugin.setup_script_windows.strip()
    )


def _ready(row: WorkspacePluginSetup | None, stamp: str) -> bool:
    return row is not None and row.stamp == stamp and row.status == READY
