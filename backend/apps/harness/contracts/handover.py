"""How a running turn pauses, so that another worker continues it.

A run tree (a root run and the subagents its calls wait for) shares one
:class:`PauseGate`. Whoever works for the tree holds one unit of its work and
gives it back wherever the turn can be continued from its state alone: at a step
boundary, before a tool starts, while the user is asked, while a subagent runs,
and before a provider is tried again. The tree may leave as soon as nobody works;
from then on every resting place raises :class:`RunPausing`, and the engine returns
its state.

An engine that supports this gets the gate as ``RunOptions.pause`` and returns
``RunResult(finish_reason=HANDOVER_FINISH, handover=<state>)``; the next worker
calls it with that state as ``RunOptions.resume``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from enum import IntEnum
from typing import TypeVar

#: Finish reason of a turn that another worker continues.
HANDOVER_FINISH = "handover"
#: Result of a call that was put off and that the model did not ask for again.
SKIPPED_CALL_OUTPUT = "This call was not carried out; the agent went on without it."

_Result = TypeVar("_Result")


class RunPausing(BaseException):
    """Unwinds a turn that leaves this worker; its state holds all it needs.

    Deliberately no ``Exception``: no tool or run boundary may turn it into a
    result or a failure.
    """


class HandoverStateError(RuntimeError):
    """This release cannot continue a run from the state it was handed over with."""

    def __init__(self) -> None:
        super().__init__(
            "The run moved to another execution worker, which could not read its "
            "state. Please send your message again."
        )


class HandoverFailedError(RuntimeError):
    """A run that began to leave its worker cannot; it ends with this reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(
            f"The run could not move to another execution worker: {reason}. "
            "Send another message to continue."
        )


class PauseLevel(IntEnum):
    """How urgently the worker wants its runs to leave."""

    #: Nobody asked.
    STAY = 0
    #: A tree that waits for its user leaves.
    WAITING = 1
    #: Every tree leaves at its next safe point; nothing new starts until then.
    SAFE_POINT = 2
    #: The same, even if the tree loses something that only lives in its run.
    ALWAYS = 3


class PauseGate:
    """Decides when the runs of one tree may leave their worker.

    All of it happens on the worker's event loop. Leaving is final: it is
    decided in the instant in which nobody works, so no effect can follow it.
    A gate nobody makes a request to never holds and never leaves, and one at
    which nobody worked yet waits for its runs to come.
    """

    def __init__(self) -> None:
        self._level = PauseLevel.STAY
        self._working = 0
        self._entered = False
        self._asking = 0
        self._leaving = asyncio.Event()
        self._changed = asyncio.Event()
        self._anchors: list[tuple[Callable[[], bool], bool]] = []
        self._watchers: list[Callable[[], None]] = []

    @property
    def leaving(self) -> bool:
        """Whether the tree is on its way out; it does not come back."""
        return self._leaving.is_set()

    @property
    def idle(self) -> bool:
        """Whether nobody works for the tree in this instant."""
        return not self._working

    @property
    def asking(self) -> bool:
        """Whether the tree waits for its user and nobody works meanwhile."""
        return self._asking > 0 and self.idle

    def request(self, level: PauseLevel) -> None:
        """Ask the tree to leave; the last request counts, ``STAY`` withdraws it."""
        if level != self._level:
            self._level = level
            self._wake()
            self._consider()

    def anchor(self, holds: Callable[[], bool], *, firm: bool = False) -> None:
        """Keep the tree here while *holds()* tells that leaving loses something.

        Only ``PauseLevel.ALWAYS`` leaves it behind, and not even that what is
        *firm*. Whoever ends the reason calls :meth:`reconsider`, unless the
        tree works at that time.
        """
        self._anchors.append((holds, firm))

    def pressing(self, own: Callable[[], bool]) -> PauseLevel:
        """Return the request that only the anchor *own* keeps from the tree.

        An engine whose turn rests nowhere by itself asks for it before it brings
        the turn to rest. ``STAY`` while that would be in vain: another anchor
        holds, or ``WAITING`` is asked of a tree that does not wait for its user.
        """
        if self.leaving or self._anchored(but=own):
            return PauseLevel.STAY
        if self._level is PauseLevel.WAITING and not self.asking:
            return PauseLevel.STAY
        return self._level

    def watch(self, changed: Callable[[], None]) -> None:
        """Call *changed* whenever a request, the work or an anchor changes."""
        self._watchers.append(changed)

    def reconsider(self) -> None:
        """Look again whether the tree may leave, now that an anchor let go."""
        self._consider()

    def begin(self) -> None:
        """Count one more who works for the tree."""
        self._working += 1
        self._entered = True
        self._notify()

    def end(self) -> None:
        """Count one less; the tree may leave in this instant."""
        self._working -= 1
        self._consider()

    @contextmanager
    def resting(self, *, for_user: bool = False) -> Generator[None]:
        """Let the tree leave while the block waits; it may be waited again.

        Raises:
            RunPausing: On the way out of the block, when the tree is leaving.
        """
        self._asking += for_user
        self.end()
        try:
            yield
        finally:
            self._asking -= for_user
            self.begin()
        if self.leaving:
            raise RunPausing

    async def rest(
        self, work: Awaitable[_Result], *, for_user: bool = False
    ) -> _Result:
        """Wait for *work* while the tree may leave.

        *work* is cancelled when the tree leaves and must be repeatable then:
        its result only counts once this returns.

        Raises:
            RunPausing: When the tree is leaving.
        """
        waiting = asyncio.ensure_future(work)
        leaving = asyncio.ensure_future(self._leaving.wait())
        try:
            with self.resting(for_user=for_user):
                await asyncio.wait(
                    {waiting, leaving}, return_when=asyncio.FIRST_COMPLETED
                )
        finally:
            unfinished = [task for task in (waiting, leaving) if not task.done()]
            for task in unfinished:
                task.cancel()
            await asyncio.gather(waiting, leaving, return_exceptions=True)
        return waiting.result()

    async def clearance(self) -> None:
        """Pass a safe point; nothing begins here while the tree is to leave.

        Raises:
            RunPausing: When the tree is leaving.
        """
        while self._holding():
            self._changed.clear()
            await self.rest(self._changed.wait())

    def _anchored(self, *, but: Callable[[], bool] | None = None) -> bool:
        return any(
            holds()
            for holds, firm in self._anchors
            if holds is not but and (firm or self._level < PauseLevel.ALWAYS)
        )

    def _holding(self) -> bool:
        return self.leaving or (
            self._level >= PauseLevel.SAFE_POINT and not self._anchored()
        )

    def _wake(self) -> None:
        """Let everybody held at a safe point look again."""
        self._changed.set()

    def _notify(self) -> None:
        for changed in self._watchers:
            changed()

    def _consider(self) -> None:
        """Leave if nobody works and the request covers it."""
        self._notify()
        if self._working or not self._entered or self.leaving:
            return
        if self._level is PauseLevel.STAY:
            return
        if self._level is PauseLevel.WAITING and not self._asking:
            return
        if self._anchored():
            self._wake()
            return
        self._leaving.set()
