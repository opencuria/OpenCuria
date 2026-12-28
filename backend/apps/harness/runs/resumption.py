"""Continue runs in this worker that another one gave away."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any

import structlog
from asgiref.sync import sync_to_async

from apps.harness.contracts.handover import HandoverStateError
from apps.harness.contracts.message_skills import NO_MESSAGE_SKILLS
from apps.harness.contracts.steering import SteeringChannel
from apps.harness.engines.runs import HarnessRunService, RunOwnership
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.run_handover import RunHandoverRepository
from common.database_outages import outlast_outage
from common.exceptions import ConflictError
from common.write_fence import write_fence

from .carried_run import HandedOverRun, open_run
from .final_writes import commit_durably
from .launch import RunLaunch
from .run_tree import RunTree
from .state import AdmittedTurn, RunRegistry

log = structlog.get_logger(__name__)

_NOT_OURS = "Another execution worker continues this run"


@dataclass(frozen=True)
class RunResumptionPorts:
    """Explicit collaborators for continuing or refusing a waiting run."""

    deliver_steers: Callable[..., Awaitable[None]]
    follow_provider_turn: Callable[[HarnessSession, dict[str, Any]], None]
    forget_run: Callable[[str], None]
    publish_recovered_run: Callable[[HarnessSession, HarnessMessage], Awaitable[None]]
    remember_run: Callable[[HarnessSession], None]
    run_registry: RunRegistry
    run_service: HarnessRunService
    launch: RunLaunch


@dataclass
class _Arrival:
    """One waiting run and what this worker keeps about it from now on."""

    row: HarnessRun
    handed_over: HandedOverRun
    token: uuid.UUID = field(default_factory=uuid.uuid4)
    context: dict[str, Any] = field(default_factory=dict[str, Any])

    @property
    def key(self) -> str:
        return str(self.row.session_id)

    @property
    def is_root(self) -> bool:
        return self.row.session.parent_id is None

    def restore_session(self) -> HarnessSession:
        """Give the session the settings the turn began with."""
        session, run = self.row.session, self.handed_over.run
        session.mode = run.mode
        session.agent_name = run.agent_name
        session.model = run.model
        session.reasoning_effort = run.reasoning_effort
        return session

    def turn(self) -> AdmittedTurn:
        """Return the turn its engine goes on with."""
        run = self.handed_over.run
        return {
            "session": self.row.session,
            "prompt": "",
            "history": [],
            "assistant": self.row.assistant_message,
            "organization_id": self.row.organization_id,
            "depth": run.depth,
            "max_depth": run.max_depth,
            "resume": self.handed_over.state,
        }


class RunResumption:
    """Adopt waiting runs: all runs of a tree go on here, or end with a reason."""

    def __init__(self, ports: RunResumptionPorts) -> None:
        self.ports = ports

    async def list_waiting(self) -> list[uuid.UUID]:
        """Return the chats whose runs wait for the active worker."""
        return await sync_to_async(RunHandoverRepository.list_ready_roots)()

    async def adopt(self, session_id: uuid.UUID, tree: RunTree) -> None:
        """Go on with the waiting run of a chat and those that move with it.

        They are in *tree* and running once this returns; without a waiting run
        nothing happens. One adoption at a time.

        Raises:
            ConflictError: When this is not the active worker.
        """
        rows = await sync_to_async(RunHandoverRepository.ready_tree)(session_id)
        if not rows:
            return
        worker_id = self.ports.run_service.worker_id
        if worker_id is None or not await sync_to_async(
            RunHandoverRepository.may_adopt
        )(worker_id):
            raise ConflictError(_NOT_OURS)
        for row in rows:
            departed = self.ports.run_registry.get_tree(str(row.session_id))
            if departed is not None:
                # Given away by this very worker, which has yet to forget it.
                await departed.wait_ended()
        try:
            arrivals = self._open(rows)
        except HandoverStateError as error:
            log.exception(
                "harness_run_state_refused",
                session_id=str(rows[0].session_id),
                secret_safe=True,
            )
            await self._refuse(rows, str(error))
            return
        for arrival in arrivals:
            self._attach(arrival, tree)
        try:
            await commit_durably(
                outlast_outage(partial(self._store_adoption, worker_id, arrivals)),
                lambda _adopted: self._continue(arrivals),
            )
        finally:
            for arrival in reversed(arrivals):
                if self.ports.run_registry.get_task(arrival.key) is None:
                    self.ports.run_registry.release_context(arrival.key)
                    self.ports.forget_run(arrival.key)

    @staticmethod
    def _open(rows: list[HarnessRun]) -> list[_Arrival]:
        """Read the states of a tree, all or none."""
        if rows[0].session.parent_id is not None:
            raise HandoverStateError  # A subagent nobody waits for.
        return [
            _Arrival(row, open_run(row.handover_state_encrypted, row.harness_id))
            for row in rows
        ]

    def _attach(self, arrival: _Arrival, tree: RunTree) -> None:
        """Track a run here before the database says that it is ours.

        Its session takes no other run meanwhile, and at no time it looks like
        one this worker lost track of.
        """
        session, run = arrival.restore_session(), arrival.handed_over.run
        assistant, context = arrival.row.assistant_message, arrival.context
        context.update(
            session_id=arrival.key,
            workspace_id=str(session.workspace_id),
            organization_id=str(arrival.row.organization_id),
            message_id=str(assistant.id),
            user_message_id=run.user_message_id,
            # The engine sent those of the prompt along with it.
            message_skills=NO_MESSAGE_SKILLS,
            initiated_by_id=run.initiated_by_id,
            account_ids=dict(run.account_ids),
            provider_turn_id=run.provider_turn_id,
            provider_turn_holder=run.provider_turn_holder,
            provider_monitor_task=None,
            recordings=list(run.recordings),
            **run.parts(),
        )
        if arrival.is_root:
            channel = SteeringChannel(
                deliver=lambda entries: self.ports.deliver_steers(
                    session, assistant, entries
                ),
                user_id=run.initiated_by_id,
            )
            channel.restore(run.steers)
            context["steering"] = channel
        self.ports.remember_run(session)
        # A stop that was meant for an earlier stay of the run is settled.
        self.ports.run_registry.clear_abort(arrival.key)
        self.ports.run_registry.attach_context(arrival.key, context, tree)

    @staticmethod
    async def _store_adoption(worker_id: uuid.UUID, arrivals: list[_Arrival]) -> None:
        tokens = {arrival.row.id: arrival.token for arrival in arrivals}
        if not await sync_to_async(RunHandoverRepository.adopt)(worker_id, tokens):
            raise ConflictError(_NOT_OURS)

    def _continue(self, arrivals: list[_Arrival]) -> None:
        """Start every run of the tree in the instant in which it is ours.

        A parent finds the task of the child it waits for.
        """
        for arrival in arrivals:
            arrival.row.owner_token = arrival.token
            arrival.context["ownership"] = RunOwnership(arrival.row)
        for arrival in arrivals:
            run, context = arrival.handed_over.run, arrival.context
            with write_fence(context["ownership"].fence):
                if arrival.is_root and run.provider_turn_id is not None:
                    self.ports.follow_provider_turn(arrival.row.session, context)
                self.ports.launch.execute(arrival.turn())
                if run.title_holder:
                    self.ports.launch.resume_title(context, run.title_holder)
            log.info(
                "harness_run_adopted",
                session_id=arrival.key,
                run_id=str(arrival.row.id),
            )

    async def _refuse(self, rows: list[HarnessRun], error: str) -> None:
        """End runs nobody can continue, subagents before those that wait."""
        service = self.ports.run_service
        for row in reversed(rows):
            await service.recover(row, None, error=error)
            ended = await sync_to_async(service.repository.get_by_id)(row.id)
            if ended is not None:
                await self.ports.publish_recovered_run(
                    ended.session, ended.assistant_message
                )
