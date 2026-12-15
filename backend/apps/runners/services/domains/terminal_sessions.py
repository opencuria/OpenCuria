"""Terminal PTY sessions between clients and workspace runners."""

from __future__ import annotations

import time
import uuid
from typing import TYPE_CHECKING, Protocol

import structlog
from asgiref.sync import sync_to_async

from apps.runners.enums import TaskType
from apps.runners.exceptions import (
    WorkspaceNotFoundError,
)
from apps.runners.repositories.lifecycle import NewTask
from apps.runners.services.session_state import TerminalRoute, TerminalStart
from common import realtime
from common.generated import realtime_frontend as frontend_events
from common.generated import realtime_runner as runner_events
from common.utils import generate_uuid
from common.workspace_sharing import WorkspaceAccess

if TYPE_CHECKING:
    from apps.runners.models.runners import Runner
    from apps.runners.models.workspaces import Task, Workspace
    from apps.runners.repositories.lifecycle import TaskRepository
    from apps.runners.services.infra.ownership import OwnershipService
    from apps.runners.services.ports import RunnerRepositories, RunnerTransport
    from apps.runners.services.session_state import InteractiveSessionState

logger = structlog.get_logger(__name__)


#: Requests whose runner never confirmed a PTY are forgotten after this long.
TERMINAL_START_RETENTION_SECONDS = 600


class WorkspaceUseCheck(Protocol):
    """Whether a member may still use a workspace (``WorkspaceAccessService``)."""

    def can_user_access_workspace(
        self, user_id: int | str, workspace_id: str, *, access: WorkspaceAccess
    ) -> bool:
        """Return whether an active member of the org may reach it with *access*."""
        ...


async def load_runner_task(
    tasks: type[TaskRepository],
    ownership: OwnershipService,
    task_id: object,
    workspace_id: str,
    runner_id: str | None,
) -> Task | None:
    """Return the task only when it belongs to this runner and workspace."""
    try:
        task_uuid = uuid.UUID(str(task_id))
    except (ValueError, TypeError, AttributeError):
        task_uuid = None
    task = (
        await sync_to_async(tasks.get_by_id)(task_uuid)
        if task_uuid is not None
        else None
    )
    if task is None or str(task.workspace_id) != str(workspace_id):
        logger.warning(
            "runner_event_rejected",
            reason="task of another workspace",
            task_id=task_id,
            workspace_id=workspace_id,
        )
        return None
    if not ownership.validate_task_runner(task, runner_id):
        return None
    return task


class TerminalSessionsService:
    """Terminal PTY sessions: start, runner events, client input and leases."""

    def __init__(
        self,
        repositories: RunnerRepositories,
        *,
        state: InteractiveSessionState,
        ownership: OwnershipService,
        runner_transport: RunnerTransport,
        workspace_access: WorkspaceUseCheck,
    ) -> None:
        """Compose this service from explicit collaborators."""
        self.tasks = repositories.tasks
        self.workspaces = repositories.workspaces
        self.state = state
        self.ownership = ownership
        self.runner_transport = runner_transport
        self.workspace_access = workspace_access

    async def start_terminal(
        self,
        workspace_id: uuid.UUID,
        cols: int = 80,
        rows: int = 24,
        *,
        user_id: uuid.UUID | str | None = None,
        client_id: str | None = None,
    ) -> Task:
        """Dispatch a start_terminal task to the runner.

        ``client_id`` is the requesting frontend connection; the terminal is
        bound to it once the runner confirms the PTY (see
        :meth:`handle_terminal_started`). Returns the Task record.
        """
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(str(workspace_id))

        self.ownership.ensure_workspace_available(workspace)
        runner = self.ownership.running_runner(workspace, "to start a terminal")

        task_id = generate_uuid()
        task = await sync_to_async(self.tasks.create)(
            NewTask(
                task_id=task_id,
                runner=runner,
                task_type=TaskType.START_TERMINAL,
                workspace=workspace,
            )
        )

        self._remember_terminal_start(
            str(task_id),
            TerminalStart(
                workspace_id=str(workspace_id),
                user_id=str(user_id) if user_id is not None else None,
                client_id=client_id or None,
                requested_at=time.monotonic(),
            ),
        )
        await self.runner_transport.emit_to_runner(
            runner,
            runner_events.TASK_START_TERMINAL,
            {
                "task_id": str(task_id),
                "workspace_id": str(workspace_id),
                "cols": cols,
                "rows": rows,
            },
        )

        await sync_to_async(self.tasks.mark_in_progress)(task)
        logger.info(
            "start_terminal_dispatched",
            runner_id=str(runner.id),
            workspace_id=workspace_id,
            task_id=task_id,
        )
        await sync_to_async(self.workspaces.touch_activity)(workspace)
        return task

    def _remember_terminal_start(self, task_id: str, start: TerminalStart) -> None:
        """Track a requester until the runner confirms; forget stale requests."""
        starts = self.state.terminal_starts
        cutoff = start.requested_at - TERMINAL_START_RETENTION_SECONDS
        stale = [key for key, item in starts.items() if item.requested_at < cutoff]
        for key in stale:
            starts.pop(key, None)
        starts[task_id] = start

    @staticmethod
    def _terminal_owners(start: TerminalStart | None, workspace_id: str) -> set[str]:
        """Resolve the connected frontend clients that requested a terminal.

        A named requesting connection owns it while it is connected and
        belongs to the requester; without one, the requester's clients
        watching the workspace do. Unknown requesters own nothing, so nobody
        can keep such a terminal alive.
        """
        if start is None or start.user_id is None:
            return set()
        if start.client_id:
            if realtime.frontend_user(start.client_id) == start.user_id:
                return {start.client_id}
            return set()
        return realtime.workspace_subscribers(workspace_id, start.user_id)

    async def handle_terminal_started(
        self,
        task_id: str,
        workspace_id: str,
        terminal_id: str,
        runner_id: str | None = None,
    ) -> None:
        """Bind a confirmed PTY to its requester, or close it when none is left.

        Only this runner's start task for this workspace may announce a PTY.
        """
        task = await load_runner_task(
            self.tasks, self.ownership, task_id, workspace_id, runner_id
        )
        if task is None:
            return
        await sync_to_async(self.tasks.complete)(task)

        start = self.state.terminal_starts.pop(task_id, None)
        owners = self._terminal_owners(start, workspace_id)
        if not owners:
            logger.info(
                "terminal_unowned_closing",
                workspace_id=workspace_id,
                terminal_id=terminal_id,
            )
            await self._close_runner_terminal(workspace_id, terminal_id)
            await realtime.emit_to_frontend(
                frontend_events.WORKSPACE_ERROR,
                {
                    "workspace_id": workspace_id,
                    "task_id": task_id,
                    "error": "Terminal client disconnected before the shell started",
                },
                workspace_id,
            )
            return

        self.state.terminals[terminal_id] = TerminalRoute(
            workspace_id=workspace_id,
            runner_id=runner_id,
            owners=owners,
            user_id=start.user_id if start is not None else None,
        )
        logger.info(
            "terminal_started", workspace_id=workspace_id, terminal_id=terminal_id
        )

        await realtime.emit_to_clients(
            frontend_events.TERMINAL_STARTED,
            {
                "workspace_id": workspace_id,
                "terminal_id": terminal_id,
                "task_id": task_id,
            },
            owners,
        )

    async def handle_terminal_output(
        self,
        workspace_id: str,
        terminal_id: str,
        data: str,
        runner_id: str | None = None,
    ) -> None:
        """Handle terminal:output from runner — forward to frontend (no DB).

        Runner ownership is validated against the in-memory cache populated
        when the terminal session was started, so no DB lookup is required
        on the hot path.
        """
        if not self._route_accepts(terminal_id, workspace_id, runner_id):
            logger.warning(
                "terminal_output_rejected",
                terminal_id=terminal_id,
                workspace_id=workspace_id,
                runner_id=runner_id,
            )
            return

        route = self.state.terminals[terminal_id]
        await realtime.emit_to_clients(
            frontend_events.TERMINAL_OUTPUT,
            {
                "workspace_id": workspace_id,
                "terminal_id": terminal_id,
                "data": data,
            },
            route.owners,
        )

    def _route_accepts(
        self, terminal_id: str, workspace_id: str, runner_id: str | None
    ) -> bool:
        """Accept runner events only for a known route of that workspace and runner.

        Only the clients that started a terminal receive its events, and
        lease expiry closes runner PTYs without a route.
        """
        route = self.state.terminals.get(terminal_id)
        if route is None or route.workspace_id != workspace_id:
            return False
        return not (runner_id and route.runner_id and route.runner_id != runner_id)

    async def handle_terminal_closed(
        self,
        workspace_id: str,
        terminal_id: str,
        runner_id: str | None = None,
        reason: str | None = None,
    ) -> None:
        """Drop the route of a PTY the runner ended and tell its clients why."""
        if not self._route_accepts(terminal_id, workspace_id, runner_id):
            logger.warning(
                "terminal_closed_rejected",
                terminal_id=terminal_id,
                workspace_id=workspace_id,
                runner_id=runner_id,
            )
            return

        route = self.state.terminals.pop(terminal_id)
        logger.info(
            "terminal_closed",
            workspace_id=workspace_id,
            terminal_id=terminal_id,
            reason=reason,
        )
        payload: frontend_events.TerminalClosed = {
            "workspace_id": workspace_id,
            "terminal_id": terminal_id,
        }
        if reason:
            payload["reason"] = reason
        await realtime.emit_to_clients(
            frontend_events.TERMINAL_CLOSED, payload, route.owners
        )

    async def release_frontend_terminals(
        self, sid: str, workspace_id: str | None = None
    ) -> None:
        """Detach a frontend client; close terminals it was the last owner of.

        Called when the client disconnects (all workspaces) or unsubscribes
        from one workspace, so terminals never outlive the client using them.
        """
        orphaned: list[tuple[str, str]] = []
        for terminal_id, route in list(self.state.terminals.items()):
            if sid not in route.owners:
                continue
            if workspace_id is not None and route.workspace_id != workspace_id:
                continue
            route.owners.discard(sid)
            if not route.owners:
                self.state.terminals.pop(terminal_id, None)
                orphaned.append((route.workspace_id, terminal_id))
        for orphan_workspace_id, terminal_id in orphaned:
            logger.info(
                "terminal_detached_closing",
                workspace_id=orphan_workspace_id,
                terminal_id=terminal_id,
            )
            try:
                await self._close_runner_terminal(orphan_workspace_id, terminal_id)
            except Exception:
                # The runner closes it on its own once lease renewals stop.
                logger.warning(
                    "terminal_detached_close_failed",
                    terminal_id=terminal_id,
                    exc_info=True,
                    secret_safe=True,
                )

    async def renew_terminal_leases(self, runner: Runner) -> None:
        """Renew the runner-side leases of terminals that still have owners.

        Terminals missing from renewals (no owner, backend restart, lost
        routes) are closed by the runner after its lease timeout; so are the
        terminals of members who may no longer use the workspace.
        """
        runner_id = str(runner.id)
        leases: list[runner_events.TerminalLease] = []
        for terminal_id, route in list(self.state.terminals.items()):
            if route.runner_id != runner_id or not route.owners:
                continue
            if not await self._starter_may_use(route):
                self.state.terminals.pop(terminal_id, None)
                continue
            leases.append(
                {"terminal_id": terminal_id, "workspace_id": route.workspace_id}
            )
        if not leases:
            return
        await self.runner_transport.emit_to_runner(
            runner, runner_events.TERMINAL_RENEW, {"terminals": leases}
        )

    async def _starter_may_use(self, route: TerminalRoute) -> bool:
        """Whether the member who started a terminal may still use its workspace."""
        if route.user_id is None:
            return False
        return await sync_to_async(self.workspace_access.can_user_access_workspace)(
            route.user_id, route.workspace_id, access=WorkspaceAccess.USE
        )

    def _client_drives(self, sid: str, workspace_id: str, terminal_id: str) -> bool:
        """Whether *sid* is a client that started this terminal of the workspace."""
        route = self.state.terminals.get(terminal_id)
        return (
            route is not None
            and route.workspace_id == workspace_id
            and sid in route.owners
        )

    async def _close_runner_terminal(self, workspace_id: str, terminal_id: str) -> None:
        """Ask the owning runner to close a PTY without client-facing checks."""
        workspace = await sync_to_async(self.workspaces.get_by_id)(
            uuid.UUID(workspace_id)
        )
        if workspace is None or not workspace.runner.is_online:
            return
        await self.runner_transport.emit_to_runner(
            workspace.runner,
            runner_events.TERMINAL_CLOSE,
            {"workspace_id": workspace_id, "terminal_id": terminal_id},
        )

    async def _driven_workspace(
        self, sid: str, workspace_id: str, terminal_id: str
    ) -> Workspace | None:
        """Return the available workspace with an online runner, if *sid* drives it.

        Only the clients that started a terminal type into or resize it.
        """
        if not self._client_drives(sid, workspace_id, terminal_id):
            return None
        workspace = await self.ownership.available_workspace(uuid.UUID(workspace_id))
        if workspace is None or not workspace.runner.is_online:
            return None
        return workspace

    async def forward_terminal_input(
        self,
        workspace_id: str,
        terminal_id: str,
        data: str,
        *,
        sid: str,
    ) -> None:
        """Forward input of a client that started the terminal to the runner."""
        workspace = await self._driven_workspace(sid, workspace_id, terminal_id)
        if workspace is None:
            return
        await self.runner_transport.emit_to_runner(
            workspace.runner,
            runner_events.TERMINAL_INPUT,
            {"workspace_id": workspace_id, "terminal_id": terminal_id, "data": data},
        )
        await sync_to_async(self.workspaces.touch_activity)(workspace)

    async def forward_terminal_resize(
        self,
        workspace_id: str,
        terminal_id: str,
        cols: int,
        rows: int,
        *,
        sid: str,
    ) -> None:
        """Forward a resize of a client that started the terminal to the runner."""
        workspace = await self._driven_workspace(sid, workspace_id, terminal_id)
        if workspace is None:
            return
        await self.runner_transport.emit_to_runner(
            workspace.runner,
            runner_events.TERMINAL_RESIZE,
            {
                "workspace_id": workspace_id,
                "terminal_id": terminal_id,
                "cols": cols,
                "rows": rows,
            },
        )

    async def forward_terminal_close(
        self,
        workspace_id: str,
        terminal_id: str,
        *,
        sid: str,
    ) -> None:
        """Forward a close of a client that started the terminal to the runner.

        A terminal without a route (lost on a restart) may be closed by any
        client of the workspace; the runner ends it on lease expiry anyway.
        """
        route = self.state.terminals.get(terminal_id)
        if route is not None and not self._client_drives(
            sid, workspace_id, terminal_id
        ):
            return
        workspace = await self.ownership.available_workspace(uuid.UUID(workspace_id))
        if workspace is None:
            return
        if route is not None:
            # Stop renewing at once; the runner still confirms the close.
            self.state.terminals.pop(terminal_id, None)
        if not workspace.runner.is_online:
            return
        await self.runner_transport.emit_to_runner(
            workspace.runner,
            runner_events.TERMINAL_CLOSE,
            {
                "workspace_id": workspace_id,
                "terminal_id": terminal_id,
            },
        )
