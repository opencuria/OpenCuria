"""The runs that leave a worker, and arrive at the next one, together.

A root run waits for its subagents inside its own tool calls, so none of them
can move alone: all of them pause at one :class:`PauseGate`, hand in their state
and are given away in one step.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from apps.harness.contracts.handover import PauseGate
from apps.harness.json_types import JsonObject


class TreeBrokenError(RuntimeError):
    """A run could not move because another one of its tree could not."""

    def __init__(self) -> None:
        super().__init__(
            "The run could not move to another execution worker. "
            "Send another message to continue."
        )


@dataclass(frozen=True)
class DepartingRun:
    """One run as it leaves: whose it is and what continues it."""

    run_id: uuid.UUID
    owner_token: uuid.UUID
    state: JsonObject
    #: Nobody's token until the run is adopted. Chosen here, so that a repeated
    #: write recognises its own first attempt.
    ready_token: uuid.UUID = field(default_factory=uuid.uuid4)


#: Stores the runs of a tree for the next worker, all or none. It calls the
#: second argument in the instant in which that is certain.
StoreTree = Callable[[list[DepartingRun], Callable[[], None]], Awaitable[None]]


class RunTree:
    """A root run and the subagents it waits for, in this worker."""

    def __init__(self) -> None:
        self.gate = PauseGate()
        self._members: set[str] = set()
        self._departing: dict[str, DepartingRun] = {}
        self._handed_in = asyncio.Event()
        self._storing = False
        self._decided = asyncio.Event()
        self._departed = False
        self._ended = asyncio.Event()

    @property
    def departed(self) -> bool:
        """Whether the runs are the next worker's; nothing of them is ours."""
        return self._departed

    def enter(self, key: str) -> None:
        """Add the run *key*; it works until :meth:`leave`."""
        self._members.add(key)
        self.gate.begin()

    def leave(self, key: str) -> None:
        """Forget a run that has settled here or was given away."""
        if key not in self._members:
            return
        self._members.remove(key)
        if self.gate.leaving:
            # It ended although it was to hand in its state.
            self._decide(departed=False)
        if not self._members:
            self._ended.set()
        self.gate.end()

    async def wait_ended(self) -> None:
        """Return once no run of the tree is left here."""
        await self._ended.wait()

    async def depart(
        self, key: str, run: DepartingRun, store: StoreTree | None
    ) -> None:
        """Hand in a paused run; return once the next worker may continue it.

        The one with *store* gives all of them away. Until then a run that stops
        or fails keeps every other one here too.

        Raises:
            TreeBrokenError: When another run of the tree ended.
            asyncio.CancelledError: When this run is stopped first.
        """
        self._departing[key] = run
        self._handed_in.set()
        if store is None:
            await self._await_decision()
        else:
            try:
                await self._give_away(store)
            except BaseException:
                self._decide(departed=False)
                # Whoever stops a run that is gone finds it at its new owner.
                if not self._departed:
                    raise
        if not self._departed:
            raise TreeBrokenError

    async def _give_away(self, store: StoreTree) -> None:
        while not self._decided.is_set() and self._departing.keys() < self._members:
            self._handed_in.clear()
            await self._handed_in.wait()
        if self._decided.is_set():
            return
        self._storing = True
        await store(list(self._departing.values()), lambda: self._decide(departed=True))

    async def _await_decision(self) -> None:
        """Wait for the root; only until it stores can a stop still count."""
        stop: asyncio.CancelledError | None = None
        while not self._decided.is_set():
            try:
                await self._decided.wait()
            except asyncio.CancelledError as exc:
                stop = exc
                if not self._storing:
                    self._decide(departed=False)
        if stop is not None and not self._departed:
            raise stop

    def _decide(self, *, departed: bool) -> None:
        """Settle once whether the tree is gone."""
        if not self._decided.is_set():
            self._departed = departed
            self._decided.set()
            self._handed_in.set()
