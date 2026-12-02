"""Runner desktop events: started, process, viewer released and stopped."""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async

from common import realtime
from common.generated import realtime_frontend as frontend_events

from .terminal_sessions import load_runner_task

if TYPE_CHECKING:
    from apps.runners.repositories.lifecycle import TaskRepository
    from apps.runners.repositories.workspaces import WorkspaceRepository
    from apps.runners.services.infra.ownership import OwnershipService
    from apps.runners.services.infra.session_store import SessionStoreService
    from apps.runners.services.ports import RunnerTransport
    from apps.runners.services.session_state import InteractiveSessionState

logger = logging.getLogger(__name__)


class DesktopEventsService:
    """Apply desktop events only from the runner that owns the workspace."""

    def __init__(
        self,
        *,
        tasks: type[TaskRepository],
        workspaces: type[WorkspaceRepository],
        state: InteractiveSessionState,
        ownership: OwnershipService,
        runner_transport: RunnerTransport,
        session_store: SessionStoreService,
    ) -> None:
        """Compose this service from explicit collaborators."""
        self.tasks = tasks
        self.workspaces = workspaces
        self.state = state
        self.ownership = ownership
        self.runner_transport = runner_transport
        self.session_store = session_store

    async def _accept_desktop_event(
        self,
        workspace_id: str,
        runner_id: str,
        *,
        epoch: str,
        generation: int,
        active: bool = True,
    ) -> bool:
        """Accept a desktop event only from the workspace's runner, in order.

        Every runner desktop event passes this one check, so a runner of any
        tenant can never record or clear another workspace's desktop state.
        """
        if not await self.ownership.desktop_event_owned_by_runner(
            workspace_id, runner_id
        ):
            return False
        if self.session_store.desktop_state_is_stale(
            workspace_id,
            epoch=epoch,
            generation=generation,
            runner_id=runner_id,
            active=active,
        ):
            logger.info(
                "Ignoring stale desktop event: workspace=%s generation=%s epoch=%s",
                workspace_id,
                generation,
                epoch,
            )
            return False
        return True

    async def handle_desktop_started(
        self,
        task_id: str | None,
        workspace_id: str,
        port: int,
        guest_ip: str,
        runner_id: str,
        *,
        viewer: bool,
        computer_use: bool,
        mcp: bool,
        holder_count: int,
        generation: int,
        epoch: str,
    ) -> None:
        """Handle desktop:started after a viewer lease is acquired."""
        if not await self._accept_desktop_event(
            workspace_id, runner_id, epoch=epoch, generation=generation
        ):
            return

        task = None
        if task_id:
            task = await load_runner_task(
                self.tasks, self.ownership, task_id, workspace_id, runner_id
            )
            if task is None:
                return

        recorded = self.session_store.record_active_desktop(
            workspace_id,
            {
                "mcp": mcp,
                "holder_count": holder_count,
                "generation": generation,
                "epoch": epoch,
                "port": port,
                "guest_ip": guest_ip,
                "viewer": viewer,
                "computer_use": computer_use,
            },
            runner_id=runner_id,
        )
        if not recorded:
            return

        if task:
            await sync_to_async(self.tasks.complete)(task)

        logger.info(
            "Desktop started: workspace=%s, port=%s, ip=%s",
            workspace_id,
            port,
            guest_ip,
        )

        if not task_id:
            return

        await realtime.emit_to_frontend(
            frontend_events.DESKTOP_STARTED,
            {
                "workspace_id": workspace_id,
                "task_id": task_id,
                "proxy_url": f"/ws/desktop/{workspace_id}/",
                "computer_use_active": bool(
                    (self.session_store.get_desktop_info(workspace_id) or {}).get(
                        "computer_use"
                    )
                ),
                **self.session_store.desktop_public_summary(workspace_id),
            },
            workspace_id,
        )

    async def handle_desktop_process(
        self,
        workspace_id: str,
        port: int,
        guest_ip: str,
        runner_id: str,
        *,
        viewer: bool,
        computer_use: bool,
        mcp: bool,
        holder_count: int,
        generation: int,
        epoch: str,
    ) -> None:
        """Record live desktop process routing without a viewer acquire.

        Harness-induced hold/ensure announcements reuse the same cache path
        as reconnect announcements, but must also refresh the frontend proxy
        state immediately: without this, the viewer keeps a stale lease view
        until the next heartbeat. Ownership is validated against the real
        workspace owner (not just the in-memory cache) so a stray runner
        cannot hijack another runner's desktop even with an empty cache.
        """
        if not await self._accept_desktop_event(
            workspace_id, runner_id, epoch=epoch, generation=generation
        ):
            return

        recorded = self.session_store.record_active_desktop(
            workspace_id,
            {
                "mcp": mcp,
                "holder_count": holder_count,
                "generation": generation,
                "epoch": epoch,
                "port": port,
                "guest_ip": guest_ip,
                "viewer": viewer,
                "computer_use": computer_use,
            },
            runner_id=runner_id,
        )
        if not recorded:
            return
        updated = self.session_store.get_desktop_info(workspace_id) or {}
        logger.info(
            "Desktop process announced: workspace=%s, viewer=%s, computer_use=%s",
            workspace_id,
            updated.get("viewer", False),
            updated.get("computer_use", False),
        )
        await realtime.emit_to_frontend(
            frontend_events.DESKTOP_STARTED,
            {
                "workspace_id": workspace_id,
                "proxy_url": f"/ws/desktop/{workspace_id}/",
                "computer_use_active": bool(updated.get("computer_use")),
                **self.session_store.desktop_public_summary(workspace_id),
            },
            workspace_id,
        )

    async def handle_desktop_viewer_released(
        self,
        task_id: str,
        workspace_id: str,
        runner_id: str,
        *,
        computer_use_active: bool,
        viewer_held: bool,
        mcp: bool,
        holder_count: int,
        generation: int,
        epoch: str,
    ) -> None:
        """Handle viewer lease release while the desktop process stays up.

        Ownership is validated against the real workspace owner (not just
        the in-memory cache) so a foreign runner can never clear another
        runner's desktop state, even with an empty cache.
        """
        if not await self._accept_desktop_event(
            workspace_id, runner_id, epoch=epoch, generation=generation
        ):
            return

        task = await sync_to_async(self.tasks.get_by_id)(uuid.UUID(task_id))
        if task:
            if not self.ownership.validate_task_runner(task, runner_id):
                return
            await sync_to_async(self.tasks.complete)(task)

        if self.session_store.desktop_state_is_stale(
            workspace_id,
            epoch=epoch,
            generation=generation,
            runner_id=runner_id,
        ):
            return

        current = self.state.desktops.get(workspace_id)
        if current is not None:
            updated = dict(current)
            updated.update(
                viewer=viewer_held,
                computer_use=computer_use_active,
                mcp=mcp,
                holder_count=holder_count,
                generation=generation,
                epoch=epoch,
            )
            if not self.session_store.record_active_desktop(
                workspace_id,
                updated,
                runner_id=runner_id,
            ):
                return

        logger.info(
            "Desktop viewer released: workspace=%s, computer_use=%s",
            workspace_id,
            computer_use_active,
        )
        await realtime.emit_to_frontend(
            frontend_events.DESKTOP_VIEWER_RELEASED,
            {
                "workspace_id": workspace_id,
                "task_id": task_id,
                "computer_use_active": bool(
                    (self.session_store.get_desktop_info(workspace_id) or {}).get(
                        "computer_use", False
                    )
                ),
                **self.session_store.desktop_public_summary(workspace_id),
            },
            workspace_id,
        )

    async def handle_desktop_stopped(
        self,
        task_id: str | None,
        workspace_id: str,
        runner_id: str,
        *,
        generation: int,
        epoch: str,
    ) -> None:
        """Handle desktop:stopped event from a runner.

        ``task_id`` is optional: harness-induced releases announce the stop
        without a viewer task, while manual stops still complete theirs.
        Ownership is validated against the real workspace owner (not just
        the in-memory cache) so a foreign runner can never clear another
        runner's desktop state, even with an empty cache.
        """
        if not await self._accept_desktop_event(
            workspace_id,
            runner_id,
            epoch=epoch,
            generation=generation,
            active=False,
        ):
            return

        task = None
        if task_id:
            try:
                task_uuid = uuid.UUID(str(task_id))
            except (ValueError, TypeError, AttributeError):
                logger.warning(
                    "desktop:stopped rejected: invalid task_id %s",
                    task_id,
                )
                return
            task = await sync_to_async(self.tasks.get_by_id)(task_uuid)
            if task:
                if not self.ownership.validate_task_runner(task, runner_id):
                    return
                await sync_to_async(self.tasks.complete)(task)

        # Task lookup/completion above can yield to newer process announcements.
        # Recheck immediately before cache removal so delayed stops cannot win.
        if self.session_store.desktop_state_is_stale(
            workspace_id,
            epoch=epoch,
            generation=generation,
            runner_id=runner_id,
            active=False,
        ):
            return

        self.session_store.remember_desktop_state(
            workspace_id,
            epoch=epoch,
            generation=generation,
            runner_id=runner_id,
            active=False,
        )
        self.state.desktops.pop(workspace_id, None)
        self.state.desktop_runners.pop(workspace_id, None)

        logger.info("Desktop stopped: workspace=%s", workspace_id)

        await realtime.emit_to_frontend(
            frontend_events.DESKTOP_STOPPED,
            {
                "workspace_id": workspace_id,
                "task_id": task_id,
                "generation": generation,
                "epoch": epoch,
            },
            workspace_id,
        )
