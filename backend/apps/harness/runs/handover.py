"""When the runs of this worker leave it, and when it takes over waiting ones.

The worker says when its runs are to leave. Each :class:`RunTree` finds the
moment itself: at once while it waits for the user, else at the next safe point.
A control request holds a run in place while it is carried out, waits for one
that is on its way out, and fetches one that waits for this worker.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from weakref import WeakSet

import structlog

from apps.harness.contracts.handover import PauseLevel
from apps.harness.models.sessions import HarnessSession
from common.exceptions import ConflictError

from .carried_run import PAUSABLE_ENGINES
from .resumption import RunResumption
from .run_tree import RunTree
from .state import RunRegistry

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class RunHandoverPorts:
    """The runs of this worker and the adoption of waiting ones."""

    resumption: Callable[[], RunResumption]
    run_registry: RunRegistry


class RunHandovers:
    """Decides for all runs of one worker when they may leave it."""

    def __init__(self, ports: RunHandoverPorts) -> None:
        self.ports = ports
        self._level = PauseLevel.STAY
        self._timer: asyncio.TimerHandle | None = None
        #: Also those whose runs are only about to begin here.
        self._trees: WeakSet[RunTree] = WeakSet()
        #: One adoption at a time; nobody else sees a run that is half here.
        self._adopting = asyncio.Lock()

    def tree_for(self, engine_id: str, session: HarnessSession) -> RunTree | None:
        """Return the tree a new run belongs to; None when it cannot move.

        A subagent moves with the run that waits for it.
        """
        if engine_id not in PAUSABLE_ENGINES:
            return None
        if session.parent_id is not None:
            return self.ports.run_registry.get_tree(str(session.parent_id))
        return self._new_tree()

    def _new_tree(self) -> RunTree:
        tree = RunTree()
        self._trees.add(tree)
        tree.gate.request(self._level)
        return tree

    def request(self, *, delay: float) -> None:
        """Let waiting runs leave now and the others in *delay* seconds.

        Without a delay nothing but its work keeps a run here.
        """
        self._stop_timer()
        if delay <= 0:
            self._ask(PauseLevel.ALWAYS)
            return
        self._ask(PauseLevel.WAITING)
        self._timer = asyncio.get_running_loop().call_later(
            delay, self._ask, PauseLevel.SAFE_POINT
        )

    def withdraw(self) -> None:
        """Keep the runs that are not on their way out yet."""
        self._stop_timer()
        self._ask(PauseLevel.STAY)

    async def join(self) -> None:
        """Return once every run that can move has left or ended."""
        while trees := self.ports.run_registry.trees():
            for tree in trees:
                await tree.wait_ended()

    async def adopt_ready(self) -> None:
        """Continue every run that waits for the active worker, if this is it."""
        resumption = self.ports.resumption()
        for session_id in await resumption.list_waiting():
            try:
                async with self._adopting:
                    await resumption.adopt(session_id, self._new_tree())
            except ConflictError:
                log.info("harness_run_not_adopted", session_id=str(session_id))
            except Exception:
                # One run that cannot be adopted now must not keep the others.
                log.exception(
                    "harness_run_adoption_failed",
                    session_id=str(session_id),
                    secret_safe=True,
                )

    @asynccontextmanager
    async def attending(self, session_id: uuid.UUID) -> AsyncGenerator[None]:
        """Keep the chat's run in place while a control request works on it.

        Raises:
            ConflictError: When the run is another worker's to continue.
        """
        tree = await self._hold(session_id)
        try:
            yield
        finally:
            if tree is not None:
                tree.gate.end()

    async def _hold(self, session_id: uuid.UUID) -> RunTree | None:
        """Return the tree of the chat's run, held here; None if none can move."""
        key, registry = str(session_id), self.ports.run_registry
        while True:
            async with self._adopting:
                tree = registry.get_tree(key)
                if tree is None:
                    return await self._fetch(session_id)
                if not tree.gate.leaving:
                    tree.gate.begin()
                    return tree
            await tree.wait_ended()

    async def _fetch(self, session_id: uuid.UUID) -> RunTree | None:
        """Adopt the chat's run if it waits for a worker, and hold it here.

        It is held from the start: while this worker is stopping it would be on
        its way out again at once, and the request would run after it for ever.
        """
        key, tree = str(session_id), self._new_tree()
        tree.gate.begin()
        try:
            await self.ports.resumption().adopt(session_id, tree)
        except BaseException as error:
            tree.gate.end()
            if isinstance(error, ConflictError):
                # A stop announced here is carried out by the run's next worker.
                self.ports.run_registry.clear_abort(key)
            raise
        if self.ports.run_registry.get_tree(key) is not tree:
            return None  # Nothing waited, or it could not be continued.
        return tree

    def _ask(self, level: PauseLevel) -> None:
        self._level = level
        for tree in list(self._trees):
            tree.gate.request(level)

    def _stop_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
