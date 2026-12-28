"""Where a turn of the Claude CLI rests, so that another worker may continue it.

The CLI carries the turn out in a process of its own; OpenCuria sees it through
the CLI's hooks. The main agent rests while its calls wait in their PreToolUse
hook and none of its other calls runs: the CLI does nothing then, and every
waiting call can still be put off.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from typing import Any

from claude_agent_sdk import TERMINAL_TASK_STATUSES

from apps.harness.contracts.handover import PauseGate
from apps.harness.json_types import dict_items, is_object


class SafePoint:
    """Tells the :class:`PauseGate` of a run tree when its Claude turn rests.

    Background tasks end with the CLI, so nothing takes the turn away from
    them. A call that runs in the foreground, a subagent as well, is waited for.
    """

    def __init__(self, gate: PauseGate) -> None:
        self._gate = gate
        #: The main agent's calls that wait in their hook.
        self._waiting = 0
        #: The main agent's calls the CLI carries out.
        self._running: set[str] = set()
        self._tasks: set[str] = set()
        #: No other worker could go on with the turn.
        self._stays = False
        self._resting = False
        self._closed = False
        gate.anchor(lambda: self._stays or bool(self._tasks), firm=True)

    @property
    def leaving(self) -> bool:
        """Whether the turn goes on in another worker; nothing begins here."""
        return self._gate.leaving

    @contextmanager
    def hook(self, *, main: bool) -> Generator[None]:
        """Count a PreToolUse hook as work of its own; *main* agent or subagent."""
        self._gate.begin()
        self._waiting += main
        self._balance()
        try:
            yield
        finally:
            self._waiting -= main
            self._balance()
            self._gate.end()

    async def clearance(self) -> None:
        """Let a call of the main agent pass, unless the turn is to leave.

        Raises:
            RunPausing: When the turn is leaving.
        """
        await self._gate.clearance()

    def begin_call(self, call_id: str) -> None:
        """Record a call of the main agent that its open hook lets through."""
        self._running.add(call_id)
        self._balance()

    def end_call(self, call_id: str) -> None:
        """Forget a call that has its result, whoever made it."""
        self._running.discard(call_id)
        self._balance()

    def close(self) -> None:
        """Rest no more: the CLI is gone, the run settles its turn itself."""
        self._closed = True
        self._stays = False
        self._tasks.clear()
        self._balance()

    def stay(self) -> None:
        """Let the turn end here: no other worker could go on with it."""
        self._stays = not self._closed

    def observe(self, frame: Mapping[str, Any]) -> None:
        """Follow the background tasks in the order in which the CLI reports them.

        Read before the CLI's next hook request, a task that a call began is
        known before the turn could leave at the call after it.
        """
        if frame.get("type") != "system":
            return
        kind, task = frame.get("subtype"), str(frame.get("task_id") or "")
        if kind == "background_tasks_changed":
            self._tasks = {
                str(entry.get("task_id")) for entry in dict_items(frame.get("tasks"))
            }
        elif kind == "task_started":
            # A foreground task is part of the call that waits for it.
            if task and frame.get("is_backgrounded") is not False:
                self._tasks.add(task)
        elif kind == "task_notification" or _ends_task(kind, frame):
            self._tasks.discard(task)
        else:
            return
        if not self._tasks:
            self._gate.reconsider()

    def _balance(self) -> None:
        """Give the turn's own unit of work back while it rests."""
        rests = self._waiting > 0 and not self._running and not self._closed
        if rests == self._resting:
            return
        self._resting = rests
        if rests:
            self._gate.end()
        else:
            self._gate.begin()


def _ends_task(kind: object, frame: Mapping[str, Any]) -> bool:
    """Return whether *frame* reports the end of a task."""
    patch = frame.get("patch")
    return (
        kind == "task_updated"
        and is_object(patch)
        and patch.get("status") in TERMINAL_TASK_STATUSES
    )
