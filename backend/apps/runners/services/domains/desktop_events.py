"""Runner desktop events: started, process, viewer released and stopped."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import structlog
from asgiref.sync import sync_to_async

from common import realtime
from common.generated import realtime_frontend as frontend_events
from common.generated import realtime_runner as runner_events

from .terminal_sessions import load_runner_task

if TYPE_CHECKING:
    from apps.runners.services.infra.context import RunnerInfra
    from apps.runners.services.ports import RunnerRepositories

logger = structlog.get_logger(__name__)


def _desktop_state(
    event: runner_events.DesktopStarted | runner_events.DesktopProcess,
) -> dict[str, object]:
    """Select the desktop routing and holder state of a runner announcement."""
    return {
        "mcp": event["mcp"],
        "holder_count": event["holder_count"],
        "generation": event["generation"],
        "epoch": event["epoch"],
        "port": event["port"],
        "guest_ip": event["guest_ip"],
        "viewer": event["viewer"],
        "computer_use": event["computer_use"],
    }


class DesktopEventsService:
    """Apply desktop events only from the runner that owns the workspace."""

    def __init__(self, repositories: RunnerRepositories, infra: RunnerInfra) -> None:
        """Compose this service from explicit collaborators."""
        self.tasks = repositories.tasks
        self.workspaces = repositories.workspaces
        self.state = infra.state
        self.ownership = infra.ownership
        self.runner_transport = infra.runner_transport
        self.session_store = infra.session_store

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
                "desktop_event_stale",
                workspace_id=workspace_id,
                generation=generation,
                epoch=epoch,
            )
            return False
        return True

    async def handle_desktop_started(
        self, runner_id: str, event: runner_events.DesktopStarted
    ) -> None:
        """Handle desktop:started after a viewer lease is acquired."""
        workspace_id = event["workspace_id"]
        if not await self._accept_desktop_event(
            workspace_id,
            runner_id,
            epoch=event["epoch"],
            generation=event["generation"],
        ):
            return

        task_id = event["task_id"]
        task = None
        if task_id:
            task = await load_runner_task(
                self.tasks, self.ownership, task_id, workspace_id, runner_id
            )
            if task is None:
                return

        if not self.session_store.record_active_desktop(
            workspace_id, _desktop_state(event), runner_id=runner_id
        ):
            return

        if task:
            await sync_to_async(self.tasks.complete)(task)

        logger.info(
            "desktop_started",
            workspace_id=workspace_id,
            port=event["port"],
            guest_ip=event["guest_ip"],
        )

        if not task_id:
            return

        await realtime.emit_to_frontend(
            frontend_events.DESKTOP_STARTED,
            {
                "workspace_id": workspace_id,
                "task_id": task_id,
                "proxy_url": f"/ws/desktop/{workspace_id}/",
                "computer_use_active": self._computer_use_active(workspace_id),
                **self.session_store.desktop_public_summary(workspace_id),
            },
            workspace_id,
        )

    async def handle_desktop_process(
        self, runner_id: str, event: runner_events.DesktopProcess
    ) -> None:
        """Record live desktop process routing without a viewer acquire.

        Harness-induced hold/ensure announcements reuse the same cache path
        as reconnect announcements, but must also refresh the frontend proxy
        state immediately: without this, the viewer keeps a stale lease view
        until the next heartbeat. Ownership is validated against the real
        workspace owner (not just the in-memory cache) so a stray runner
        cannot hijack another runner's desktop even with an empty cache.
        """
        workspace_id = event["workspace_id"]
        if not await self._accept_desktop_event(
            workspace_id,
            runner_id,
            epoch=event["epoch"],
            generation=event["generation"],
        ):
            return

        if not self.session_store.record_active_desktop(
            workspace_id, _desktop_state(event), runner_id=runner_id
        ):
            return
        updated = self.session_store.get_desktop_info(workspace_id) or {}
        logger.info(
            "desktop_process_announced",
            workspace_id=workspace_id,
            viewer=updated.get("viewer", False),
            computer_use=updated.get("computer_use", False),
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
        runner_id: str,
        task_id: str,
        event: runner_events.DesktopViewerReleased,
    ) -> None:
        """Handle viewer lease release while the desktop process stays up.

        Ownership is validated against the real workspace owner (not just
        the in-memory cache) so a foreign runner can never clear another
        runner's desktop state, even with an empty cache.
        """
        workspace_id = event["workspace_id"]
        epoch, generation = event["epoch"], event["generation"]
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
        if current is not None and not self.session_store.record_active_desktop(
            workspace_id,
            {
                **current,
                "viewer": event["viewer"],
                "computer_use": event["computer_use"],
                "mcp": event["mcp"],
                "holder_count": event["holder_count"],
                "generation": generation,
                "epoch": epoch,
            },
            runner_id=runner_id,
        ):
            return

        logger.info(
            "desktop_viewer_released",
            workspace_id=workspace_id,
            computer_use=event["computer_use"],
        )
        await realtime.emit_to_frontend(
            frontend_events.DESKTOP_VIEWER_RELEASED,
            {
                "workspace_id": workspace_id,
                "task_id": task_id,
                "computer_use_active": self._computer_use_active(workspace_id),
                **self.session_store.desktop_public_summary(workspace_id),
            },
            workspace_id,
        )

    def _computer_use_active(self, workspace_id: str) -> bool:
        """Tell whether computer use holds the cached desktop."""
        info = self.session_store.get_desktop_info(workspace_id) or {}
        return bool(info.get("computer_use", False))

    async def handle_desktop_stopped(
        self, runner_id: str, event: runner_events.DesktopStopped
    ) -> None:
        """Handle desktop:stopped event from a runner.

        ``task_id`` is optional: harness-induced releases announce the stop
        without a viewer task, while manual stops still complete theirs.
        Ownership is validated against the real workspace owner (not just
        the in-memory cache) so a foreign runner can never clear another
        runner's desktop state, even with an empty cache.
        """
        workspace_id = event["workspace_id"]
        task_id = event.get("task_id")
        epoch, generation = event["epoch"], event["generation"]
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
                    "desktop_stopped_rejected",
                    reason="invalid task_id",
                    task_id=task_id,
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

        logger.info("desktop_stopped", workspace_id=workspace_id)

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
