"""Run settlement: idle status, provider-turn release, summaries and cleanup.

Every run ends here, whether it finished, failed, was interrupted or never
started. Settlement is shielded from cancellation so tracking is always
released and clients always see the idle status.
"""

from __future__ import annotations

import asyncio
import inspect
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from typing import Any, Protocol

import anyio
import structlog
from asgiref.sync import sync_to_async

from apps.harness.computer_use.recordings import append_video_to_output
from apps.harness.engines.runs import RunOwnership
from apps.harness.models.engine_runs import HarnessRunStatus
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.sessions.events import ConversationEvents
from apps.harness.sessions.metadata import SessionMetadataService
from common.database_outages import outlast_outage, outlast_outage_sync
from common.generated import realtime_frontend as frontend_events

from .events import FRONTEND_EVENT_STATUS, publish_assistant_run_finished
from .state import RunRegistry
from .timeline import RunTimeline, tail_remainder

log = structlog.get_logger(__name__)


class ProcessCleanup(Protocol):
    """Stops a finished session's temp processes (sync or async)."""

    def __call__(
        self, workspace_id: uuid.UUID, session_id: uuid.UUID, *, reason: str
    ) -> object:
        """Stop the processes; an awaitable result is awaited."""
        ...


class RecordingRuntime(Protocol):
    """A desktop runtime that finalizes its screen recordings."""

    async def finish(self) -> list[str]:
        """Finalize recordings and return their workspace paths."""
        ...


async def _run_cleanup(
    cleanup: ProcessCleanup,
    workspace_id: uuid.UUID,
    session_id: uuid.UUID,
    *,
    reason: str,
) -> None:
    result = cleanup(workspace_id, session_id, reason=reason)
    if inspect.isawaitable(result):
        await result


async def _join_shielded(task: asyncio.Future[None]) -> bool:
    """Wait until *task* is done, even through cancellation of the waiter.

    Returns whether the waiter itself was cancelled meanwhile.
    """
    cancelled = False
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            current = asyncio.current_task()
            cancelled = cancelled or bool(current and current.cancelling())
    return cancelled


@dataclass(frozen=True)
class RunFinalizationPorts:
    """Run ownership, persistence, provider-turn and emission collaborators."""

    close_steering: Callable[[str], list[Any]]
    closing: Callable[[], bool]
    conversation_events: ConversationEvents
    drop_run_tracking: Callable[[str], None]
    emit_frontend: Callable[
        [frontend_events.ServerEvent[Any], dict[str, Any], str], Awaitable[None]
    ]
    finish_provider_hold: Callable[..., Awaitable[None]]
    finish_provider_turn: Callable[[dict[str, Any]], Awaitable[None]]
    forget_provider_turn: Callable[[dict[str, Any]], None]
    forget_run: Callable[[str], None]
    maybe_finish_provider_monitor: Callable[[dict[str, Any]], Awaitable[None]]
    messages: type[HarnessMessageRepository]
    metadata: SessionMetadataService
    process_cleanup: ProcessCleanup | None
    provider_turn_roots: dict[str, dict[str, Any]]
    provider_turn_service: Any
    run_registry: RunRegistry
    schedule_steer_followup: Callable[[HarnessSession, list[Any]], None]
    session_status_payload: Callable[..., dict[str, Any]]
    spawn_background: Callable[..., asyncio.Task[object]]
    timeline: RunTimeline
    user_abort_requested: Callable[[HarnessSession], bool]
    watch_provider_followup: Callable[..., None]


class RunFinalization:
    """Settle finished, failed and never-started runs and their followers."""

    def __init__(self, ports: RunFinalizationPorts) -> None:
        self.ports = ports

    async def _publish_idle(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> bool:
        """Publish the idle status; return whether *session* is a root chat.

        Root chats also refresh the conversations feed.
        """
        await self.ports.emit_frontend(
            FRONTEND_EVENT_STATUS,
            self.ports.session_status_payload(
                session, "idle", model=assistant.model or "", assistant=assistant
            ),
            str(session.workspace_id),
        )
        if session.parent_id is not None:
            return False
        await self.ports.conversation_events.emit(session.workspace_id)
        return True

    async def finalize_owned_engine_error(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> None:
        """Publish idle bookkeeping after atomic engine finalization."""
        key = str(session.id)
        try:
            with anyio.CancelScope(shield=True):
                await publish_assistant_run_finished(assistant.id, session_id=key)
                if await self._publish_idle(session, assistant):
                    await self.schedule_summary(session, assistant)
        finally:
            context = self.ports.run_registry.get_context(key)
            await self.ports.finish_provider_turn(context)
            root = self.ports.provider_turn_roots.get(
                str(context.get("provider_turn_id")), context
            )
            await self.ports.maybe_finish_provider_monitor(root)
            leftovers = self.ports.close_steering(key)
            followup = bool(leftovers) and not self.ports.user_abort_requested(session)
            self.ports.drop_run_tracking(key)
            if followup:
                self.ports.schedule_steer_followup(session, leftovers)

    async def record_interruption(
        self, session: HarnessSession, assistant: HarnessMessage, *, phase: str
    ) -> None:
        """Persist interruption provenance even inside a cancelled MCP scope."""
        key = str(session.id)
        user_abort = self.ports.user_abort_requested(session)
        error = "aborted by user" if user_abort else "Run interrupted unexpectedly"
        with anyio.CancelScope(shield=True):
            await sync_to_async(self.ports.messages.complete)(
                assistant, finish="aborted" if user_abort else "error", error=error
            )
            await self.ports.timeline.fail_open_parts(
                assistant, state="error", output=error, session=session
            )
        if not user_abort:
            log.warning(
                "harness_run_interrupted",
                session_id=key,
                parent_session_id=str(session.parent_id or ""),
                phase=phase,
            )

    async def finalize_unstarted(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> None:
        """Settle an admitted background task cancelled before execution entry.

        Execution never entered, so no runner lease or CLI process could have
        been created: the run and its answer end together.
        """
        context = self.ports.run_registry.get_context(str(session.id))
        ownership: RunOwnership = context["ownership"]
        user_abort = self.ports.user_abort_requested(session)
        try:
            await ownership.finalize_turn(
                status=HarnessRunStatus.INTERRUPTED,
                finish="aborted" if user_abort else "error",
                error=(
                    "aborted by user" if user_abort else "Run interrupted unexpectedly"
                ),
                assistant_content=assistant.content or "",
            )
        finally:
            await self.finalize(session, assistant)

    async def _finish_run(self, key: str) -> bool:
        """End the run in the database; False when it is not this worker's."""
        context = self.ports.run_registry.get_context(key)
        ownership: RunOwnership | None = context.get("ownership")
        if ownership is None:
            return False
        return await ownership.finish()

    async def finalize(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> None:
        """Release tracking and publish idle after the owning run has settled."""
        key = str(session.id)
        self.ports.run_registry.ensure(key).begin_finalization()
        try:
            with anyio.CancelScope(shield=True):
                if await self._finish_run(key):
                    await self._publish_finished(session, assistant)
                else:
                    # Whoever took the run over publishes how it ended.
                    log.warning("harness_run_left_to_its_owner", session_id=key)
                    self.ports.forget_provider_turn(
                        self.ports.run_registry.get_context(key)
                    )
        finally:
            leftovers = self.ports.close_steering(key)
            followup = (
                bool(leftovers)
                and not self._is_lost(key)
                and not self.ports.user_abort_requested(session)
            )
            self.ports.run_registry.release_context(key)
            self.ports.run_registry.release_event_lock(key)
            self.ports.run_registry.clear_abort(key)
            # Keep task ownership until all persistence/emission awaits have finished.
            if self.ports.run_registry.get_task(key) is asyncio.current_task():
                self.ports.run_registry.release_task(key)
            self.ports.forget_run(key)
            if followup:
                self.ports.schedule_steer_followup(session, leftovers)

    def _is_lost(self, key: str) -> bool:
        ownership = self.ports.run_registry.get_context(key).get("ownership")
        return ownership is None or ownership.lost

    async def _publish_finished(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> None:
        """Announce the end of a run and release its provider turn."""
        key = str(session.id)
        # Receiver failures are isolated and logged; they must never
        # prevent idle emission or tracking cleanup.
        await publish_assistant_run_finished(assistant.id, session_id=key)
        if session.parent_id is None:
            await self.schedule_summary(session, assistant)
        context = self.ports.run_registry.get_context(key)
        await self.ports.finish_provider_turn(context)
        turn_id = context.get("provider_turn_id")
        if turn_id:
            state = await outlast_outage_sync(
                self.ports.provider_turn_service.get, turn_id
            )
            if (
                state is not None
                and state.active
                and state.cancel_requested
                and not state.holder_tokens
            ):
                await outlast_outage_sync(
                    self.ports.provider_turn_service.clear_monitor_required, turn_id
                )
                state = await outlast_outage_sync(
                    self.ports.provider_turn_service.get, turn_id
                )
            if state is None or not state.active:
                root = self.ports.provider_turn_roots.get(str(turn_id), context)
                await self.ports.maybe_finish_provider_monitor(root)
        await self._publish_idle(session, assistant)

    async def cleanup_session_processes(
        self,
        *,
        workspace_id: str,
        session_id: str,
        reason: str,
    ) -> None:
        """Stop all running temp processes of one finished session.

        Run execution calls this from its ``finally`` block, so success,
        error and user stop (including child runs, which clean their own
        session scope) all pass through here. A cancellation arriving during
        cleanup is remembered and re-raised afterwards; per-process stop
        failures are logged, never raised. Finished process rows stay in the
        database so their history remains queryable.
        """
        cleanup = self.ports.process_cleanup
        if cleanup is None:
            return
        scope = {"workspace_id": workspace_id, "session_id": session_id}
        try:
            ids = uuid.UUID(str(workspace_id)), uuid.UUID(str(session_id))
        except (ValueError, TypeError, AttributeError):
            log.warning("harness_process_cleanup_skipped", **scope, reason="invalid_id")
            return
        task = asyncio.ensure_future(_run_cleanup(cleanup, *ids, reason=reason))
        cancelled = await _join_shielded(task)
        if task.cancelled():
            log.warning("harness_process_cleanup_interrupted", **scope, reason=reason)
        elif task.exception() is not None:
            exc = task.exception()
            log.error(
                "harness_process_cleanup_failed",
                **scope,
                reason=reason,
                error_type=type(exc).__name__,
                exc_info=exc,
                secret_safe=True,
            )
        if cancelled:
            raise asyncio.CancelledError()

    async def schedule_summary(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> None:
        """Reserve the answer snapshot before spawning its summary follower."""
        if self.ports.closing():
            return
        context = self.ports.run_registry.get_context(str(session.id))
        turn_id = context.get("provider_turn_id")
        if context.get("provider_revocation_message"):
            return
        if not await outlast_outage(
            partial(self.ports.metadata.is_enabled, session.organization_id)
        ):
            return
        holder = f"summary:{uuid.uuid4()}"
        if turn_id and not await outlast_outage_sync(
            self.ports.provider_turn_service.add_hold, turn_id, holder
        ):
            return
        self._spawn_summary(session, assistant, holder=holder)

    def _spawn_summary(
        self,
        session: HarnessSession,
        assistant: HarnessMessage,
        *,
        holder: str | None = None,
    ) -> None:
        """Generate the user-goal recap with the completed answer's accounts."""
        context = self.ports.run_registry.get_context(str(session.id))
        turn_id = context.get("provider_turn_id")
        reserved = holder is not None
        holder = holder or f"summary:{uuid.uuid4()}"

        async def generate() -> None:
            if (
                turn_id
                and not reserved
                and not await outlast_outage_sync(
                    self.ports.provider_turn_service.add_hold, turn_id, holder
                )
            ):
                return
            await self.ports.metadata.generate_summary(
                session_id=session.id,
                assistant_id=assistant.id,
                workspace_id=session.workspace_id,
                organization_id=session.organization_id,
                provider_turn_id=turn_id,
                account_ids=dict(context.get("account_ids") or {}),
                initiated_by_id=context.get("initiated_by_id"),
            )

        task = self.ports.spawn_background(generate())
        if turn_id:
            self.ports.watch_provider_followup(context, task, holder)
            task.add_done_callback(
                lambda _task: self.ports.spawn_background(
                    self.ports.finish_provider_hold(turn_id, holder)
                )
            )

    async def finish_recordings(
        self,
        runtime: RecordingRuntime,
        session: HarnessSession,
        assistant: HarnessMessage,
    ) -> None:
        """Retain confirmed recordings after success, failure and interruption."""
        paths = await runtime.finish()
        if not paths:
            return
        await sync_to_async(self.ports.messages.refresh, thread_sensitive=True)(
            assistant
        )
        for path in paths:
            existing = assistant.content or ""
            output = append_video_to_output(existing, path)
            remainder = tail_remainder(existing, output)
            if remainder:
                await sync_to_async(self.ports.messages.append_content)(
                    assistant, remainder
                )
                await self.ports.timeline.append_tail_text(
                    session, assistant, remainder
                )
