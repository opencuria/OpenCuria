"""Persistent admission, task ownership transfer and startup rollback."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

import anyio
import structlog
from asgiref.sync import sync_to_async

from apps.harness.contracts.runs import DEFAULT_START_RUN_OPTIONS, StartRunOptions
from apps.harness.contracts.steering import SteeringChannel
from apps.harness.engines.runs import RunOwnership
from apps.harness.models.engine_runs import HarnessRunStatus
from apps.harness.models.provider_turns import ProviderTurn
from apps.harness.models.sessions import (
    HarnessMessage,
    HarnessSession,
    HarnessSessionStatus,
)
from apps.harness.provider_accounts.events import unregister_revocation_listener
from apps.harness.provider_turns.service import ProviderTurnService
from apps.harness.providers.base import LLMMessage
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.run_fence import RunOwnershipLostError
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.sessions.history import ProviderHistoryService
from common.exceptions import ConflictError, NotFoundError
from common.generated import realtime_frontend as frontend_events
from common.task_stops import cancel_once
from common.write_fence import write_fence

from .events import FRONTEND_EVENT_STATUS
from .final_writes import commit_durably
from .launch import RunLaunch
from .preparation import PreparedRun, RunPreparation
from .run_tree import RunTree
from .state import RunRegistry

log = structlog.get_logger(__name__)

EmitFn = Callable[[frontend_events.ServerEvent[Any], dict[str, Any]], Awaitable[None]]


class ReserveRun(Protocol):
    """Marks a session busy and stores its turn in the same transaction."""

    def __call__(
        self,
        session: HarnessSession,
        persist: Callable[[], StoredTurn],
        *,
        scheduled: bool,
    ) -> StoredTurn | None:
        """Return what *persist* stored, or None when the session is taken."""
        ...


@dataclass(frozen=True)
class StoredTurn:
    """The rows an admitted turn starts with."""

    user_message: HarnessMessage
    assistant: HarnessMessage
    ownership: RunOwnership
    #: Earlier prompts of the chat.
    prior_user_messages: int
    #: The messages an edit replaces.
    edit_suffix_ids: list[uuid.UUID]


@dataclass(frozen=True)
class RunAdmissionPorts:
    """Explicit collaborators for admission and its rollback."""

    run_registry: RunRegistry
    cancel_owned_task: Callable[..., Any]
    commit_message_edit: Callable[..., Any]
    deliver_steers: Callable[..., Any]
    emit_frontend: Callable[..., Any]
    finish_provider_hold: Callable[..., Any]
    follow_provider_turn: Callable[[HarnessSession, dict[str, Any]], None]
    forget_run: Callable[..., Any]
    provider_turn_service: ProviderTurnService
    run_service_for_engine: Callable[..., Any]
    session_status_payload: Callable[..., Any]
    tree_for: Callable[[str, HarnessSession], RunTree | None]
    user_abort_requested: Callable[..., Any]
    history: ProviderHistoryService
    launch: RunLaunch
    messages: type[HarnessMessageRepository]
    reserve_run: ReserveRun
    sessions: type[HarnessSessionRepository]


class RunAdmission:
    """Admit a prepared turn, persist its shell, and transfer task ownership."""

    def __init__(self, ports: RunAdmissionPorts, preparation: RunPreparation) -> None:
        self.ports = ports
        self.preparation = preparation

    async def start(
        self,
        session: HarnessSession,
        prompt: str,
        options: StartRunOptions = DEFAULT_START_RUN_OPTIONS,
    ) -> HarnessMessage:
        """Prepare a run, then admit it under persistent workspace fencing."""
        key = str(session.id)
        current = self.ports.run_registry.get(key)
        if current is not None and current.is_running:
            raise ConflictError(
                f"Harness session '{session.id}' already has an active run"
            )
        owner = asyncio.current_task()
        active_run = self.ports.run_registry.ensure(key)
        if owner is not None:
            self.ports.run_registry.begin_admission(key, owner)
        try:
            prepared = await self.preparation.prepare(session, prompt, options)
            return await self._admit(prepared)
        finally:
            # Preparation is owned too: cancellation before message persistence
            # must not leave an invisible admission or orphan ancestry record.
            if active_run.admission is owner:
                self.ports.run_registry.release_admission(key)
            if active_run.task is None and active_run.context is None:
                self.ports.forget_run(key)

    async def _admit(self, prepared: PreparedRun) -> HarnessMessage:
        """Own reservation, persistence, task transfer and startup rollback."""
        admission = _Admission(self.ports, prepared)
        key = prepared.key
        owner = asyncio.current_task()
        if owner is not None:
            self.ports.run_registry.begin_admission(key, owner)
        try:
            assistant = await admission.admit()
        except BaseException as exc:
            spawned = admission.spawned_task
            if spawned is None:
                await admission.roll_back(exc)
                raise
            # A dropped HTTP caller must not erase a live background turn.
            # User stop cancels that owner instead of leaving it running.
            if isinstance(exc, asyncio.CancelledError):
                if self.ports.user_abort_requested(prepared.session):
                    self.ports.cancel_owned_task(key)
                else:
                    log.exception(
                        "harness_run_admitted_with_caller_error", secret_safe=True
                    )
                raise
            log.exception("harness_run_admitted_with_caller_error", secret_safe=True)
            return admission.require_assistant()
        else:
            return assistant
        finally:
            if self.ports.run_registry.get_admission(key) is owner:
                self.ports.run_registry.release_admission(key)


#: Admission refuses an inherited answer whose provider turn is gone.
_TURN_GONE = "The provider account for this answer is no longer available"


class _Admission:
    """State of one admission: persisted shells, holds, ownership, task."""

    def __init__(self, ports: RunAdmissionPorts, prepared: PreparedRun) -> None:
        self.ports = ports
        self.prepared = prepared
        self.session = prepared.session
        self.key = prepared.key
        self.prompt = prepared.prompt.strip()
        self.account_ids = dict(prepared.account_ids)
        #: Set once the turn is stored and this worker owns its run.
        self.stored: StoredTurn | None = None
        self.edit_committed = False
        self.original_last_message_at = self.session.last_message_at
        self.original_updated_at = self.session.updated_at
        self.spawned_task: asyncio.Task[None] | None = None
        self.provider_turn_id: uuid.UUID | None = None
        self.provider_turn_holder: str | None = None
        self.title_holder: str | None = None
        self.run_context: dict[str, Any] = {}

    def _require_stored(self) -> StoredTurn:
        if self.stored is None:
            raise RuntimeError("Admission has not stored its turn yet")
        return self.stored

    def require_assistant(self) -> HarnessMessage:
        return self._require_stored().assistant

    async def admit(self) -> HarnessMessage:
        """Persist the turn, take provider holds and hand it to its task."""
        stored = await self._reserve()
        with write_fence(stored.ownership.fence):
            return await self._start(stored)

    async def _start(self, stored: StoredTurn) -> HarnessMessage:
        prepared = self.prepared
        user_message, assistant = stored.user_message, stored.assistant
        history = await self.ports.history.build(
            self.session,
            exclude_message_id=assistant.id,
            exclude_user_message_id=user_message.id,
            exclude_message_ids=stored.edit_suffix_ids,
        )
        self._attach_context(stored)
        await self._hold_provider_turn(assistant)
        if self.ports.user_abort_requested(self.session):
            raise asyncio.CancelledError()
        if prepared.edit_message_id is not None:
            await self._commit_edit(stored)
        if stored.prior_user_messages == 0:
            await self._reserve_title()
        spawned = self._spawn_execution(history, assistant)
        if self.title_holder is not None:
            self.ports.launch.spawn_title(
                self.run_context, self.prompt, self.title_holder
            )
        if self.ports.user_abort_requested(self.session):
            # Stop arrived while this run was being admitted. Cancel a
            # still-running owner. A task already cancelled before its
            # callback was installed must keep settling and return.
            already_stopping = spawned.done() or bool(spawned.cancelling())
            self.ports.cancel_owned_task(self.key)
            if not already_stopping and (spawned.cancelling() or spawned.done()):
                raise asyncio.CancelledError()
        await self.ports.emit_frontend(
            FRONTEND_EVENT_STATUS,
            self.ports.session_status_payload(
                self.session,
                "busy",
                model=prepared.resolved_model,
                assistant=assistant,
                user_message_id=str(user_message.id),
            ),
            str(self.session.workspace_id),
        )
        log.info(
            "harness_run_started",
            session_id=self.key,
            user_message_id=str(user_message.id),
        )
        return assistant

    async def _reserve(self) -> StoredTurn:
        """Make the session busy with the turn and its run, or with nothing.

        One transaction: a worker that dies leaves either no trace or a run
        that recovery settles, never a busy session without an owner.
        """

        def capture(stored: StoredTurn | None) -> None:
            self.stored = stored
            if stored is not None:
                self.session.status = HarnessSessionStatus.BUSY

        stored = await commit_durably(
            sync_to_async(self.ports.reserve_run, thread_sensitive=True)(
                self.session, self._persist, scheduled=self.prepared.scheduled
            ),
            capture,
        )
        if stored is None:
            raise ConflictError(
                "Another chat is already active in this workspace"
                if self.prepared.scheduled
                else f"Harness session '{self.session.id}' already has an active run"
            )
        return stored

    def _persist(self) -> StoredTurn:
        """Store the user and assistant messages and the run (sync)."""
        prepared, session, messages = self.prepared, self.session, self.ports.messages
        prior_user_messages = messages.count_for_session(session.id, role="user")
        edit_suffix_ids = (
            self._edit_suffix(prepared.edit_message_id)
            if prepared.edit_message_id is not None
            else []
        )
        user_message = messages.create(
            session_id=session.id,
            role="user",
            content=self.prompt,
            skill_ids=list(prepared.skills.ids),
            skill_context=prepared.skills.context,
            client_message_ids=prepared.client_message_ids,
            harness_id=prepared.engine_id,
        )
        assistant = messages.create(
            session_id=session.id,
            role="assistant",
            content="",
            model=prepared.resolved_model,
            reasoning_effort=session.reasoning_effort or "",
            provider=(
                "claude"
                if prepared.engine_id == "claude"
                else prepared.resolved_provider
            ),
            harness_id=prepared.engine_id,
        )
        if prepared.edit_message_id is None:
            if session.parent_id is None:
                self.ports.sessions.clear_summary(session.id)
            # Edits defer changes to the existing timeline until admission.
            messages.dismiss_prior_notices(session.id, exclude_ids=[assistant.id])
        ownership = self.ports.run_service_for_engine().create_attempt(
            session_id=session.id,
            assistant_message_id=assistant.id,
            user_id=prepared.run_user_id,
            harness_id=prepared.engine_id,
        )
        return StoredTurn(
            user_message, assistant, ownership, prior_user_messages, edit_suffix_ids
        )

    def _edit_suffix(self, edit_message_id: uuid.UUID) -> list[uuid.UUID]:
        """Return the edited message and what follows it.

        Read under the same reservation as normal sends; the provisional
        messages used for admission are never part of it.
        """
        stored = [
            row.id for row in self.ports.messages.list_for_session(self.session.id)
        ]
        if edit_message_id not in stored:
            raise NotFoundError("HarnessMessage", str(edit_message_id))
        return stored[stored.index(edit_message_id) :]

    def _attach_context(self, stored: StoredTurn) -> None:
        prepared, session = self.prepared, self.session
        user_message, assistant = stored.user_message, stored.assistant
        self.run_context = {
            "session_id": self.key,
            "workspace_id": prepared.workspace_id or str(session.workspace_id),
            "organization_id": str(prepared.org_id),
            "message_id": str(assistant.id),
            "user_message_id": str(user_message.id),
            "text_part_id": None,
            "reasoning_part_id": None,
            "tool_parts": {},
            "step_parts": {},
            "subtask_parts": {},
            "message_skills": prepared.skills,
            "initiated_by_id": prepared.run_user_id,
            "account_ids": dict(self.account_ids),
            "ownership": stored.ownership,
        }
        if prepared.engine_id != "native":
            self.run_context.update(
                engine_id=prepared.engine_id, cleanup_confirmed=True
            )
        if session.parent_id is None:
            self.run_context["steering"] = SteeringChannel(
                deliver=lambda entries: self.ports.deliver_steers(
                    session, assistant, entries
                ),
                user_id=prepared.run_user_id,
            )
        self.ports.run_registry.attach_context(
            self.key,
            self.run_context,
            self.ports.tree_for(prepared.engine_id, session),
        )

    async def _hold_provider_turn(self, assistant: HarnessMessage) -> None:
        """Join the inherited answer's provider turn, or admit and monitor one."""
        inherited_turn_id = self.prepared.inherited_context.get("provider_turn_id")
        if inherited_turn_id:
            await self._join_inherited_turn(inherited_turn_id)
        elif self.prepared.run_user_id is not None:
            await self._admit_provider_turn(assistant, self.prepared.run_user_id)

    async def _join_inherited_turn(self, turn_id: uuid.UUID) -> None:
        turns = self.ports.provider_turn_service
        turn = await sync_to_async(turns.get)(turn_id)
        if turn is None or not turn.active or turn.cancel_requested:
            raise ValueError(_TURN_GONE)
        self.provider_turn_id = turn_id
        holder = str(uuid.uuid4())
        self.provider_turn_holder = holder
        if not await sync_to_async(turns.add_hold)(turn_id, holder):
            raise ValueError(_TURN_GONE)
        self.account_ids = dict(
            self.prepared.inherited_context.get("account_ids") or {}
        )
        self.run_context.update(
            account_ids=self.account_ids,
            provider_turn_id=turn_id,
            provider_turn_holder=holder,
            # Root monitor already watches the complete answer tree.
            provider_monitor_task=None,
        )

    async def _admit_provider_turn(
        self, assistant: HarnessMessage, run_user_id: int
    ) -> None:
        def capture_sidecar(sidecar: ProviderTurn) -> None:
            self.provider_turn_id = sidecar.id
            self.provider_turn_holder = str(sidecar.holder_tokens[0])
            self.run_context.update(
                provider_turn_id=self.provider_turn_id,
                provider_turn_holder=self.provider_turn_holder,
            )

        await commit_durably(
            sync_to_async(self.ports.provider_turn_service.admit)(
                assistant_message_id=assistant.id,
                organization_id=self.prepared.org_id,
                user_id=run_user_id,
                account_ids=self.account_ids,
            ),
            capture_sidecar,
        )
        self.ports.follow_provider_turn(self.session, self.run_context)

    async def _commit_edit(self, stored: StoredTurn) -> None:
        def capture_edit(_result: object) -> None:
            self.edit_committed = True

        await commit_durably(
            self.ports.commit_message_edit(
                self.session,
                stored.edit_suffix_ids,
                model=self.prepared.edit_model,
                reasoning_effort=self.prepared.edit_effort,
            ),
            capture_edit,
        )

    async def _reserve_title(self) -> None:
        """Hold the turn for a first-prompt title before the run can finish.

        A fast answer may release its last holder before the title task gets
        a chance to start, so the hold is taken before spawning.
        """
        prepared = self.prepared
        if (
            prepared.edit_message_id is not None
            or self.session.parent_id is not None
            or not self.provider_turn_id
            or prepared.scheduled
        ):
            return
        # Known before the write: a cancelled waiter may still commit the hold,
        # and rollback must release it.
        self.title_holder = f"title:{uuid.uuid4()}"
        if not await sync_to_async(self.ports.provider_turn_service.add_hold)(
            self.provider_turn_id, self.title_holder
        ):
            self.title_holder = None

    def _spawn_execution(
        self, history: list[LLMMessage], assistant: HarnessMessage
    ) -> asyncio.Task[None]:
        prepared = self.prepared
        self.spawned_task = self.ports.launch.execute(
            {
                "session": self.session,
                "prompt": self.prompt,
                "history": history,
                "assistant": assistant,
                "organization_id": prepared.org_id,
                "depth": prepared.depth,
                "max_depth": prepared.max_depth,
            }
        )
        return self.spawned_task

    async def roll_back(self, exc: BaseException) -> None:
        """Undo an admission that never handed its turn to an execution task."""
        stored = self.stored
        try:
            if stored is not None:
                with write_fence(stored.ownership.fence):
                    await self._undo(stored, exc)
        except RunOwnershipLostError:
            log.warning("harness_run_ownership_lost", session_id=self.key)
        finally:
            self.ports.run_registry.release_context(self.key)
            self.ports.forget_run(self.key)

    async def _undo(self, stored: StoredTurn, exc: BaseException) -> None:
        user_abort = self.ports.user_abort_requested(self.session)
        await self._settle_run(stored, exc, user_abort=user_abort)
        run_context = self.ports.run_registry.get_context(self.key)
        if self.provider_turn_id and self.provider_turn_holder:
            await sync_to_async(self.ports.provider_turn_service.finish_once)(
                self.provider_turn_id, self.provider_turn_holder
            )
        if self.provider_turn_id and self.title_holder:
            await self.ports.finish_provider_hold(
                self.provider_turn_id, self.title_holder
            )
        monitor_task = run_context.get("provider_monitor_task")
        if monitor_task is not None:
            cancel_once(monitor_task)
            watched = run_context.get("provider_revocation_accounts")
            event = run_context.get("provider_revocation_event")
            if watched and event is not None:
                unregister_revocation_listener(watched, event=event)
        if self.prepared.edit_message_id is not None and not self.edit_committed:
            # Failed admission must not leave a replacement turn or alter the
            # original timeline's activity timestamp.
            with anyio.CancelScope(shield=True):
                await sync_to_async(self.ports.messages.discard_edit_run)(
                    self.session.id,
                    message_ids=[stored.user_message.id, stored.assistant.id],
                    last_message_at=self.original_last_message_at,
                    updated_at=self.original_updated_at,
                )

    def _failure_text(self, exc: BaseException) -> str:
        """Tell the user why no answer came; an engine's error may be private."""
        if self.prepared.engine_id != "native":
            return "Run admission failed"
        return "Run admission failed before the harness started: " + (
            str(exc) or type(exc).__name__
        )

    async def _settle_run(
        self, stored: StoredTurn, exc: BaseException, *, user_abort: bool
    ) -> None:
        """End the run and its answer and idle the session, all or nothing.

        sync_to_async re-raises CancelledError after a shielded write when
        this task is already stopping. Retry until the outcome is durable, then
        the caller propagates the original cancellation.
        """
        error = "aborted by user" if user_abort else self._failure_text(exc)
        with anyio.CancelScope(shield=True):
            for _ in range(4):
                try:
                    settled = await stored.ownership.finalize_turn(
                        status=(
                            HarnessRunStatus.INTERRUPTED.value
                            if user_abort
                            else HarnessRunStatus.ERROR.value
                        ),
                        finish="aborted" if user_abort else "error",
                        error=error,
                    )
                except asyncio.CancelledError:
                    continue
                except Exception:
                    # Rollback boundary: recovery settles a run left open here.
                    log.warning(
                        "harness_run_attempt_finalize_failed",
                        session_id=self.key,
                        exc_info=True,
                        secret_safe=True,
                    )
                    return
                if settled:
                    self.session.status = HarnessSessionStatus.IDLE
                return
