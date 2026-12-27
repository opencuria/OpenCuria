"""Application facade for saved conversations and composed run services.

Preparation, admission, execution, provider scopes, subagents and cancellation
have independent collaborators. RunRegistry is the single local ownership model;
repositories remain the authority for cross-process admission and recovery.
"""

from __future__ import annotations

import asyncio
import inspect
import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol, TypedDict, TypeVar, Unpack

import structlog
from asgiref.sync import sync_to_async

from apps.harness.access.base import AccessorFactory
from apps.harness.contracts.engine import HarnessEngine
from apps.harness.contracts.runs import (
    DEFAULT_EDIT_OPTIONS,
    DEFAULT_PROVIDER_CHECK,
    DEFAULT_START_RUN_OPTIONS,
    EditOptions,
    NewSession,
    ProviderCheck,
    StartRunOptions,
)
from apps.harness.contracts.steering import SteerEntry
from apps.harness.engines.connections import AuthConfiguration, EngineConnectionService
from apps.harness.engines.runs import HarnessRunService
from apps.harness.engines.service_runtime import default_engine_registry
from apps.harness.interactions.service import InteractionService, InteractionStores
from apps.harness.mcp_client.session_host import session_hosts
from apps.harness.media.tool_media import ToolMediaStore
from apps.harness.models.engine_runs import HarnessRunStatus
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.native.runner import HarnessRunner
from apps.harness.permissions.service import PermissionService
from apps.harness.provider_turns.service import (
    ProviderAccountRevokedError,
    ProviderTurnService,
)
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.background_tasks import BackgroundTaskSupervisor
from apps.harness.runs.composition import HarnessCollaborators, ProviderFactory
from apps.harness.runs.events import (
    FRONTEND_EVENT_STATUS,
    publish_session_activity,
    session_status_payload,
)
from apps.harness.runs.external_execution import execute_external_run
from apps.harness.runs.finalization import ProcessCleanup
from apps.harness.runs.local_runs import LocalRuns
from apps.harness.runs.state import AdmittedTurn, RunRegistry
from apps.harness.runs.stored_events import store_event
from apps.harness.runs.subagent_coordinator import SubagentScope
from apps.harness.runs.timeline import (
    FRONTEND_EVENT_PART,
    FRONTEND_EVENT_SUBTASK_STARTED,
    RunTimeline,
)
from apps.harness.scheduled_messages.service import ScheduledMessageService
from apps.harness.sessions.conversations import ConversationService
from apps.harness.sessions.events import ConversationEvents
from apps.harness.sessions.history import ProviderHistoryService
from apps.harness.sessions.metadata import SessionMetadataService
from apps.harness.sessions.settings import SessionSettingsService
from apps.harness.todos.repositories import TodoRepository
from apps.harness.tools.base import ToolContext, ToolResult
from apps.harness.tools.subagents import TaskArgs
from apps.plugins.services.skills import PluginSkillService
from apps.runners.services.workspace_admission import WorkspaceAdmissionService
from apps.runners.services.workspace_plugin_runtime import (
    WorkspacePluginRuntimeService,
)
from common import realtime
from common.database_outages import outlast_outage_sync
from common.exceptions import ConflictError
from common.generated import realtime_frontend as frontend_events
from common.write_fence import fenced_write

log = structlog.get_logger(__name__)

EmitFn = Callable[[frontend_events.ServerEvent[Any], dict[str, Any]], Awaitable[None]]
LeaveMessage = Callable[[HarnessSession, str, StartRunOptions], Awaitable[object]]

#: What an admission stores together with its reservation.
_Stored = TypeVar("_Stored")


class EngineRegistry(Protocol):
    """Creates the engine of one run by its harness id."""

    def create(self, harness_id: str, **kwargs: object) -> HarnessEngine:
        """Create the engine, passing its factory-specific options."""
        ...


class HarnessSeams(TypedDict, total=False):
    """Collaborators a harness service may be given (tests fake them)."""

    #: Session repository; absent: HarnessSessionRepository.
    sessions: type[HarnessSessionRepository]
    #: Message repository; absent: HarnessMessageRepository.
    messages: type[HarnessMessageRepository]
    #: Part repository; absent: HarnessPartRepository.
    parts: type[HarnessPartRepository]
    #: Todo repository; absent: TodoRepository.
    todos: type[TodoRepository]
    #: Permission service; absent: PermissionService().
    permissions: PermissionService
    #: Skill service; absent: PluginSkillService().
    skills: PluginSkillService
    #: Workspace fences; absent: WorkspaceAdmissionService().
    workspace_admission: WorkspaceAdmissionService
    #: Plugin runtime; absent: WorkspacePluginRuntimeService().
    plugin_runtime: WorkspacePluginRuntimeService
    #: Sends frontend events; absent: None (dropped).
    emit: EmitFn | None
    #: Builds native runners; absent: None (the default runner).
    runner_factory: Callable[..., HarnessRunner] | None
    #: Builds providers per organization; absent: None (accounts).
    provider_factory: ProviderFactory | None
    #: Opens a workspace accessor; absent: None (no workspace).
    accessor_factory: AccessorFactory | None
    #: Stops a session's processes; absent: None (nothing to stop).
    process_cleanup: ProcessCleanup | None
    #: Engine factories; absent: default_engine_registry() on use.
    engine_registry: EngineRegistry | None
    #: Engine accounts; absent: EngineConnectionService() on use.
    engine_connections: EngineConnectionService | None
    #: Run ownership; absent: HarnessRunService() on use.
    run_service: HarnessRunService | None


class HarnessService:
    """Persistent session lifecycle + run orchestration for the harness."""

    def __init__(self, **seams: Unpack[HarnessSeams]) -> None:
        """Create the service with injectable seams (tests fake them).

        ``process_cleanup`` stops session-scoped temp processes when a
        run finishes (called with ``workspace_id``, ``session_id`` and
        ``reason``); production wires the runners ``RunnerService``,
        tests inject a fake.
        """
        self.sessions = seams.get("sessions") or HarnessSessionRepository
        self.messages = seams.get("messages") or HarnessMessageRepository
        self.parts = seams.get("parts") or HarnessPartRepository
        self.history = ProviderHistoryService(messages=self.messages, parts=self.parts)
        self.todos = seams.get("todos") or TodoRepository
        self.permissions = seams.get("permissions") or PermissionService()
        self.skills = seams.get("skills") or PluginSkillService()
        self.workspace_admission = (
            seams.get("workspace_admission") or WorkspaceAdmissionService()
        )
        self.plugin_runtime = (
            seams.get("plugin_runtime") or WorkspacePluginRuntimeService()
        )
        self._emit = seams.get("emit")
        self.conversation_events = ConversationEvents(emit=self.emit_frontend)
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
            events=self.conversation_events,
            workspace_admission=self.workspace_admission,
        )
        self.interactions = InteractionService(
            emit=self.emit_frontend,
            is_running=self.is_running,
            stores=InteractionStores(
                sessions=self.sessions,
                workspace_admission=self.workspace_admission,
                permissions=self.permissions,
            ),
        )
        self.scheduled_messages = ScheduledMessageService(
            conversations=self.conversations,
            session_settings=self.session_settings,
        )
        self.timeline = RunTimeline(
            messages=self.messages,
            parts=self.parts,
            run_context=self._run_context,
            emit=self.emit_frontend,
            media=ToolMediaStore(seams.get("accessor_factory")),
        )
        self.runner_factory = seams.get("runner_factory")
        self.provider_factory = seams.get("provider_factory")
        self.accessor_factory = seams.get("accessor_factory")
        self.run_registry = RunRegistry()
        self.background = BackgroundTaskSupervisor()
        self.process_cleanup = seams.get("process_cleanup")
        engine_registry = seams.get("engine_registry")
        engine_connections = seams.get("engine_connections")
        self._engine_registry = engine_registry
        self._engine_connections = engine_connections
        self._run_service = seams.get("run_service")
        self._provider_turns: ProviderTurnService | None = None
        self.provider_turn_roots: dict[str, dict[str, Any]] = {}
        self.metadata = SessionMetadataService(
            sessions=self.sessions,
            messages=self.messages,
            provider_factory=self.provider_factory,
            emit=self.emit_frontend,
            conversations_changed=self.conversation_events.emit,
            renamed=self.conversation_events.renamed,
        )
        #: Starts the run of late steers. An execution worker leaves it as a
        #: request, which the active worker takes even if this one has ended.
        self.leave_message: LeaveMessage = self.start_run
        self.collaborators = HarnessCollaborators(self)
        #: When the runs of this process leave it, and those it takes over.
        self.handovers = self.collaborators.handovers()

    @property
    def local_runs(self) -> LocalRuns:
        """The runs this process owns, for its execution worker."""
        return self.collaborators.local_runs()

    def _run_context(self, session_id: str) -> dict[str, Any]:
        return self.run_registry.get_context(session_id)

    def engine_registry_for_run(self) -> EngineRegistry:
        """Return the configured factory or the default native/Claude adapter."""
        if self._engine_registry is None:
            self._engine_registry = default_engine_registry()
        return self._engine_registry

    def _engine_connection_service(self) -> EngineConnectionService:
        if self._engine_connections is None:
            self._engine_connections = EngineConnectionService()
        return self._engine_connections

    def run_service_for_engine(self) -> HarnessRunService:
        """Return the configured or default run ownership service."""
        if self._run_service is None:
            self._run_service = HarnessRunService()
        return self._run_service

    def resolve_engine_auth(
        self,
        organization_id: uuid.UUID,
        user_id: int,
        connection_id: uuid.UUID | str | None,
    ) -> AuthConfiguration:
        """Resolve owned personal authorization without persisting credentials."""
        return self._engine_connection_service().resolve(
            organization_id, user_id, connection_id
        )

    @property
    def provider_turn_service(self) -> ProviderTurnService:
        """Lazily construct and cache the per-answer domain service."""
        if self._provider_turns is None:
            self._provider_turns = ProviderTurnService()
        return self._provider_turns

    def provider_turn_context(self, session: HarnessSession) -> dict[str, Any]:
        """Return the run's provider-turn context (accounts, turn id)."""
        return self.collaborators.provider_turns().context(session)

    async def register_provider_use(
        self, turn_id: uuid.UUID | str | None, account_id: uuid.UUID | str | None
    ) -> None:
        """Record that the turn used *account_id* (revocation monitoring)."""
        await self.collaborators.provider_turns().register_use(turn_id, account_id)

    async def finish_provider_hold(self, turn_id: uuid.UUID | str, holder: str) -> None:
        """Release a follower's hold on the provider turn."""
        await self.collaborators.provider_turns().finish_hold(turn_id, holder)

    def watch_provider_followup(
        self, context: dict[str, Any], task: asyncio.Task[object], holder: str
    ) -> None:
        """Cancel the follower task when its provider turn is revoked."""
        self.collaborators.provider_turns().watch_followup(context, task, holder)

    # -- session lifecycle ------------------------------------------------

    def create_session(self, request: NewSession) -> HarnessSession:
        """Create a session row (prompt persisted on run start)."""
        return self.collaborators.session_lifecycle().create(request)

    async def delete_session(self, session_id: uuid.UUID) -> None:
        """Delete a session only after external process ownership is settled."""
        await self.collaborators.session_lifecycle().delete(session_id)

    async def ensure_run_reconciled(
        self, session: HarnessSession, *, force: bool = False
    ) -> bool:
        """Reject mutations that could erase a run another worker drives.

        Call only while no local task drives the session's run. *force* recovers
        a run that nobody drives any more.
        """
        run_service = self.run_service_for_engine()
        attempt = await sync_to_async(
            run_service.repository.get_open_for_session, thread_sensitive=True
        )(session.id)
        if attempt is None:
            return True
        accessor = None
        if attempt.lease_id is not None:
            if self.accessor_factory is None:
                raise ConflictError("Previous engine process cleanup is pending")
            opened = self.accessor_factory(str(session.workspace_id))
            accessor = await opened if inspect.isawaitable(opened) else opened
        if force or attempt.status == HarnessRunStatus.CLOSING.value:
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
        options: EditOptions = DEFAULT_EDIT_OPTIONS,
    ) -> HarnessMessage:
        """Edit a user message, drop the suffix, and rerun with *prompt*."""
        return await self.collaborators.session_lifecycle().edit(
            session_id, message_id=message_id, prompt=prompt, options=options
        )

    def validate_provider_for_run(
        self,
        organization_id: uuid.UUID,
        session: HarnessSession,
        check: ProviderCheck = DEFAULT_PROVIDER_CHECK,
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
            user_id=check.user_id,
            account_ids=check.account_ids,
            check_native_provider=self.provider_factory is None,
        )

    # -- run orchestration --------------------------------------------------

    def is_running(self, session_id: uuid.UUID) -> bool:
        """Return True when a run task is active for *session_id*."""
        key = str(session_id)
        record = self.run_registry.get(key)
        return record is not None and record.is_running

    def reserve_run(
        self,
        session: HarnessSession,
        persist: Callable[[], _Stored],
        *,
        scheduled: bool = False,
    ) -> _Stored | None:
        """Mark *session* busy and store its turn, in one transaction (sync).

        Runs under the workspace admission locks and fence. Manual roots and
        children stay concurrent; a scheduled launch requires an idle running
        workspace without another busy root. Returns None when it is refused.
        """
        stored: list[_Stored] = []

        def reserve() -> bool:
            if not self.sessions.reserve_run(session.id, scheduled=scheduled):
                return False
            stored.append(persist())
            return True

        # A subagent is admitted by its parent's run, whose row is locked first
        # like in every other write of that run.
        with fenced_write():
            self.workspace_admission.admit_run(
                session.workspace_id, scheduled=scheduled, reserve=reserve
            )
        return stored[0] if stored else None

    async def start_run(
        self,
        session: HarnessSession,
        prompt: str,
        options: StartRunOptions = DEFAULT_START_RUN_OPTIONS,
    ) -> HarnessMessage:
        """Admit and start a run of *session* with *prompt*."""
        if self.background.closing:
            raise ConflictError("Agent execution worker is stopping")
        return await self.collaborators.admission().start(session, prompt, options)

    def reconcile_recovered_run(
        self, session_id: uuid.UUID | str, assistant_message_id: uuid.UUID | str
    ) -> None:
        """Reconcile local stop/projection state after confirmed durable recovery."""
        self.collaborators.cancellation().reconcile_recovered_run(
            session_id, assistant_message_id
        )

    async def publish_recovered_run(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> None:
        """Reconcile a durably recovered attempt and release its clients.

        Connected clients leave their old busy/waiting presentation unless a
        fresh local admission already owns the session.
        """
        self.reconcile_recovered_run(session.id, assistant.id)
        if session.status == "idle" and not self.is_running(session.id):
            await self.emit_frontend(
                FRONTEND_EVENT_STATUS,
                self.session_status_payload(session, "idle", assistant=assistant),
                str(session.workspace_id),
            )
        await self.conversation_events.emit(session.workspace_id)

    async def shutdown_runs(self) -> None:
        """Close worker admission and settle owned runs without user-stop intent."""
        await self.background.shutdown(self._shutdown_owned_work)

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
        if not self.is_running(session.id):
            await self.ensure_run_reconciled(session, force=True)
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

    # -- messages of clients --------------------------------------------------

    def for_message(self, _client_message_id: uuid.UUID) -> HarnessService:
        """Return itself: requests are told apart where they are stored."""
        return self

    def is_message_taken(self, _session_id: uuid.UUID) -> bool:
        """Whether the message of :meth:`for_message` was sent before: unknown."""
        return False

    # -- live steering ------------------------------------------------------

    def list_pending_steers(self, session_id: uuid.UUID) -> list[SteerEntry]:
        """Return queued steers a running turn has not picked up yet."""
        return self.collaborators.steering().pending(session_id)

    async def steer_run(
        self,
        session: HarnessSession,
        prompt: str,
        *,
        user_id: int | None = None,
        skill_ids: list[str] | None = None,
        client_message_ids: Sequence[str] = (),
    ) -> SteerEntry:
        """Queue *prompt* so the active run receives it at its next boundary."""
        return await self.collaborators.steering().submit(
            session,
            prompt,
            user_id=user_id,
            skill_ids=skill_ids,
            client_message_ids=client_message_ids,
        )

    async def withdraw_steer(
        self, session: HarnessSession, steer_id: str
    ) -> SteerEntry:
        """Remove a queued steer the run has not consumed yet."""
        return await self.collaborators.steering().withdraw(session, steer_id)

    def drop_run_tracking(self, key: str) -> None:
        """Release local tracking of a settled run."""
        self.collaborators.cancellation().drop_run_tracking(key)

    # -- internals ----------------------------------------------------------

    def spawn_background(self, coro: Awaitable[None]) -> asyncio.Task[None]:
        """Start *coro* as supervised work detached from the request context."""
        return self.background.spawn(coro)

    def on_run_task_done(self, task: asyncio.Task[None], key: str) -> None:
        """Settle tracking when a run task ends (done callback)."""
        self.collaborators.cancellation().on_run_task_done(task, key)

    async def execute_run(self, **turn: Unpack[AdmittedTurn]) -> None:
        """Execute one admitted run (native loop or external engine)."""
        await self.collaborators.execution().execute(**turn)

    async def execute_external_run(
        self, *, engine_id: str, **turn: Unpack[AdmittedTurn]
    ) -> None:
        """Delegate external engine lifecycle work to its execution module."""
        await execute_external_run(
            self.collaborators.external_execution(turn["session"]),
            context=self.run_registry.get_context(str(turn["session"].id)),
            engine_id=engine_id,
            **turn,
        )

    def user_abort_requested(self, session: HarnessSession) -> bool:
        """Return True when a user stop is pending for the session's run tree."""
        return self.collaborators.cancellation().user_abort_requested(session)

    async def record_run_interruption(
        self, session: HarnessSession, assistant: HarnessMessage, *, phase: str
    ) -> None:
        """Delegate to :class:`RunFinalization`."""
        await self.collaborators.finalization().record_interruption(
            session, assistant, phase=phase
        )

    async def finalize_unstarted_run(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> None:
        """Delegate to :class:`RunFinalization`."""
        await self.collaborators.finalization().finalize_unstarted(session, assistant)

    async def finalize_run(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> None:
        """Delegate to :class:`RunFinalization`."""
        await self.collaborators.finalization().finalize(session, assistant)

    async def finalize_owned_claude_error(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> None:
        """Delegate to :class:`RunFinalization`."""
        await self.collaborators.finalization().finalize_owned_engine_error(
            session, assistant
        )

    async def on_runner_event(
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
        if advances_run and self.user_abort_requested(session):
            raise asyncio.CancelledError()
        context = self.provider_turn_context(session)
        if context.get("provider_revocation_message"):
            raise ProviderAccountRevokedError()

        async def record(storable: dict[str, Any]) -> None:
            async with self.run_registry.event_lock(str(session.id)):
                await self.timeline.record(session, assistant, storable)

        await store_event(event, record)
        # A dependency can consume Task.cancel() while persisting or emitting.
        # Keep explicit stop intent authoritative before control returns to the loop.
        if advances_run and self.user_abort_requested(session):
            raise asyncio.CancelledError()

    def session_status_payload(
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

    async def emit_frontend(
        self,
        event: frontend_events.ServerEvent[Any],
        data: dict[str, Any],
        workspace_id: str,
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
                    position = await outlast_outage_sync(
                        self.parts.get_position, part_id
                    )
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
        except Exception:  # pragma: no cover -- forwarding is best-effort
            log.warning(
                "harness_frontend_emit_failed",
                event_name=event,
                exc_info=True,
                secret_safe=True,
            )

    async def run_subagent_tool(
        self,
        *,
        parent: HarnessSession,
        args: TaskArgs,
        ctx: ToolContext,
        subtask_id: str,
        **scope: Unpack[SubagentScope],
    ) -> ToolResult:
        """Run a ``task`` tool call as a child session (native runner port)."""
        return await self.collaborators.subagents().run_tool(
            parent=parent, args=args, ctx=ctx, subtask_id=subtask_id, **scope
        )
