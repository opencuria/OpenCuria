"""End managed guest processes nobody needs any more, until that is proven."""

from __future__ import annotations

import asyncio
import sqlite3
import uuid
from collections.abc import Awaitable, Callable

import structlog

from src.runtime.base import RuntimeBackend

from .workspace_targets import WorkspaceTargets

logger = structlog.get_logger(__name__)

#: Seconds until a guest that did not answer is asked again; they double.
_FIRST_RETRY = 0.5
_LONGEST_RETRY = 60.0


class ProcessEndings:
    """Ends of a service's processes that go on in the background."""

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[None]] = set()
        self._stopped = False

    def start(self, ending: Callable[[], Awaitable[None]]) -> asyncio.Task[None]:
        """Run *ending* unless this process leaves; its failure is logged."""
        task = asyncio.create_task(self._run(ending))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _run(self, ending: Callable[[], Awaitable[None]]) -> None:
        if self._stopped:
            return
        try:
            await ending()
        except Exception:
            logger.exception("guest_process_ending_failed")

    async def stop(self) -> None:
        """Leave the rest, and all that follows, to the runner's next process."""
        self._stopped = True
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)


async def note_ending(note: Awaitable[object]) -> None:
    """Record that a process has to end, for the runner's next process.

    It ends now in any case: a full disk keeps nothing alive.
    """
    try:
        await note
    except sqlite3.Error:
        logger.exception("guest_process_ending_not_recorded")


async def end_process(
    targets: WorkspaceTargets,
    workspace_id: uuid.UUID,
    instance_id: str,
    control_path: str,
) -> None:
    """End a process with everything it started; return once that is proven.

    A start of the process that is still under way comes to nothing.
    """
    pause = _FIRST_RETRY
    while not await _has_ended(targets, workspace_id, instance_id, control_path):
        await asyncio.sleep(pause)
        pause = min(2 * pause, _LONGEST_RETRY)


async def _has_ended(
    targets: WorkspaceTargets,
    workspace_id: uuid.UUID,
    instance_id: str,
    control_path: str,
) -> bool:
    """Close the process; whether it is proven that nothing of it is left."""
    try:
        runtime = targets.get_runtime(workspace_id)
    except ValueError:
        return True  # The workspace was removed with its guest.
    try:
        return await runtime.close_managed_process(instance_id, control_path)
    except Exception:
        logger.info(
            "guest_process_close_pending",
            workspace_id=str(workspace_id),
            exc_info=True,
        )
    return await _is_guest_off(runtime, instance_id)


async def _is_guest_off(runtime: RuntimeBackend, instance_id: str) -> bool:
    """Whether the runtime proves that nothing runs in the guest."""
    try:
        return (await runtime.get_workspace_status(instance_id)).is_off
    except Exception:
        logger.debug("guest_status_unknown", exc_info=True)
        return False
