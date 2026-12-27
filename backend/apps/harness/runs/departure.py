"""Give a paused run, together with its tree, to the next execution worker."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

import structlog
from asgiref.sync import sync_to_async

from apps.harness.engines.runs import RunOwnership
from apps.harness.json_types import JsonObject
from apps.harness.mcp_client.runtime import McpRuntime
from apps.harness.models.sessions import HarnessSession
from apps.harness.repositories.run_handover import RunHandoverRepository
from common.database_outages import outlast_outage

from .carried_run import CarriedRun, pack_run
from .final_writes import commit_durably
from .launch import RunLaunch
from .run_tree import DepartingRun
from .state import AdmittedTurn, RunRegistry

log = structlog.get_logger(__name__)


@dataclass
class RunRecordings:
    """The screen recordings of a run, those of its earlier workers first."""

    paths: list[str]
    runtime: McpRuntime | None = None

    async def finish(self) -> list[str]:
        """End what still records and return every path; safe to repeat."""
        if self.runtime is not None:
            ended = await self.runtime.finish()
            self.paths = list(dict.fromkeys([*self.paths, *ended]))
        return self.paths


@dataclass(frozen=True)
class RunDeparturePorts:
    """Explicit collaborators for giving a run away."""

    drop_run_tracking: Callable[[str], None]
    forget_provider_turn: Callable[[dict[str, Any]], None]
    user_abort_requested: Callable[[HarnessSession], bool]
    launch: RunLaunch
    run_registry: RunRegistry


async def _give_away(runs: list[DepartingRun], gone: Callable[[], None]) -> None:
    """Store the runs of one tree; *gone* tells the instant they are not ours."""
    store = sync_to_async(partial(RunHandoverRepository.store_ready, runs))
    await commit_durably(outlast_outage(store), lambda _stored: gone())


class RunDeparture:
    """What a run whose engine returned ``HANDOVER_FINISH`` does instead of ending."""

    def __init__(self, ports: RunDeparturePorts) -> None:
        self.ports = ports

    async def leave(
        self, turn: AdmittedTurn, engine: str, state: JsonObject, recordings: list[str]
    ) -> None:
        """Hand the run in; it is the next worker's once this returns.

        What the run opened in this worker is closed before. On every failure
        the run is still this worker's to end.

        Raises:
            TreeBrokenError: When another run of its tree ended.
            RunOwnershipLostError: When the run was taken over.
            asyncio.CancelledError: When the run is stopped first.
        """
        session = turn["session"]
        key, registry = str(session.id), self.ports.run_registry
        context, tree = registry.get_context(key), registry.get_tree(key)
        if tree is None:
            raise RuntimeError("The run paused although it cannot leave")
        title_holder = self.ports.launch.stop_title(context)
        channel = context.get("steering")
        ownership: RunOwnership = context["ownership"]
        try:
            run = CarriedRun.of(
                turn,
                context,
                steers=channel.pending() if channel is not None else [],
                recordings=recordings,
                title_holder=title_holder,
            )
            departing = DepartingRun(
                ownership.run_id, ownership.owner_token, pack_run(engine, state, run)
            )
            await tree.depart(
                key, departing, _give_away if session.parent_id is None else None
            )
        except BaseException as error:
            if title_holder:
                self.ports.launch.resume_title(context, title_holder)
            if self.ports.user_abort_requested(session):
                raise asyncio.CancelledError from error
            raise
        log.info(
            "harness_run_handed_over", session_id=key, run_id=str(ownership.run_id)
        )

    def let_go(self, session: HarnessSession) -> None:
        """Forget a run that was given away, without a word to anybody."""
        key, registry = str(session.id), self.ports.run_registry
        context = registry.get_context(key)
        registry.ensure(key).begin_finalization()
        ownership: RunOwnership = context["ownership"]
        ownership.fence.lost = True
        self.ports.forget_provider_turn(context)
        registry.clear_abort(key)
        self.ports.drop_run_tracking(key)
