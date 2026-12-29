"""Manage runner registration, metrics and activity-enriched workspace reads."""

from __future__ import annotations

import math
import uuid
from collections.abc import Mapping
from datetime import timedelta
from typing import TYPE_CHECKING

import structlog
from django.utils import timezone

from apps.organizations.services.organizations import UNSET, OrganizationService, Unset
from apps.runners.domain.json_guards import is_object
from apps.runners.domain.runner_presence import RunnerRegistration
from apps.runners.exceptions import RunnerNotFoundError, WorkspaceNotFoundError
from apps.runners.repositories.disk_usage import parse_vm_disk_usage
from apps.runners.repositories.runners import MetricsSample
from apps.runners.services.qemu_resources import validate_runner_qemu_limits
from apps.runners.services.runner_access import RunnerAccess
from common.exceptions import AuthenticationError
from common.generated import realtime_frontend as frontend_events
from common.utils import generate_api_token, hash_token

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.organizations.models import Organization
    from apps.runners.models.runners import Runner, RunnerSystemMetrics
    from apps.runners.models.workspaces import Workspace
    from apps.runners.services.domains.runner_updates import RunnerUpdateService
    from apps.runners.services.infra.context import RunnerInfra
    from apps.runners.services.ports import RunnerRepositories

logger = structlog.get_logger(__name__)

#: Known numeric counters per workspace id, as stored with a metrics sample.
VmMetrics = dict[str, dict[str, float]]

#: Runners report every 60 s; faster samples are dropped.
METRICS_MIN_INTERVAL = timedelta(seconds=30)
_MAX_COUNTER = 2**63 - 1
_VM_METRIC_KEYS = frozenset(
    {
        "cpu_usage_percent",
        "ram_used_bytes",
        "ram_total_bytes",
        "disk_used_bytes",
        "disk_total_bytes",
        "guest_disk_used_bytes",
        "guest_disk_free_bytes",
        "guest_disk_total_bytes",
    }
)


def _counter(value: object) -> float | None:
    """Return a finite, non-negative metric value, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or not 0 <= value <= _MAX_COUNTER:
        return None
    return value


def _runner_vm_metrics(vm_metrics: object, workspace_ids: set[str]) -> VmMetrics | None:
    """Keep known numeric VM counters of the runner's own workspaces."""
    if not is_object(vm_metrics):
        return None
    return {
        workspace_id: {
            key: counter
            for key, value in metric.items()
            if key in _VM_METRIC_KEYS and (counter := _counter(value)) is not None
        }
        for workspace_id, metric in vm_metrics.items()
        if workspace_id in workspace_ids and is_object(metric)
    }


class RunnerLifecycleService:
    """Runner lifecycle and read queries with explicitly supplied collaborators."""

    def __init__(
        self,
        repositories: RunnerRepositories,
        infra: RunnerInfra,
        *,
        runner_updates: RunnerUpdateService,
    ) -> None:
        """Compose this service without inheriting sibling behavior or state."""
        self.runner_updates = runner_updates
        self.runner_metrics = repositories.runner_metrics
        self.runners = repositories.runners
        self.workspaces = repositories.workspaces
        self.frontend_bus = infra.frontend_bus
        self.harness = infra.harness
        self.session_store = infra.session_store

    def create_runner(
        self, *, name: str, organization: Organization | None
    ) -> tuple[Runner, str]:
        """Create a runner and return it with its one-time plaintext API token.

        Without an organization it is an instance runner.
        """
        token = generate_api_token()
        runner = self.runners.create(
            name=name,
            api_token_hash=hash_token(token),
            organization=organization,
        )
        return runner, token

    def ensure_runner(
        self, *, name: str, organization: Organization | None, token: str
    ) -> Runner:
        """Return the runner *name* of *organization*, authenticated by *token*.

        A deployment's bootstrap names the token (install.sh hands it to the
        runner it installs); an existing runner of that name takes it over.
        Without an organization the runner is an instance runner.
        """
        return self.runners.ensure(
            organization=organization, name=name, api_token_hash=hash_token(token)
        )

    def rotate_runner_token(self, runner_id: uuid.UUID) -> tuple[Runner, str, str]:
        """Replace the runner's API token; the old one stops working at once.

        The session the old token opened is fenced and its runner shown
        offline. Returns the runner, the one-time plaintext token and that
        session's Socket.IO id (empty when it was offline), which the caller
        disconnects.
        """
        token = generate_api_token()
        runner, previous_sid = self.runners.replace_token(runner_id, hash_token(token))
        if previous_sid:
            self._show_offline(runner)
        logger.info("runner_token_rotated", runner_id=str(runner.id))
        return runner, token, previous_sid

    def delete_runner(self, runner_id: uuid.UUID) -> str:
        """Delete a runner that never hosted a workspace, revoking its token.

        Returns the Socket.IO id of its session (or empty) to disconnect.
        Raises ``ConflictError`` while workspaces reference the runner.
        """
        previous_sid = self.runners.delete_unused(runner_id)
        logger.info("runner_deleted", runner_id=runner_id)
        return previous_sid

    def authenticate_runner(self, token: str) -> Runner:
        """
        Authenticate a runner by its API token.

        Returns the Runner instance if valid, raises AuthenticationError otherwise.
        """
        token_hash = hash_token(token)
        runner = self.runners.get_by_token_hash(token_hash)
        if runner is None:
            raise AuthenticationError("Invalid runner API token")
        return runner

    def connect_runner(self, runner: Runner, *, sid: str) -> Runner:
        """Mark a runner online on the session *sid* it just opened.

        Open clients see its workspaces online again: the offline event of
        the previous session would otherwise stay until a page reload.
        """
        runner = self.runners.set_online(runner, sid=sid)
        logger.info("runner_online", runner_id=str(runner.id))
        self.frontend_bus.forward_runner_status_to_frontend(runner, "online")
        return runner

    def register_runner(
        self,
        runner_id: uuid.UUID,
        sid: str,
        registration: RunnerRegistration,
        *,
        desktop_epoch: str,
    ) -> Runner | None:
        """Store what the runner on session *sid* tells about itself.

        Returns ``None`` when the runner opened another session meanwhile.
        """
        previous = self.runners.get_by_id(runner_id)
        runner = self.runners.set_registration(runner_id, sid, registration)
        if runner is None or previous is None:
            logger.info("runner_registration_superseded", runner_id=str(runner_id))
            return None
        self.runner_updates.record(runner_id, registration.update)
        if (previous.version, previous.capabilities) != (
            runner.version,
            runner.capabilities,
        ):
            self.runner_updates.announce(runner_id)
        self.session_store.set_runner_epochs(
            str(runner_id), desktop=desktop_epoch, process=registration.process_epoch
        )
        logger.info(
            "runner_registered",
            runner_id=str(runner_id),
            version=registration.version,
            capabilities=list(registration.capabilities),
        )
        return runner

    def unregister_runner(self, sid: str) -> str | None:
        """Mark the runner connected on *sid* offline; return its id.

        Returns ``None`` when the runner is connected on another session by
        now, possibly to another API process.
        """
        runner = self.runners.set_offline(sid)
        if runner is None:
            logger.info("runner_disconnect_superseded", sid=sid)
            return None
        logger.info("runner_offline", runner_id=str(runner.id))
        self._show_offline(runner)
        return str(runner.id)

    def _show_offline(self, runner: Runner) -> None:
        """Show the runner offline to frontends, unless it is already back.

        Its next session may be of another API process, whose online event can
        overtake this one: whoever comes last tells the current state.
        """
        self.frontend_bus.forward_runner_status_to_frontend(runner, "offline")
        current = self.runners.get_by_id(runner.id)
        if current is not None and current.is_online:
            self.frontend_bus.forward_runner_status_to_frontend(current, "online")

    def is_current_runner_session(
        self, runner_id: str, sid: str, *, require_online: bool = True
    ) -> bool:
        """Return whether *sid* is still the runner's authenticated session.

        Events from superseded sessions are fenced. Liveness reports pass
        ``require_online=False`` so an offline runner can come back online.
        """
        return self.runners.has_session(runner_id, sid, online_only=require_online)

    def record_runner_heartbeat(self, runner: Runner) -> Runner:
        """Refresh transport liveness of the runner's current session."""
        return self.runners.update_heartbeat(runner)

    def record_runner_system_metrics(
        self, runner: Runner, metrics: Mapping[str, object]
    ) -> None:
        """Persist one host metrics sample and prune samples older than 24 h.

        Samples carry server time and at most one per ``METRICS_MIN_INTERVAL``
        is kept, so retention bounds the rows of every runner. VM metrics keep
        only known counters of the runner's own workspaces. Guest filesystem
        usage among them is stored on each workspace and pushed to its
        subscribed frontend clients.
        """
        now = timezone.now()
        latest = self.runner_metrics.get_latest(runner.id)
        if latest is not None and now - latest.timestamp < METRICS_MIN_INTERVAL:
            return
        vm_metrics = _runner_vm_metrics(
            metrics.get("vm_metrics"), self.workspaces.ids_for_runner(runner.id)
        )
        self.runner_metrics.create(
            runner,
            MetricsSample(
                timestamp=now,
                cpu_usage_percent=float(
                    _counter(metrics.get("cpu_usage_percent")) or 0
                ),
                ram_used_bytes=int(_counter(metrics.get("ram_used_bytes")) or 0),
                ram_total_bytes=int(_counter(metrics.get("ram_total_bytes")) or 0),
                disk_used_bytes=int(_counter(metrics.get("disk_used_bytes")) or 0),
                disk_total_bytes=int(_counter(metrics.get("disk_total_bytes")) or 0),
                vm_metrics=vm_metrics,
            ),
        )
        self.runner_metrics.purge_old(runner_id=runner.id)
        self._record_workspace_disk_usage(runner, vm_metrics)

    def _record_workspace_disk_usage(
        self, runner: Runner, vm_metrics: VmMetrics | None
    ) -> None:
        """Store reported guest filesystem usage and notify open workspaces."""
        # Server time: the UI derives staleness from it, so runner clock skew
        # must not make an observation look fresher or older than it is.
        usages = parse_vm_disk_usage(vm_metrics, observed_at=timezone.now())
        if not usages:
            return
        for workspace_id in self.workspaces.update_disk_usage(runner.id, usages):
            self.frontend_bus.forward_to_frontend(
                frontend_events.WORKSPACE_DISK_USAGE_CHANGED,
                {
                    "workspace_id": str(workspace_id),
                    "disk_usage": usages[workspace_id].to_payload(),
                },
                str(workspace_id),
            )

    def get_latest_runner_metrics(
        self, runner_id: uuid.UUID
    ) -> RunnerSystemMetrics | None:
        """Return the newest host metrics sample of a runner, if any."""
        return self.runner_metrics.get_latest(runner_id)

    def list_runner_metrics(
        self, runner_id: uuid.UUID, *, hours: int
    ) -> list[RunnerSystemMetrics]:
        """Return the host metrics samples of the last *hours*, oldest first."""
        since = timezone.now() - timedelta(hours=hours)
        return list(self.runner_metrics.get_history(runner_id, since))

    def visible_vm_metric_ids(
        self, runner: Runner, *, organization_id: uuid.UUID, user: User
    ) -> set[str] | None:
        """Return workspaces whose VM metrics *user* may see; ``None``: all.

        Whoever manages the runner sees every VM. On an instance runner,
        organization admins see their organization's workspaces; members see
        the workspaces visible to them: their own and those shared with them.
        """
        if RunnerAccess.sees_every_workspace(user, organization_id, runner):
            return None
        admin = OrganizationService().get_user_role(user, organization_id) == "admin"
        return {
            str(workspace.id)
            for workspace in self.workspaces.list_for_scope(
                runner_id=runner.id,
                organization_id=organization_id,
                visible_to=None if admin else user,
            )
        }

    def set_runner_scope(
        self, runner_id: uuid.UUID, organization: Organization | None
    ) -> Runner:
        """Make the runner an instance runner (``None``) or the organization's.

        Raises ``ConflictError`` while another organization still has
        workspaces, images or builds on it, or image deletions touch it.
        """
        runner = self.runners.set_organization(runner_id, organization)
        logger.info(
            "runner_scope_changed",
            runner_id=str(runner_id),
            instance=organization is None,
        )
        return runner

    def update_runner(
        self,
        runner_id: uuid.UUID,
        fields: Mapping[str, int | None],
        *,
        organization: Organization | Unset | None = UNSET,
        auto_update: bool | None = None,
    ) -> Runner:
        """Update QEMU limits/defaults and, unless unset, hand over the runner.

        The limits are validated before anything is written; *organization*
        ``None`` makes the runner an instance runner (see ``set_runner_scope``).
        *auto_update* ``None`` leaves that as it is.
        """
        runner = self.get_runner(runner_id)
        updated_fields = dict(fields)
        for key, value in updated_fields.items():
            setattr(runner, key, value)
        if updated_fields:
            validate_runner_qemu_limits(runner)
        if not isinstance(organization, Unset):
            self.set_runner_scope(runner_id, organization)
        if updated_fields:
            self.runners.update_qemu_settings(runner, **updated_fields)
        if auto_update is not None:
            self.runner_updates.set_automatic(runner_id, enabled=auto_update)
        return self.get_runner(runner_id)

    def list_runners(self, organization_id: uuid.UUID | None = None) -> list[Runner]:
        """Return all registered runners, or those serving an organization.

        An organization is served by its own runners and the instance runners.
        """
        if organization_id:
            return list(self.runners.list_serving(organization_id))
        return list(self.runners.list_all())

    def get_runner(self, runner_id: uuid.UUID) -> Runner:
        """Return a runner by ID or raise RunnerNotFoundError."""
        runner = self.runners.get_by_id(runner_id)
        if runner is None:
            raise RunnerNotFoundError(str(runner_id))
        return runner

    def get_runner_or_none(self, runner_id: uuid.UUID) -> Runner | None:
        """Return a runner by ID or None (no raise)."""
        return self.runners.get_by_id(runner_id)

    def list_workspaces(
        self,
        runner_id: uuid.UUID | None = None,
        organization_id: uuid.UUID | None = None,
        visible_to: User | None = None,
    ) -> list[Workspace]:
        """Return workspaces of an org, those *visible_to* a member when given.

        A member sees their own workspaces and those shared with the
        organization; the caller checks the membership.
        """
        workspaces = self.workspaces.list_for_scope(
            runner_id=runner_id, organization_id=organization_id, visible_to=visible_to
        )
        self._populate_workspace_activity(workspaces)
        return workspaces

    def get_workspace(self, workspace_id: uuid.UUID) -> Workspace:
        """Return a workspace by ID or raise WorkspaceNotFoundError."""
        workspace = self.get_workspace_or_none(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(str(workspace_id))
        return workspace

    def get_workspace_or_none(self, workspace_id: uuid.UUID) -> Workspace | None:
        """Return a workspace with current activity, or None when missing."""
        workspace = self.workspaces.get_by_id(workspace_id)
        if workspace is not None:
            self._populate_workspace_activity([workspace])
        return workspace

    def _populate_workspace_activity(self, workspaces: list[Workspace]) -> None:
        """Compose workspace reads with harness activity through its port."""
        if not workspaces:
            return
        busy_ids = self.harness().busy_workspace_ids(
            [workspace.id for workspace in workspaces]
        )
        for workspace in workspaces:
            workspace.has_active_harness_session = workspace.id in busy_ids
