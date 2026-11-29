"""Application facade for saved conversations and composed run services.

Preparation, admission, execution, provider scopes, subagents and cancellation
have independent collaborators. RunRegistry is the single local ownership model;
repositories remain the authority for cross-process admission and recovery.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from functools import partial
from typing import TYPE_CHECKING, Any

import structlog
from asgiref.sync import sync_to_async

from apps.plugins.skills import PluginSkillService
from apps.runners.services import get_runner_service
from apps.runners.services.workspace_admission import WorkspaceAdmissionService
from apps.runners.services.workspace_plugin_runtime import (
    WorkspacePluginRuntimeService,
)
from common import realtime
from common.exceptions import ConflictError

from .computer_use.session_host import session_hosts
from .engines.models import HarnessRunStatus
from .interactions.service import InteractionService
from .media.tool_media import ToolMediaStore
from .models import HarnessMessage, HarnessSession
from .permissions.service import PermissionService
from .providers.base import LLMMessage, ProviderAdapter
from .runner import HarnessRunner
from .runs.composition import HarnessCollaborators
from .runs.events import publish_session_activity, session_status_payload
from .runs.steering import SteerEntry
from .runs.timeline import (
    FRONTEND_EVENT_PART,
    FRONTEND_EVENT_SUBTASK_STARTED,
    RunTimeline,
)
from .scheduled_messages.service import ScheduledMessageService
from .sessions.conversations import ConversationService
from .sessions.events import ConversationEvents
from .sessions.history import ProviderHistoryService
from .sessions.message_repository import HarnessMessageRepository
from .sessions.metadata import SessionMetadataService
from .sessions.part_repository import HarnessPartRepository
from .sessions.session_repository import HarnessSessionRepository
from .sessions.settings import SessionSettingsService
from .todos.repositories import TodoRepository
from .tools.subagents import TaskArgs

if TYPE_CHECKING:
    from .execution.commands import RemoteHarnessService

log = structlog.get_logger(__name__)

EmitFn = Callable[[str, dict[str, Any]], Awaitable[None]]


class HarnessService:
    """Persistent session lifecycle + run orchestration for the harness."""

    def __init__(
        self,
        *,
        sessions: type[HarnessSessionRepository] | None = None,
        messages: type[HarnessMessageRepository] | None = None,
        parts: type[HarnessPartRepository] | None = None,
        todos: type[TodoRepository] | None = None,
        permissions: PermissionService | None = None,
        skills: PluginSkillService | None = None,
        workspace_admission: WorkspaceAdmissionService | None = None,
        plugin_runtime: WorkspacePluginRuntimeService | None = None,
        emit: EmitFn | None = None,
        runner_factory: Callable[..., HarnessRunner] | None = None,
        provider_factory: Callable[[uuid.UUID], ProviderAdapter] | None = None,
        accessor_factory: Callable[[str], Any] | None = None,
        process_cleanup: Callable[..., Any] | None = None,
        engine_registry: Any | None = None,
        engine_connections: Any | None = None,
        run_service: Any | None = None,
    ) -> None:
        """Create the service with injectable seams (tests fake them).

        ``process_cleanup`` stops session-scoped temp processes when a
        run finishes (called with ``workspace_id``, ``session_id`` and
        ``reason``); production wires the runners ``RunnerService``,
        tests inject a fake.
        """
        self.sessions = sessions or HarnessSessionRepository
        self.messages = messages or HarnessMessageRepository
        self.parts = parts or HarnessPartRepository
        self.history = ProviderHistoryService(messages=self.messages, parts=self.parts)
        self.todos = todos or TodoRepository
        self.permissions = permissions or PermissionService()
        self.skills = skills or PluginSkillService()
        self.workspace_admission = workspace_admission or WorkspaceAdmissionService()
        self.plugin_runtime = plugin_runtime or WorkspacePluginRuntimeService()
        self._emit = emit
        self.conversation_events = ConversationEvents(emit=self._emit_frontend)
        self.conversations = ConversationService(
            sessions=self.sessions,
            messages=self.messages,
            parts=self.parts,
            todos=self.todos,
            events=self.conversation_events,
            workspace_admission=self.workspace_admission,
        )
        self.session_settings = SessionSettingsService(
            sessions=self.sessions,
            skills=self.skills,
            events=self.conversation_events,
            workspace_admission=self.workspace_admission,
        )
        self.interactions = InteractionService(
            sessions=self.sessions,
            workspace_admission=self.workspace_admission,
            permissions=self.permissions,
            emit=self._emit_frontend,
            is_running=self.is_running,
        )
        self.scheduled_messages = ScheduledMessageService(
            conversations=self.conversations,
            session_settings=self.session_settings,
        )
        self.timeline = RunTimeline(
            messages=self.messages,
            parts=self.parts,
            run_context=lambda session_id: self.run_registry.get_context(session_id),
            emit=self._emit_frontend,
            media=ToolMediaStore(accessor_factory),
        )
        self._runner_factory = runner_factory
        self._provider_factory = provider_factory
        self._accessor_factory = accessor_factory
        from .runs.state import RunRegistry

        self.run_registry = RunRegistry()
        from .execution.background_tasks import BackgroundTaskSupervisor

        self._background = BackgroundTaskSupervisor()
        self._process_cleanup = process_cleanup
        self._engine_registry = engine_registry
        self._engine_connections = engine_connections
        self._run_service = run_service
        self._provider_turns = None
        self._provider_turn_roots: dict[str, dict[str, Any]] = {}
        self.metadata = SessionMetadataService(
            sessions=self.sessions,
            messages=self.messages,
            provider_factory=provider_factory,
            emit=self._emit_frontend,
            conversations_changed=self.conversation_events.emit,
        )
        self.collaborators = HarnessCollaborators(self)

    def _engine_registry_for_run(self) -> Any:
        """Return the configured factory or the default native/Claude adapter."""
        if self._engine_registry is None:
            from .engines.service_runtime import default_engine_registry

            self._engine_registry = default_engine_registry()
        return self._engine_registry

    def _engine_connection_service(self) -> Any:
        if self._engine_connections is None:
            from .engines.connections import EngineConnectionService

            self._engine_connections = EngineConnectionService()
        return self._engine_connections

    def _run_service_for_engine(self) -> Any:
        if self._run_service is None:
            from .engines.runs import HarnessRunService

            self._run_service = HarnessRunService()
        return self._run_service

    def _resolve_engine_auth(
        self,
        organization_id: uuid.UUID,
        user_id: int,
        connection_id: uuid.UUID | str | None,
    ) -> Any:
        """Resolve owned personal authorization without persisting credentials."""
        return self._engine_connection_service().resolve(
            organization_id, user_id, connection_id
        )

    @property
    def _provider_turn_service(self):
        """Lazily construct and cache the per-answer domain service."""
        if self._provider_turns is None:
            from .provider_turns.service import ProviderTurnService

            self._provider_turns = ProviderTurnService()
        return self._provider_turns

    def _provider_turn_context(self, session: HarnessSession) -> dict[str, Any]:
        """Return the run's provider-turn context (accounts, turn id)."""
        return self.collaborators.provider_turns().context(session)

    async def _register_provider_use(
        self, turn_id: uuid.UUID | str | None, account_id: uuid.UUID | str | None
    ) -> None:
        """Record that the turn used *account_id* (revocation monitoring)."""
        await self.collaborators.provider_turns().register_use(turn_id, account_id)

    async def _finish_provider_hold(
        self, turn_id: uuid.UUID | str, holder: str
    ) -> None:
        """Release a follower's hold on the provider turn."""
        await self.collaborators.provider_turns().finish_hold(turn_id, holder)

    def _watch_provider_followup(
        self, context: dict[str, Any], task: asyncio.Task, holder: str
    ) -> None:
        """Cancel the follower task when its provider turn is revoked."""
        self.collaborators.provider_turns().watch_followup(context, task, holder)

    # -- session lifecycle ------------------------------------------------

    def create_session(
        self,
        *,
        workspace_id: uuid.UUID,
        organization_id: uuid.UUID,
        prompt: str,
        agent_name: str = "build",
        mode: str = "build",
        model: str = "",
        reasoning_effort: str = "",
        title: str = "",
        parent_id: uuid.UUID | None = None,
        skill_ids: list[str] | None = None,
        user_id: int | None = None,
        harness_id: str = "native",
        connection_id: uuid.UUID | str | None = None,
    ) -> HarnessSession:
        """Create a session row (prompt persisted on run start)."""
        return self.collaborators.session_lifecycle().create(
            workspace_id=workspace_id,
            organization_id=organization_id,
            prompt=prompt,
            agent_name=agent_name,
            mode=mode,
            model=model,
            reasoning_effort=reasoning_effort,
            title=title,
            parent_id=parent_id,
            skill_ids=skill_ids,
            user_id=user_id,
            harness_id=harness_id,
            connection_id=connection_id,
        )

    async def delete_session(self, session_id: uuid.UUID) -> None:
        """Delete a session only after external process ownership is settled."""
        await self.collaborators.session_lifecycle().delete(session_id)

    async def _ensure_external_attempt_reconciled(
        self, session: HarnessSession, *, force: bool = False
    ) -> bool:
        """Reject mutations that could erase a durable external process owner."""
        if (getattr(session, "harness_id", "native") or "native") == "native":
            return True
        run_service = self._run_service_for_engine()
        attempt = await sync_to_async(
            run_service.repository.get_open_for_session, thread_sensitive=True
        )(session.id)
        if attempt is None:
            return True
        accessor = None
        if attempt.lease_id is not None:
            if self._accessor_factory is None:
                raise ConflictError("Previous engine process cleanup is pending")
            accessor = self._accessor_factory(str(session.workspace_id))
            if asyncio.iscoroutine(accessor):
                accessor = await accessor
        if force or attempt.status == HarnessRunStatus.CLOSING:
            await run_service.prepare_session(session.id, accessor)
            self.reconcile_recovered_run(session.id, attempt.assistant_message_id)
            return True
        raise ConflictError("Harness session already has an active run")

    async def edit_user_message(
        self,
        session_id: uuid.UUID,
        *,
        message_id: uuid.UUID,
        prompt: str,
        mode: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        skill_ids: list[str] | None = None,
        organization_id: uuid.UUID | None = None,
        workspace_id: str = "",
        user_id: int | None = None,
    ) -> HarnessMessage:
        """Edit a user message, drop the suffix, and rerun with *prompt*."""
        return await self.collaborators.session_lifecycle().edit(
            session_id,
            message_id=message_id,
            prompt=prompt,
            mode=mode,
            model=model,
            reasoning_effort=reasoning_effort,
            skill_ids=skill_ids,
            organization_id=organization_id,
            workspace_id=workspace_id,
            user_id=user_id,
        )

    def validate_provider_for_run(
        self,
        organization_id: uuid.UUID,
        session: HarnessSession,
        *,
        user_id: int | None = None,
        account_ids: dict[str, str] | None = None,
    ) -> str:
        """Ensure provider config and model are present before starting a run.

        Returns the resolved model id for this turn. An empty session model
        (Auto) is filled from the agent config.

        Raises:
            ValueError: When no model is selected or configured, or its
                provider is not connected.
        """
        return self.session_settings.resolve_run_model(
            organization_id,
            session,
            user_id=user_id,
            account_ids=account_ids,
            check_native_provider=self._provider_factory is None,
        )

    # -- run orchestration --------------------------------------------------

    def is_running(self, session_id: uuid.UUID) -> bool:
        """Return True when a run task is active for *session_id*."""
        key = str(session_id)
        record = self.run_registry.get(key)
        return record is not None and record.is_running

    def reserve_run(self, session: HarnessSession, *, scheduled: bool = False) -> bool:
        """Mark *session* busy under the workspace admission locks and fence (sync).

        Manual roots and children stay concurrent; a scheduled launch requires
        an idle running workspace without another busy root.
        """
        return self.workspace_admission.admit_run(
            session.workspace_id,
            scheduled=scheduled,
            reserve=partial(self.sessions.reserve_run, session.id, scheduled=scheduled),
        )

    async def start_run(
        self,
        session: HarnessSession,
        prompt: str,
        *,
        organization_id: uuid.UUID | None = None,
        workspace_id: str = "",
        user_id: int | None = None,
        skill_ids: list[str] | None = None,
        scheduled: bool = False,
        account_ids: dict[str, str] | None = None,
        max_depth: int | None = None,
        _edit_message_id: uuid.UUID | None = None,
    ) -> HarnessMessage:
        """Admit and start a run of *session* with *prompt*."""
        if self._background.closing:
            raise ConflictError("Agent execution worker is stopping")
        return await self.collaborators.admission().start(
            session=session,
            prompt=prompt,
            organization_id=organization_id,
            workspace_id=workspace_id,
            user_id=user_id,
            skill_ids=skill_ids,
            scheduled=scheduled,
            account_ids=account_ids,
            max_depth=max_depth,
            _edit_message_id=_edit_message_id,
        )

    def reconcile_recovered_run(
        self, session_id: uuid.UUID | str, assistant_message_id: uuid.UUID | str
    ) -> None:
        """Reconcile local stop/projection state after confirmed durable recovery."""
        self.collaborators.cancellation().reconcile_recovered_run(
            session_id, assistant_message_id
        )

    async def shutdown_runs(self) -> None:
        """Close worker admission and settle owned runs without user-stop intent."""
        await self._background.shutdown(self._shutdown_owned_work)

    async def _shutdown_owned_work(self) -> None:
        """Stop provider producers, join executions, then release their holders."""
        providers = self.collaborators.provider_turns()
        contexts = providers.cancel_background_work()
        try:
            await self.collaborators.cancellation().shutdown()
        finally:
            try:
                await providers.shutdown(contexts)
            finally:
                # Runs are settled: release the chats' kept Computer Use REPLs.
                await session_hosts.close_all(reason="shutdown")

    async def request_stop(self, session_id: uuid.UUID) -> None:
        """Fence an older claimed admission before its worker waiter is cancelled.

        The command supervisor calls this before joining startup waiters; normal
        abort then joins execution and releases the stop intent. Validate the
        workspace interaction fence before mutating or cancelling local work.
        """
        session = await sync_to_async(self.conversations.get_session)(session_id)
        await sync_to_async(self.workspace_admission.ensure_interactions_available)(
            session.workspace_id
        )
        self.run_registry.request_abort(str(session_id))

    async def abort_run(self, session_id: uuid.UUID) -> HarnessSession:
        """Cancel the active run tree, reject pending user gates, and mark aborted."""
        session = await sync_to_async(self.conversations.get_session)(session_id)
        await sync_to_async(self.workspace_admission.ensure_interactions_available)(
            session.workspace_id
        )
        # Stop means stop: queued steers must not survive as a follow-up run.
        await self.collaborators.steering().discard(session)
        engine_id = getattr(session, "harness_id", "native") or "native"
        if engine_id != "native" and not self.is_running(session.id):
            await self._ensure_external_attempt_reconciled(session, force=True)
            session = await sync_to_async(self.conversations.get_session)(session.id)
        if session.parent_id is not None:
            child_context = self.run_registry.get_context(str(session.id))
            if child_context.get("external_projection"):
                # The native runtime owns the child internally and has no
                # separately addressable OpenCuria task handle. Stop the
                # enclosing root run rather than leaving the subagent alive.
                parent = await sync_to_async(self.sessions.get_by_id)(session.parent_id)
                if parent is not None:
                    return await self.collaborators.cancellation().abort_run_tree(
                        parent
                    )
        return await self.collaborators.cancellation().abort_run_tree(session)

    # -- live steering ------------------------------------------------------

    def list_pending_steers(self, session_id: uuid.UUID) -> list[SteerEntry]:
        """Return queued steers a running turn has not picked up yet."""
        return self.collaborators.steering().pending(session_id)

    async def steer_run(
        self, session: HarnessSession, prompt: str, *, user_id: int | None = None
    ) -> SteerEntry:
        """Queue *prompt* so the active run receives it at its next boundary."""
        return await self.collaborators.steering().submit(
            session, prompt, user_id=user_id
        )

    async def withdraw_steer(
        self, session: HarnessSession, steer_id: str
    ) -> SteerEntry:
        """Remove a queued steer the run has not consumed yet."""
        return await self.collaborators.steering().withdraw(session, steer_id)

    def _drop_run_tracking(self, key: str) -> None:
        """Release local tracking of a settled run."""
        self.collaborators.cancellation().drop_run_tracking(key)

    async def abort_busy_computeruse_for_workspace(
        self, workspace_id: uuid.UUID
    ) -> list[HarnessSession]:
        """Abort busy computer-use sessions for *workspace_id*.

        Parent build/plan sessions are left running. Each aborted child
        still releases its desktop lease in the computer-use ``finally``.
        """
        sessions = await sync_to_async(
            self.sessions.list_busy_computeruse_for_workspace
        )(workspace_id)
        aborted: list[HarnessSession] = []
        for session in sessions:
            aborted.append(await self.abort_run(session.id))
        return aborted

    # -- internals ----------------------------------------------------------

    def _spawn_background(self, coro: Awaitable[None]) -> asyncio.Task[None]:
        """Start *coro* as supervised work detached from the request context."""
        return self._background.spawn(coro)

    def _on_run_task_done(self, task: asyncio.Task[None], key: str) -> None:
        """Settle tracking when a run task ends (done callback)."""
        self.collaborators.cancellation().on_run_task_done(task, key)

    async def _execute_run(
        self,
        *,
        session: HarnessSession,
        prompt: str,
        history: list[LLMMessage],
        assistant: HarnessMessage,
        organization_id: uuid.UUID,
        depth: int,
        max_depth: int,
    ) -> None:
        """Execute one admitted run (native loop or external engine)."""
        return await self.collaborators.execution().execute(
            session=session,
            prompt=prompt,
            history=history,
            assistant=assistant,
            organization_id=organization_id,
            depth=depth,
            max_depth=max_depth,
        )

    async def _execute_external_run(
        self,
        *,
        engine_id: str,
        session: HarnessSession,
        prompt: str,
        history: list[LLMMessage],
        assistant: HarnessMessage,
        organization_id: uuid.UUID,
        depth: int,
        max_depth: int,
    ) -> None:
        """Delegate external engine lifecycle work to its execution module."""
        from .engines.execution import execute_external_run

        await execute_external_run(
            self.collaborators.external_execution(session),
            context=self.run_registry.get_context(str(session.id)),
            engine_id=engine_id,
            session=session,
            prompt=prompt,
            history=history,
            assistant=assistant,
            organization_id=organization_id,
            depth=depth,
            max_depth=max_depth,
        )

    def _user_abort_requested(self, session: HarnessSession) -> bool:
        """Return True when a user stop is pending for the session's run tree."""
        return self.collaborators.cancellation().user_abort_requested(session)

    async def _record_run_interruption(
        self, session: HarnessSession, assistant: HarnessMessage, *, phase: str
    ) -> None:
        """Delegate to :class:`RunFinalization`."""
        await self.collaborators.finalization().record_interruption(
            session, assistant, phase=phase
        )

    async def _finalize_unstarted_run(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> None:
        """Delegate to :class:`RunFinalization`."""
        await self.collaborators.finalization().finalize_unstarted(session, assistant)

    async def _finalize_run(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> None:
        """Delegate to :class:`RunFinalization`."""
        await self.collaborators.finalization().finalize(session, assistant)

    async def _finalize_owned_claude_error(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> None:
        """Delegate to :class:`RunFinalization`."""
        await self.collaborators.finalization().finalize_owned_engine_error(
            session, assistant
        )

    async def _on_runner_event(
        self,
        session: HarnessSession,
        assistant: HarnessMessage,
        event: dict[str, Any],
    ) -> None:
        """Persist a runner event; preflight and monitor own account revocation."""
        advances_run = event.get("type") in {
            "step_start",
            "tool_queued",
            "tool_started",
            "part_updated",
        }
        if advances_run and self._user_abort_requested(session):
            raise asyncio.CancelledError()
        context = self._provider_turn_context(session)
        if context.get("provider_revocation_message"):
            from .provider_turns.service import ProviderAccountRevokedError

            raise ProviderAccountRevokedError()
        async with self.run_registry.event_lock(str(session.id)):
            await self.timeline.record(session, assistant, event)
        # A dependency can consume Task.cancel() while persisting or emitting.
        # Keep explicit stop intent authoritative before control returns to the loop.
        if advances_run and self._user_abort_requested(session):
            raise asyncio.CancelledError()

    def _session_status_payload(
        self,
        session: HarnessSession,
        status: str,
        *,
        model: str = "",
        assistant: HarnessMessage | None = None,
        user_message_id: str = "",
    ) -> dict[str, Any]:
        """Shape a ``harness.session_status`` frontend payload.

        ``message_id`` is always the *current* assistant message id so the
        frontend never attaches a fresh turn to an older answer. Callers
        pass the run's assistant shell explicitly; the run context is the
        fallback (busy path after refresh, idle path before cleanup).
        """
        return session_status_payload(
            session,
            status,
            model=model,
            assistant_id=str(assistant.id) if assistant is not None else "",
            user_message_id=user_message_id,
            context=self.run_registry.get_context(str(session.id)),
        )

    async def _emit_frontend(
        self, event: str, data: dict[str, Any], workspace_id: str
    ) -> None:
        """Forward an event to subscribed frontend clients (never breaks)."""
        await publish_session_activity(event, data)
        # Cache each part's immutable position: text/reasoning emit many
        # token deltas, so querying the database on every socket emit would
        # add an avoidable round trip to the streaming hot path.
        part_id = data.get("part_id")
        if part_id and event in (FRONTEND_EVENT_PART, FRONTEND_EVENT_SUBTASK_STARTED):
            run_ctx = self.run_registry.get_context(str(data.get("session_id", "")))
            positions = run_ctx.setdefault("part_positions", {})
            position = positions.get(str(part_id))
            if position is None:
                try:
                    position = await sync_to_async(self.parts.get_position)(part_id)
                except (ValueError, TypeError):
                    position = None
                if position is not None:
                    positions[str(part_id)] = position
            if position is not None:
                data["part_position"] = position
        try:
            if self._emit is not None:
                await self._emit(event, data)
                return
            await realtime.emit_to_frontend(event, data, workspace_id)
        except Exception:  # pragma: no cover - forwarding is best-effort
            log.warning("harness_frontend_emit_failed", event_name=event)

    async def _run_subagent_tool(
        self,
        *,
        parent: HarnessSession,
        args: TaskArgs,
        ctx: Any,
        subtask_id: str,
        organization_id: uuid.UUID,
        agent_configs: dict[str, dict[str, Any]] | None = None,
    ) -> Any:
        """Run a ``task`` tool call as a child session (native runner port)."""
        return await self.collaborators.subagents().run_tool(
            parent=parent,
            args=args,
            ctx=ctx,
            subtask_id=subtask_id,
            organization_id=organization_id,
            agent_configs=agent_configs,
        )


_default_harness_service: HarnessService | RemoteHarnessService | None = None


def create_default_harness_service() -> HarnessService:
    """Build the production service with runner-backed workspace access.

    Only the execution process installs this live service. API adapters use
    the remote facade and persist commands instead of creating local tasks.
    """
    from .access.runner_accessor import create_harness_accessor

    runner_service = get_runner_service()

    async def accessor_factory(workspace_id: str) -> Any:
        return await create_harness_accessor(runner_service, workspace_id)

    async def process_cleanup(
        workspace_id: uuid.UUID, session_id: uuid.UUID, *, reason: str = ""
    ) -> Any:
        return await runner_service.process_manager.stop_session_processes(
            workspace_id, session_id, reason=reason or "run_finished"
        )

    return HarnessService(
        accessor_factory=accessor_factory, process_cleanup=process_cleanup
    )


def get_harness_service() -> HarnessService | RemoteHarnessService:
    """Resolve API command submission or the explicitly installed execution owner."""
    global _default_harness_service
    if _default_harness_service is None:
        from .execution.commands import RemoteHarnessService

        _default_harness_service = RemoteHarnessService(
            create_default_harness_service()
        )
    return _default_harness_service


def configure_execution_service(service: HarnessService) -> None:
    """Install live orchestration only in the independent execution process."""
    global _default_harness_service
    if _default_harness_service is not None and _default_harness_service is not service:
        raise RuntimeError("Harness service already configured in this process")
    _default_harness_service = service


def reset_default_harness_service() -> None:
    """Drop the process singleton (tests)."""
    global _default_harness_service
    _default_harness_service = None
