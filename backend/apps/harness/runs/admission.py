"""Persistent admission, task ownership transfer and startup rollback."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar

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
from apps.harness.provider_accounts.events import (
    register_revocation_listener,
    unregister_revocation_listener,
)
from apps.harness.provider_turns.service import ProviderTurnService
from apps.harness.providers.base import LLMMessage
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.sessions.history import ProviderHistoryService
from apps.harness.sessions.metadata import SessionMetadataService
from common.exceptions import ConflictError, NotFoundError
from common.generated import realtime_frontend as frontend_events

from .events import FRONTEND_EVENT_STATUS
from .preparation import PreparedRun, RunPreparation
from .state import RunRegistry

log = structlog.get_logger(__name__)

EmitFn = Callable[[frontend_events.ServerEvent[Any], dict[str, Any]], Awaitable[None]]
CommitResult = TypeVar("CommitResult")


@dataclass(frozen=True)
class RunAdmissionPorts:
    """Explicit collaborators for admission and its rollback."""

    run_registry: RunRegistry
    cancel_owned_task: Callable[..., Any]
    commit_message_edit: Callable[..., Any]
    deliver_steers: Callable[..., Any]
    emit_frontend: Callable[..., Any]
    execute_run: Callable[..., Any]
    finalize_unstarted_run: Callable[..., Any]
    finish_provider_hold: Callable[..., Any]
    forget_run: Callable[..., Any]
    monitor_provider_turn: Callable[..., Any]
    on_run_task_done: Callable[[asyncio.Task[None], str], None]
    provider_turn_roots: dict[str, dict[str, Any]]
    provider_turn_service: ProviderTurnService
    run_service_for_engine: Callable[..., Any]
    session_status_payload: Callable[..., Any]
    spawn_background: Callable[[Awaitable[None]], asyncio.Task[None]]
    user_abort_requested: Callable[..., Any]
    watch_provider_followup: Callable[..., Any]
    history: ProviderHistoryService
    messages: type[HarnessMessageRepository]
    metadata: SessionMetadataService
    reserve_run: Callable[..., Any]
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

    async def _reserve(self, prepared: PreparedRun) -> bool:
        """Release only a successful reservation if its caller was cancelled."""
        admitted = False

        def capture(reserved: object) -> None:
            nonlocal admitted
            admitted = reserved is True

        try:
            return await commit_durably(
                sync_to_async(self.ports.reserve_run)(
                    prepared.session, scheduled=prepared.scheduled
                ),
                capture,
            )
        except asyncio.CancelledError as cancelled:
            if admitted:

                def release(_result: object) -> None:
                    prepared.session.status = HarnessSessionStatus.IDLE

                try:
                    await commit_durably(
                        sync_to_async(self.ports.sessions.mark_status)(
                            prepared.session, HarnessSessionStatus.IDLE
                        ),
                        release,
                    )
                except BaseException as exc:
                    raise cancelled from exc
            raise

    async def _admit(self, prepared: PreparedRun) -> HarnessMessage:
        """Own reservation, persistence, task transfer and startup rollback."""
        if not await self._reserve(prepared):
            raise ConflictError(
                "Another chat is already active in this workspace"
                if prepared.scheduled
                else f"Harness session '{prepared.session.id}' already has an active run"
            )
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


async def commit_durably(
    operation: Awaitable[CommitResult],
    capture: Callable[[CommitResult], None],
) -> CommitResult:
    """Join a write and capture its identity before propagating cancellation.

    A cancelled waiter cannot roll back a database thread. The capture runs
    synchronously on this loop once the outcome is known, so admission's
    rollback always sees committed rows/holders/ownership. A simultaneous
    write failure remains the cause of the caller's cancellation.
    """
    task = asyncio.ensure_future(operation)
    cancelled: asyncio.CancelledError | None = None
    with anyio.CancelScope(shield=True):
        while not task.done():
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError as exc:
                cancelled = cancelled or exc
    try:
        result = task.result()
        capture(result)
    except BaseException as exc:
        if cancelled is not None:
            raise cancelled from exc
        raise
    if cancelled is not None:
        raise cancelled
    return result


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
        self.assistant: HarnessMessage | None = None
        self.user_message: HarnessMessage | None = None
        self.edit_suffix_ids: list[uuid.UUID] = []
        self.edit_committed = False
        self.original_last_message_at = self.session.last_message_at
        self.original_updated_at = self.session.updated_at
        self.spawned_task: asyncio.Task[object] | None = None
        self.provider_turn_id: uuid.UUID | None = None
        self.provider_turn_holder: str | None = None
        self.title_holder: str | None = None
        self.run_context: dict[str, Any] = {}

    def require_assistant(self) -> HarnessMessage:
        if self.assistant is None:
            raise RuntimeError("Admission has no assistant message yet")
        return self.assistant

    async def admit(self) -> HarnessMessage:
        """Persist the turn, take provider holds and hand it to its task."""
        prepared = self.prepared
        prior_user_messages = await self._persist_shells()
        user_message, assistant = self.user_message, self.require_assistant()
        if user_message is None:
            raise RuntimeError("Admission has no user message")
        await sync_to_async(self.ports.sessions.mark_status)(
            self.session, HarnessSessionStatus.BUSY
        )
        self.session.status = HarnessSessionStatus.BUSY
        history = await self.ports.history.build(
            self.session,
            exclude_message_id=assistant.id,
            exclude_user_message_id=user_message.id,
            exclude_message_ids=self.edit_suffix_ids,
        )
        self._attach_context(user_message, assistant)
        await self._hold_provider_turn(assistant)
        if prepared.engine_id != "native":
            await self._create_attempt(assistant)
        if self.ports.user_abort_requested(self.session):
            raise asyncio.CancelledError()
        if prepared.edit_message_id is not None:
            await self._commit_edit()
        if prior_user_messages == 0:
            await self._reserve_title()
        spawned = self._spawn_execution(history, assistant)
        self._spawn_title()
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

    async def _persist_shells(self) -> int:
        """Create the user and assistant messages; return earlier user prompts."""
        prepared, session = self.prepared, self.session
        if prepared.edit_message_id is not None:
            # Read the suffix under the same reservation as normal sends;
            # never delete the provisional messages used for admission.
            stored = await sync_to_async(self.ports.messages.list_for_session)(
                session.id
            )
            index = next(
                (
                    i
                    for i, row in enumerate(stored)
                    if row.id == prepared.edit_message_id
                ),
                None,
            )
            if index is None:
                raise NotFoundError("HarnessMessage", str(prepared.edit_message_id))
            self.edit_suffix_ids = [row.id for row in stored[index:]]
        prior_user_messages = await sync_to_async(
            self.ports.messages.count_for_session
        )(session.id, role="user")

        def capture_user(row: HarnessMessage) -> None:
            self.user_message = row

        def capture_assistant(row: HarnessMessage) -> None:
            self.assistant = row

        await commit_durably(
            sync_to_async(self.ports.messages.create)(
                session_id=session.id,
                role="user",
                content=self.prompt,
                skill_ids=list(prepared.skills.ids),
                skill_context=prepared.skills.context,
                harness_id=prepared.engine_id,
            ),
            capture_user,
        )
        assistant = await commit_durably(
            sync_to_async(self.ports.messages.create)(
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
            ),
            capture_assistant,
        )
        if prepared.edit_message_id is None:
            if session.parent_id is None:
                await sync_to_async(self.ports.sessions.clear_summary)(session.id)
            # Edits defer changes to the existing timeline until admission.
            await sync_to_async(self.ports.messages.dismiss_prior_notices)(
                session.id, exclude_ids=[assistant.id]
            )
        return prior_user_messages

    def _attach_context(
        self, user_message: HarnessMessage, assistant: HarnessMessage
    ) -> None:
        prepared, session = self.prepared, self.session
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
        }
        if session.parent_id is None:
            self.run_context["steering"] = SteeringChannel(
                deliver=lambda entries: self.ports.deliver_steers(
                    session, assistant, entries
                )
            )
        self.ports.run_registry.attach_context(self.key, self.run_context)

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
        revocation_event = asyncio.Event()
        watched_accounts = register_revocation_listener(
            self.account_ids.values(),
            loop=asyncio.get_running_loop(),
            event=revocation_event,
        )
        self.run_context.update(
            provider_turn_id=self.provider_turn_id,
            provider_turn_holder=self.provider_turn_holder,
            provider_revocation_event=revocation_event,
            provider_revocation_accounts=watched_accounts,
            provider_session=self.session,
            provider_followup_tasks={},
        )
        self.ports.provider_turn_roots[str(self.provider_turn_id)] = self.run_context
        self.run_context["provider_monitor_task"] = self.ports.spawn_background(
            self.ports.monitor_provider_turn(
                session=self.session,
                context=self.run_context,
                event=revocation_event,
                watched_accounts=watched_accounts,
            )
        )

    async def _create_attempt(self, assistant: HarnessMessage) -> None:
        """Create the external engine's durable attempt and remember its owner."""
        prepared = self.prepared
        self.run_context.update(
            initiated_by_id=prepared.run_user_id,
            engine_id=prepared.engine_id,
            cleanup_confirmed=True,
        )

        def capture_attempt(ownership: object) -> None:
            self.run_context["ownership"] = ownership

        await commit_durably(
            sync_to_async(
                self.ports.run_service_for_engine().create_attempt,
                thread_sensitive=True,
            )(
                session_id=self.session.id,
                assistant_message_id=assistant.id,
                user_id=prepared.run_user_id,
                harness_id=prepared.engine_id,
            ),
            capture_attempt,
        )

    async def _commit_edit(self) -> None:
        def capture_edit(_result: object) -> None:
            self.edit_committed = True

        await commit_durably(
            self.ports.commit_message_edit(
                self.session,
                self.edit_suffix_ids,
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
    ) -> asyncio.Task[object]:
        prepared, session, key = self.prepared, self.session, self.key
        active_run = self.ports.run_registry.ensure(key)
        run_coro = self.ports.execute_run(
            session=session,
            prompt=self.prompt,
            history=history,
            assistant=assistant,
            organization_id=prepared.org_id,
            depth=prepared.depth,
            max_depth=prepared.max_depth,
        )
        spawned = self.ports.spawn_background(run_coro)
        self.spawned_task = spawned
        self.ports.run_registry.start_execution(key, spawned)
        self.ports.run_registry.release_admission(key)

        def run_done(task: asyncio.Task[None]) -> None:
            # A cancelled task may never execute its first instruction, so
            # neither the run's except nor finally would finalize its shell.
            if task.cancelled() and not active_run.execution_started:
                run_coro.close()
                active_run.begin_finalization()
                finalizer = self.ports.spawn_background(
                    self.ports.finalize_unstarted_run(session, assistant)
                )
                self.ports.run_registry.start_execution(key, finalizer)
                finalizer.add_done_callback(
                    lambda done: self.ports.on_run_task_done(done, key)
                )
            self.ports.on_run_task_done(task, key)

        spawned.add_done_callback(run_done)
        return spawned

    def _spawn_title(self) -> None:
        turn_id, holder = self.provider_turn_id, self.title_holder
        if holder is None or turn_id is None:
            return
        title_task = self.ports.spawn_background(
            self.ports.metadata.generate_title(
                session_id=self.session.id,
                prompt=self.prompt,
                organization_id=self.prepared.org_id,
                provider_turn_id=turn_id,
                account_ids=dict(self.account_ids),
                initiated_by_id=self.prepared.run_user_id,
            )
        )
        self.ports.watch_provider_followup(self.run_context, title_task, holder)
        title_task.add_done_callback(
            lambda _task: self.ports.spawn_background(
                self.ports.finish_provider_hold(turn_id, holder)
            )
        )

    async def roll_back(self, exc: BaseException) -> None:
        """Undo an admission that never handed its turn to an execution task."""
        user_abort = self.ports.user_abort_requested(self.session)
        await self._settle_shell(exc, user_abort=user_abort)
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
        if monitor_task is not None and not monitor_task.done():
            monitor_task.cancel()
            watched = run_context.get("provider_revocation_accounts")
            event = run_context.get("provider_revocation_event")
            if watched and event is not None:
                unregister_revocation_listener(watched, event=event)
        durable_owner = run_context.get("ownership")
        if durable_owner is not None:
            await self._close_attempt(durable_owner, user_abort=user_abort)
        if self.prepared.edit_message_id is not None and not self.edit_committed:
            # Failed admission must not leave a replacement turn or alter the
            # original timeline's activity timestamp.
            with anyio.CancelScope(shield=True):
                await sync_to_async(self.ports.messages.discard_edit_run)(
                    self.session.id,
                    message_ids=[
                        row.id
                        for row in (self.user_message, self.assistant)
                        if row is not None
                    ],
                    last_message_at=self.original_last_message_at,
                    updated_at=self.original_updated_at,
                )
        self.ports.run_registry.release_context(self.key)
        self.ports.forget_run(self.key)

    async def _settle_shell(self, exc: BaseException, *, user_abort: bool) -> None:
        """Mark the session idle and the assistant shell stopped or failed.

        sync_to_async re-raises CancelledError after a shielded write when
        this task is already stopping. Retry until the shell is durable, then
        the caller propagates the original cancellation.
        """
        with anyio.CancelScope(shield=True):
            for _ in range(4):
                try:
                    await sync_to_async(self.ports.sessions.mark_status)(
                        self.session, HarnessSessionStatus.IDLE
                    )
                    self.session.status = HarnessSessionStatus.IDLE
                    if self.assistant is not None:
                        await sync_to_async(self.ports.messages.complete)(
                            self.assistant,
                            finish="aborted" if user_abort else "error",
                            error=(
                                "aborted by user"
                                if user_abort
                                else "Run admission failed before the "
                                "harness started: " + (str(exc) or type(exc).__name__)
                            ),
                        )
                    break
                except asyncio.CancelledError:
                    continue

    async def _close_attempt(self, owner: RunOwnership, *, user_abort: bool) -> None:
        try:
            await owner.stop_heartbeat()
            await owner.begin_close()
            await owner.finalize_turn(
                status=(
                    HarnessRunStatus.INTERRUPTED.value
                    if user_abort
                    else HarnessRunStatus.ERROR.value
                ),
                finish="aborted" if user_abort else "error",
                error="aborted by user" if user_abort else "Run admission failed",
            )
        except Exception:
            # Rollback boundary: recovery settles an attempt left open here.
            log.warning(
                "harness_run_attempt_finalize_failed",
                session_id=self.key,
                exc_info=True,
                secret_safe=True,
            )
