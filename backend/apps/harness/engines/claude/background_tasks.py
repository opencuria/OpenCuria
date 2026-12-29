"""Keep the CLI's input open while a background task can still wake the agent."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import structlog
from django.conf import settings

log = structlog.get_logger(__name__)

#: Default of the ``CLAUDE_BACKGROUND_TASK_WAIT_SECONDS`` setting.
DEFAULT_BACKGROUND_TASK_WAIT_SECONDS = 6 * 60 * 60
#: Time the CLI gets to report stopped tasks before the input ends anyway.
STOP_GRACE_SECONDS = 30.0
#: CLI session states of a turn under way (``idle`` is between turns).
_TURN_STATES = frozenset({"running", "requires_action"})

StopTask = Callable[[str], Awaitable[None]]


def background_task_wait_seconds() -> float:
    """Return how long a run waits between turns for its background tasks."""
    return float(
        getattr(
            settings,
            "CLAUDE_BACKGROUND_TASK_WAIT_SECONDS",
            DEFAULT_BACKGROUND_TASK_WAIT_SECONDS,
        )
    )


class BackgroundTaskGate:
    """Decide when the CLI's input may end: no task can wake the agent any more.

    The CLI wakes the agent for a follow-up turn whenever a background task
    (shell, monitor, agent, workflow) ends, and that turn's hooks, permission
    requests and SDK MCP calls need the control channel on stdin. The SDK
    closes stdin once the CLI reports ``idle`` with no *agent* task in flight,
    so a background shell's follow-up turn would run without OpenCuria's gate.

    The gate tracks tasks of every type and releases the input once the CLI
    ended a turn (a result) or reported ``idle`` with none of them in flight.
    A task's end alone never releases: the CLI's ``idle`` before it is stale
    until the CLI took the task's notification. Between turns it waits at most
    *wait_seconds*, then stops the remaining tasks while the channel is still
    open (stopped tasks do not wake the agent; the CLI reports ``idle``).
    """

    def __init__(
        self,
        *,
        wait_seconds: float,
        stop_task: StopTask,
        on_release: Callable[[], None],
        stop_grace_seconds: float = STOP_GRACE_SECONDS,
    ) -> None:
        self._wait_seconds = wait_seconds
        self._stop_task = stop_task
        self._on_release = on_release
        self._stop_grace_seconds = stop_grace_seconds
        self._in_flight: set[str] = set()
        self._turn_ended = False
        self._turn_running = False
        self._released = asyncio.Event()
        self._timer: asyncio.Task[None] | None = None
        self._stopping = False

    @property
    def released(self) -> bool:
        """True once the input may end."""
        return self._released.is_set()

    async def wait(self) -> None:
        """Wait until the input may end."""
        await self._released.wait()

    def task_started(self, task_id: str) -> None:
        """Record a started task of any type."""
        if task_id:
            self._in_flight.add(task_id)

    def task_settled(self, task_id: str) -> None:
        """Record a task's terminal status; never releases by itself."""
        self._in_flight.discard(task_id)

    def turn_ended(self) -> None:
        """Release after a result with nothing in flight, else start waiting."""
        self._turn_ended = True
        self._turn_running = False
        if not self._in_flight:
            self.release()
        else:
            self._arm()

    def session_state(self, state: str) -> None:
        """Follow the CLI's session state: a fresh ``idle`` may release."""
        if state in _TURN_STATES:
            self._turn_running = True
            self._disarm()
            return
        if state != "idle":
            return
        self._turn_running = False
        if self._in_flight:
            self._arm()
        elif self._turn_ended:
            self.release()

    def release(self) -> None:
        """Let the input end (idempotent)."""
        if self.released:
            return
        self._released.set()
        self._disarm()
        self._on_release()

    def close(self) -> None:
        """Cancel the wait of an ending run."""
        timer, self._timer = self._timer, None
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()

    def _arm(self) -> None:
        """Start the wait between turns unless it runs already."""
        if self.released or self._timer is not None:
            return
        self._timer = asyncio.create_task(self._expire())

    def _disarm(self) -> None:
        """Stop the wait: a turn is under way (never while tasks are stopped)."""
        if not self._stopping:
            self.close()

    async def _expire(self) -> None:
        """Stop the tasks that outlived the wait while the channel is open."""
        try:
            await asyncio.sleep(self._wait_seconds)
            self._stopping = True
            await self._stop_in_flight()
            await asyncio.sleep(self._stop_grace_seconds)
            if self.released or self._turn_running:
                return
            log.error(
                "claude_background_tasks_unsettled",
                tasks=len(self._in_flight),
                secret_safe=True,
            )
            self._in_flight.clear()
            self.release()
        finally:
            self._stopping = False
            if self._timer is asyncio.current_task():
                self._timer = None

    async def _stop_in_flight(self) -> None:
        """Stop every task still in flight; forget those the CLI cannot stop."""
        tasks = sorted(self._in_flight)
        log.warning(
            "claude_background_task_wait_exceeded",
            tasks=len(tasks),
            wait_seconds=self._wait_seconds,
        )
        for task_id in tasks:
            try:
                await self._stop_task(task_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                # The CLI does not know the task (its end frame went missing),
                # so it cannot wake the agent for it either.
                log.warning(
                    "claude_background_task_stop_failed",
                    exc_info=True,
                    secret_safe=True,
                )
                self._in_flight.discard(task_id)
