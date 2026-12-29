"""One worker's presence among the execution workers.

One loop renews the worker's row and, with one statement for all of them, the
runs it drives. It sees which state the installer or a newer worker gave this
one, and which other workers are dead.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections.abc import Callable, Collection, Hashable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

import structlog
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.harness.contracts.workers import WorkerIdentity
from apps.harness.engines.runs import RUN_HEARTBEAT_SECONDS
from apps.harness.models.commands import (
    EXECUTION_DEAD_AFTER_SECONDS,
    EXECUTION_DEAD_OBSERVED_SECONDS,
    EXECUTION_HEARTBEAT_SECONDS,
    ExecutionWorkerState,
    HarnessExecutionHeartbeat,
)
from apps.harness.repositories.engine_runs import HarnessRunRepository
from apps.harness.repositories.execution_workers import (
    WORKERS_SIGNAL,
    ExecutionWorkerRepository,
)
from common.postgresql.threads import database_thread
from common.wake_signals import Wake, wake_signals

log = structlog.get_logger(__name__)

#: After a longer gap between two looks nothing is known about the time between:
#: this process stood still or the database was away.
MAX_GAP_SECONDS = 15.0
#: How long leaving may take while the database does not answer.
LEAVE_SECONDS = 10.0

Clock = Callable[[], float]


class StaleObserver:
    """Confirms what stayed stale for as long as this process kept looking."""

    def __init__(
        self,
        *,
        seconds: float = EXECUTION_DEAD_OBSERVED_SECONDS,
        max_gap: float = MAX_GAP_SECONDS,
        clock: Clock = time.monotonic,
    ) -> None:
        self._seconds = seconds
        self._max_gap = max_gap
        self._clock = clock
        self._looked_at: float | None = None
        self._stale_since: dict[Hashable, float] = {}

    def observe(self, stale: Collection[Hashable]) -> set[Hashable]:
        """Note what is stale now; return what has been so long enough."""
        now = self._clock()
        if self._looked_at is not None and now - self._looked_at > self._max_gap:
            self._stale_since = {}
        self._looked_at = now
        self._stale_since = {key: self._stale_since.get(key, now) for key in stale}
        return {
            key
            for key, since in self._stale_since.items()
            if now - since >= self._seconds
        }

    def reset(self) -> None:
        """Start over: this process could not look."""
        self._stale_since = {}


@dataclass(frozen=True)
class MembershipTiming:
    """The cadence of the presence and when another worker counts as dead."""

    beat: float = EXECUTION_HEARTBEAT_SECONDS
    #: A worker that stands by only has to be found and to see the active one.
    standby_beat: float = 5.0
    #: Dead is a worker silent for ``dead_after`` seconds whose silence this one
    #: watched for ``dead_observed`` seconds.
    dead_after: float = EXECUTION_DEAD_AFTER_SECONDS
    dead_observed: float = EXECUTION_DEAD_OBSERVED_SECONDS


class DrivenRuns(Protocol):
    """The runs this process drives (``LocalRuns``)."""

    def owned(self) -> Mapping[uuid.UUID, uuid.UUID]:
        """Return each run with the owner token it writes with."""
        ...

    def lose(self, run_ids: Collection[uuid.UUID]) -> None:
        """Stop driving runs that belong to another worker now."""
        ...

    def end_lost(self) -> None:
        """Stop driving the runs a refused write told to be lost."""
        ...


class WorkerMembership:
    """Renew one worker's presence and follow what becomes of the workers."""

    def __init__(
        self,
        identity: WorkerIdentity,
        runs: DrivenRuns,
        *,
        timing: MembershipTiming | None = None,
        clock: Clock = time.monotonic,
    ) -> None:
        self.identity = identity
        self.repository = ExecutionWorkerRepository
        self.run_repository = HarnessRunRepository
        self.state: str = ExecutionWorkerState.STANDBY.value
        self.paused = False
        #: Workers that are gone although nobody removed them yet.
        self.dead: frozenset[uuid.UUID] = frozenset()
        #: Set when another worker was found dead.
        self.died = Wake()
        #: Set when the state, a pause or the dead workers changed.
        self.changed = Wake()
        self._runs = runs
        self._timing = timing or MembershipTiming()
        self._clock = clock
        self._stale = StaleObserver(seconds=self._timing.dead_observed, clock=clock)
        self._wake = Wake()
        self._task: asyncio.Task[None] | None = None
        self._ticked_at: float | None = None
        self._answered_at = clock()
        self._renew_at = 0.0
        self._was_dead = False
        self._leaving = False
        #: Held for one look, so that no beat brings a worker back that left.
        self._turn = asyncio.Lock()

    @property
    def owner_id(self) -> uuid.UUID:
        """The identity this worker owns runs and requests with."""
        return self.identity.owner_id

    @property
    def leads(self) -> bool:
        """Whether this worker takes new work."""
        return self.state == ExecutionWorkerState.ACTIVE.value and not self.paused

    @property
    def seconds_without_database(self) -> float:
        """For how long the database has not answered this worker."""
        return self._clock() - self._answered_at

    async def start(self) -> None:
        """Join the workers and keep the presence from now on."""
        self.state = await sync_to_async(self.repository.join)(self.identity)
        self._answered_at = self._clock()
        log.info(
            "harness_execution_worker_joined",
            owner_id=str(self.owner_id),
            release=self.identity.release,
            state=self.state,
        )
        self._task = asyncio.create_task(self._run(), name="harness-execution-presence")

    async def stop(self) -> None:
        """Leave the workers; what this one still owns is anybody's now."""
        if self._task is None:
            return
        try:
            async with asyncio.timeout(LEAVE_SECONDS), self._turn:
                await sync_to_async(self.repository.leave)(self.owner_id)
                self._task.cancel()
        except Exception:
            # The presence expires on its own.
            log.exception("harness_execution_worker_leave_failed", secret_safe=True)
        await self._end_presence(self._task)

    async def _end_presence(self, task: asyncio.Task[None]) -> None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        self._task = None

    async def drain(self) -> None:
        """Take no new work any more: the process is about to stop."""
        self._leaving = True
        if self.state == ExecutionWorkerState.ACTIVE.value:
            self.state = ExecutionWorkerState.DRAINING.value
        try:
            await sync_to_async(self.repository.drain)(self.owner_id)
        except Exception:
            log.exception("harness_execution_worker_drain_failed", secret_safe=True)

    async def leave_drained(self) -> bool:
        """End a drained worker's membership, unless it became active again."""
        async with self._turn:
            left = await sync_to_async(self.repository.leave_drained)(self.owner_id)
            if left and self._task is not None:
                self._task.cancel()
        if left:
            if self._task is not None:
                await self._end_presence(self._task)
            log.info("harness_execution_worker_drained", owner_id=str(self.owner_id))
        return left

    def take_was_dead(self) -> bool:
        """Whether the others gave this worker up since the last call."""
        was_dead, self._was_dead = self._was_dead, False
        return was_dead

    async def _run(self) -> None:
        # A thread of its own: a long query of a run must not delay a beat.
        async with database_thread():
            with wake_signals().listen(WORKERS_SIGNAL, self._wake):
                while True:
                    await self._wake.wait(
                        self._timing.standby_beat
                        if self.state == ExecutionWorkerState.STANDBY.value
                        else self._timing.beat
                    )
                    try:
                        async with self._turn:
                            await self.tick()
                        self._answered_at = self._clock()
                    except Exception:
                        # A database that is away silences every worker alike.
                        self._stale.reset()
                        log.exception(
                            "harness_execution_heartbeat_failed", secret_safe=True
                        )

    async def tick(self) -> None:
        """Renew the worker and its runs, then look at the other workers."""
        now = self._clock()
        slept = self._ticked_at is not None and now - self._ticked_at > MAX_GAP_SECONDS
        self._ticked_at = now
        self._runs.end_lost()
        if not await sync_to_async(self.repository.beat)(self.identity):
            log.warning(
                "harness_execution_worker_was_given_up", owner_id=str(self.owner_id)
            )
            # It leads no more, whatever the look below finds out.
            self.state = ExecutionWorkerState.DRAINING.value
            self._was_dead = True
            self.changed.set()
        if slept or now >= self._renew_at:
            await self._renew_runs()
            self._renew_at = now + RUN_HEARTBEAT_SECONDS
        await self._look(await sync_to_async(self.repository.list_all)())

    async def _renew_runs(self) -> None:
        owned = self._runs.owned()
        if not owned:
            return
        lost = await sync_to_async(self.run_repository.touch_all)(self.owner_id, owned)
        if lost:
            self._runs.lose(lost)

    async def _look(self, rows: Sequence[HarnessExecutionHeartbeat]) -> None:
        now = timezone.now()
        silent = [row for row in rows if self._is_silent(row, now)]
        # A worker whose clock is wrong looks stale, but its beat still moves.
        confirmed = self._stale.observe({(row.owner_id, row.beat_at) for row in silent})
        dead = frozenset(
            row.owner_id for row in silent if (row.owner_id, row.beat_at) in confirmed
        )
        died = dead - self.dead
        mine = next((row for row in rows if row.owner_id == self.owner_id), None)
        await self._follow(mine, dead, now)
        if died:
            await self._bury(died)
        active = {
            row.owner_id
            for row in rows
            if row.state == ExecutionWorkerState.ACTIVE.value
        }
        if active <= dead and not self._leaving:
            # It stopped or died: whoever is left keeps the installation serving.
            await self._take_over()

    async def _bury(self, died: Collection[uuid.UUID]) -> None:
        """Free what dead workers hold in the database and have them repaired."""
        log.warning(
            "harness_execution_workers_dead", owner_ids=[str(item) for item in died]
        )
        self.died.set()
        try:
            await sync_to_async(self.repository.disconnect)(died)
        except Exception:
            # Without it the locks end with the frozen transaction's timeout.
            log.exception("harness_execution_disconnect_failed", secret_safe=True)

    def _is_silent(self, row: HarnessExecutionHeartbeat, now: datetime) -> bool:
        return row.owner_id != self.owner_id and row.beat_at < now - timedelta(
            seconds=self._timing.dead_after
        )

    async def _follow(
        self,
        mine: HarnessExecutionHeartbeat | None,
        dead: frozenset[uuid.UUID],
        now: datetime,
    ) -> None:
        """Adopt what the database says about this worker."""
        state = mine.state if mine else ExecutionWorkerState.DRAINING.value
        if self._leaving and state == ExecutionWorkerState.ACTIVE.value:
            # Asked to stop and made active at the same time: it stops.
            await sync_to_async(self.repository.drain)(self.owner_id)
            state = ExecutionWorkerState.DRAINING.value
        paused = bool(mine and mine.paused_until and mine.paused_until > now)
        if (state, paused, dead) == (self.state, self.paused, self.dead) and not (
            self._was_dead
        ):
            return
        if state != self.state:
            log.info(
                "harness_execution_worker_state",
                owner_id=str(self.owner_id),
                state=state,
            )
        self.state, self.paused, self.dead = state, paused, dead
        self.changed.set()

    async def _take_over(self) -> None:
        if await sync_to_async(self.repository.take_over)(self.owner_id):
            log.warning(
                "harness_execution_worker_took_over", owner_id=str(self.owner_id)
            )
            self.state = ExecutionWorkerState.ACTIVE.value
            self.changed.set()
