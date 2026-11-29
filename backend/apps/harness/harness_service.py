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
from .engines.child_projection import (
    ExternalChildProjection,
    ExternalChildProjectionPorts,
)
from .interactions.service import InteractionService
from .media.tool_media import ToolMediaStore
from .models import (
    HarnessMessage,
    HarnessRunStatus,
    HarnessSession,
)
from .permissions.service import PermissionService
from .providers.base import LLMMessage, ProviderAdapter
from .runner import HarnessRunner
from .runs.events import publish_session_activity, session_status_payload
from .runs.finalization import RunFinalization, RunFinalizationPorts
from .runs.steering import SteerEntry
from .runs.steering_service import SteeringPorts, SteeringService
from .runs.timeline import (
    FRONTEND_EVENT_PART,
    FRONTEND_EVENT_SUBTASK_STARTED,
    RunTimeline,
)
from .scheduled_messages.service import ScheduledMessageService
from .services import AgentConfigService, ProviderConfigService
from .sessions.access import SessionAccessService
from .sessions.conversations import ConversationService
from .sessions.events import ConversationEvents
from .sessions.history import ProviderHistoryService
from .sessions.lifecycle import SessionLifecycle, SessionLifecyclePorts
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

    def _run_cancellation(self) -> Any:
        """Compose RunCancellation with the current application ports."""
        from .runs.cancellation import RunCancellation, RunCancellationPorts

        return RunCancellation(
            RunCancellationPorts(
                close_steering=self._steering().close,
                emit_empty_steer_queue=self._steering().emit_empty_queue,
                ensure_external_attempt_reconciled=self._ensure_external_attempt_reconciled,
                run_service_for_engine=self._run_service_for_engine,
                spawn_background=self._spawn_background,
                conversations=self.conversations,
                interactions=self.interactions,
                run_registry=self.run_registry,
                sessions=self.sessions,
            )
        )

    def _provider_turn_lifecycle(self) -> Any:
        """Compose ProviderTurnLifecycle with the current application ports."""
        from .provider_turns.lifecycle import (
            ProviderTurnLifecycle,
            ProviderTurnLifecyclePorts,
        )

        cancellation = self._run_cancellation()
        return ProviderTurnLifecycle(
            ProviderTurnLifecyclePorts(
                cancel_owned_task=cancellation.cancel_owned_task,
                descendant_keys=cancellation.descendant_keys,
                owned_run_task=cancellation.owned_run_task,
                provider_turn_roots=self._provider_turn_roots,
                provider_turn_service=self._provider_turn_service,
                interactions=self.interactions,
                run_registry=self.run_registry,
            )
        )

    def _subagent_coordinator(self) -> Any:
        """Compose SubagentCoordinator with the current application ports."""
        from .runs.subagent_coordinator import (
            SubagentCoordinator,
            SubagentCoordinatorPorts,
        )

        return SubagentCoordinator(
            SubagentCoordinatorPorts(
                agent_configs_map=AgentConfigService().configs_by_agent,
                catalog_efforts_for_model=ProviderConfigService().model_efforts,
                on_runner_event=self._on_runner_event,
                parent_stop_in_progress=self._run_cancellation().parent_stop_in_progress,
                provider_turn_context=self._provider_turn_context,
                create_session=self.create_session,
                is_running=self.is_running,
                messages=self.messages,
                run_registry=self.run_registry,
                session_settings=self.session_settings,
                sessions=self.sessions,
                start_run=self.start_run,
            )
        )

    def _session_lifecycle(self) -> SessionLifecycle:
        """Compose SessionLifecycle with the current application ports."""
        return SessionLifecycle(
            SessionLifecyclePorts(
                conversation_events=self.conversation_events,
                conversations=self.conversations,
                messages=self.messages,
                parts=self.parts,
                provider_turn_context=self._provider_turn_context,
                resolve_engine_auth=self._resolve_engine_auth,
                session_settings=self.session_settings,
                sessions=self.sessions,
                skills=self.skills,
                workspace_admission=self.workspace_admission,
            )
        )

    def _steering(self) -> SteeringService:
        """Compose SteeringService with the current application ports."""
        return SteeringService(
            SteeringPorts(
                closing=lambda: self._background.closing,
                conversations=self.conversations,
                emit_frontend=self._emit_frontend,
                is_running=self.is_running,
                parts=self.parts,
                run_registry=self.run_registry,
                spawn_background=self._spawn_background,
                start_run=self.start_run,
                timeline=self.timeline,
                user_abort_requested=self._user_abort_requested,
            )
        )

    def _run_finalization(self) -> RunFinalization:
        """Compose RunFinalization with the current application ports."""
        steering = self._steering()
        providers = self._provider_turn_lifecycle()
        return RunFinalization(
            RunFinalizationPorts(
                close_steering=steering.close,
                closing=lambda: self._background.closing,
                conversation_events=self.conversation_events,
                drop_run_tracking=self._drop_run_tracking,
                emit_frontend=self._emit_frontend,
                finish_provider_hold=self._finish_provider_hold,
                finish_provider_turn=providers.finish_turn,
                forget_run=self._run_cancellation().forget_run,
                maybe_finish_provider_monitor=providers.maybe_finish_monitor,
                messages=self.messages,
                metadata=self.metadata,
                process_cleanup=self._process_cleanup,
                provider_turn_roots=self._provider_turn_roots,
                provider_turn_service=self._provider_turn_service,
                run_registry=self.run_registry,
                schedule_steer_followup=steering.schedule_followup,
                session_status_payload=self._session_status_payload,
                sessions=self.sessions,
                spawn_background=self._spawn_background,
                timeline=self.timeline,
                user_abort_requested=self._user_abort_requested,
                watch_provider_followup=self._watch_provider_followup,
            )
        )

    def _child_projection(self) -> ExternalChildProjection:
        """Compose ExternalChildProjection with the current application ports."""
        return ExternalChildProjection(
            ExternalChildProjectionPorts(
                drop_run_tracking=self._drop_run_tracking,
                messages=self.messages,
                on_runner_event=self._on_runner_event,
                run_registry=self.run_registry,
                sessions=self.sessions,
                timeline=self.timeline,
                user_abort_requested=self._user_abort_requested,
            )
        )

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
        return self._provider_turn_lifecycle().context(session)

    async def _register_provider_use(
        self, turn_id: uuid.UUID | str | None, account_id: uuid.UUID | str | None
    ) -> None:
        """Record that the turn used *account_id* (revocation monitoring)."""
        await self._provider_turn_lifecycle().register_use(turn_id, account_id)

    async def _finish_provider_hold(
        self, turn_id: uuid.UUID | str, holder: str
    ) -> None:
        """Release a follower's hold on the provider turn."""
        await self._provider_turn_lifecycle().finish_hold(turn_id, holder)

    def _watch_provider_followup(
        self, context: dict[str, Any], task: asyncio.Task, holder: str
    ) -> None:
        """Cancel the follower task when its provider turn is revoked."""
        self._provider_turn_lifecycle().watch_followup(context, task, holder)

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
        return self._session_lifecycle().create(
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
        session = await sync_to_async(self.conversations.get_session)(session_id)
        await sync_to_async(self.workspace_admission.ensure_interactions_available)(
            session.workspace_id
        )
        if (
            session.parent_id is not None
            and getattr(session, "harness_id", "native") == "claude"
        ):
            parent = await sync_to_async(self.sessions.get_by_id)(session.parent_id)
            if (
                parent is not None
                and getattr(parent, "harness_id", "native") == "claude"
            ):
                if self.is_running(parent.id):
                    await self.abort_run(parent.id)
                await self._ensure_external_attempt_reconciled(parent, force=True)
        if self.is_running(session.id):
            await self.abort_run(session.id)
        # A closing attempt with unconfirmed runner cleanup must survive deletion.
        await self._ensure_external_attempt_reconciled(session, force=True)
        deleted_ids = await sync_to_async(self.sessions.list_descendant_ids)(session.id)
        await sync_to_async(self.sessions.delete)(session)
        self.run_registry.clear_abort(str(session.id))
        self._run_cancellation().forget_run(str(session.id))
        # Deleted chats (and cascaded subagents) keep no Computer Use REPL.
        await session_hosts.close_sessions(deleted_ids, reason="chat_deleted")
        if session.parent_id is None:
            await self.conversation_events.emit(session.workspace_id)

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
        if not prompt or not prompt.strip():
            raise ValueError("prompt must not be empty")
        session = await sync_to_async(self.conversations.get_session)(session_id)
        await sync_to_async(self.workspace_admission.ensure_interactions_available)(
            session.workspace_id
        )
        SessionAccessService.require_user_promptable(session.parent_id)
        if self.is_running(session.id):
            raise ConflictError(
                f"Harness session '{session.id}' already has an active run"
            )
        SessionAccessService.require_external_owner(
            engine_id=getattr(session, "harness_id", "native"),
            owner_id=getattr(session, "created_by_id", None),
            user_id=user_id,
            message="Only the session owner may edit an external conversation",
        )
        await self._ensure_external_attempt_reconciled(session, force=True)
        await self._session_lifecycle().prepare_edit(
            session,
            message_id=message_id,
            mode=mode,
            model=model,
            reasoning_effort=reasoning_effort,
            skill_ids=skill_ids,
            organization_id=organization_id,
            user_id=user_id,
        )
        return await self.start_run(
            session,
            prompt.strip(),
            organization_id=organization_id or session.organization_id,
            workspace_id=workspace_id or str(session.workspace_id),
            user_id=user_id,
            skill_ids=skill_ids,
            _edit_message_id=message_id,
        )

    async def _commit_message_edit(
        self,
        session: HarnessSession,
        suffix_ids: list[uuid.UUID],
        *,
        model: str,
        reasoning_effort: str,
    ) -> None:
        """Replace an admitted edit's suffix before its runner can start."""
        child_ids = await self._session_lifecycle().suffix_child_ids(suffix_ids)
        for child_id in child_ids:
            aborted_child = await self.abort_run(child_id)
            await self._ensure_external_attempt_reconciled(aborted_child, force=True)
        permission_ids, question_ids = await sync_to_async(
            self.sessions.commit_message_edit
        )(
            session,
            suffix_ids=suffix_ids,
            child_ids=child_ids,
            model=model,
            reasoning_effort=reasoning_effort,
        )
        self.interactions.cancel_waiters(permission_ids, question_ids)
        if getattr(session, "harness_id", "native") != "native":
            from .engines.codex.catalog import codex_provider

            session.external_session_id = ""
            session.engine_state = (
                {"provider_id": codex_provider(session.model, session.engine_state)}
                if session.harness_id == "codex"
                else {}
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
        """Compose the RunAdmission boundary with its explicit ports."""
        if self._background.closing:
            raise ConflictError("Agent execution worker is stopping")
        from .runs.admission import RunAdmission, RunAdmissionPorts
        from .runs.preparation import RunPreparation, RunPreparationPorts

        cancellation = self._run_cancellation()
        preparation = RunPreparation(
            RunPreparationPorts(
                accessor_factory=self._accessor_factory,
                available_session_skill_ids=self._session_lifecycle().available_skill_ids,
                capture_provider_account_ids=(
                    self._provider_turn_service.capture_account_ids
                ),
                forget_run=cancellation.forget_run,
                provider_turn_context=self._provider_turn_context,
                remember_run=cancellation.remember_run,
                reconcile_recovered_run=self.reconcile_recovered_run,
                resolve_engine_auth=self._resolve_engine_auth,
                run_service_for_engine=self._run_service_for_engine,
                session_settings=self.session_settings,
                sessions=self.sessions,
                skills=self.skills,
                user_abort_requested=self._user_abort_requested,
                validate_provider_for_run=self.validate_provider_for_run,
                workspace_admission=self.workspace_admission,
            )
        )
        ports = RunAdmissionPorts(
            run_registry=self.run_registry,
            cancel_owned_task=cancellation.cancel_owned_task,
            commit_message_edit=self._commit_message_edit,
            deliver_steers=self._steering().deliver,
            emit_frontend=self._emit_frontend,
            execute_run=self._execute_run,
            finalize_unstarted_run=self._finalize_unstarted_run,
            finish_provider_hold=self._finish_provider_hold,
            forget_run=cancellation.forget_run,
            monitor_provider_turn=self._provider_turn_lifecycle().monitor_turn,
            on_run_task_done=self._on_run_task_done,
            provider_turn_roots=self._provider_turn_roots,
            provider_turn_service=self._provider_turn_service,
            run_service_for_engine=self._run_service_for_engine,
            session_status_payload=self._session_status_payload,
            spawn_background=self._spawn_background,
            user_abort_requested=self._user_abort_requested,
            watch_provider_followup=self._watch_provider_followup,
            history=self.history,
            messages=self.messages,
            metadata=self.metadata,
            reserve_run=self.reserve_run,
            sessions=self.sessions,
        )
        return await RunAdmission(ports, preparation).start(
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
        self._run_cancellation().reconcile_recovered_run(
            session_id, assistant_message_id
        )

    async def shutdown_runs(self) -> None:
        """Close worker admission and settle owned runs without user-stop intent."""
        await self._background.shutdown(self._shutdown_owned_work)

    async def _shutdown_owned_work(self) -> None:
        """Stop provider producers, join executions, then release their holders."""
        providers = self._provider_turn_lifecycle()
        contexts = providers.cancel_background_work()
        try:
            await self._run_cancellation().shutdown()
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
        await self._steering().discard(session)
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
                    return await self._run_cancellation().abort_run_tree(parent)
        return await self._run_cancellation().abort_run_tree(session)

    # -- live steering ------------------------------------------------------

    def list_pending_steers(self, session_id: uuid.UUID) -> list[SteerEntry]:
        """Return queued steers a running turn has not picked up yet."""
        return self._steering().pending(session_id)

    async def steer_run(
        self, session: HarnessSession, prompt: str, *, user_id: int | None = None
    ) -> SteerEntry:
        """Queue *prompt* so the active run receives it at its next boundary."""
        return await self._steering().submit(session, prompt, user_id=user_id)

    async def withdraw_steer(
        self, session: HarnessSession, steer_id: str
    ) -> SteerEntry:
        """Remove a queued steer the run has not consumed yet."""
        return await self._steering().withdraw(session, steer_id)

    def _drop_run_tracking(self, key: str) -> None:
        """Release local tracking of a settled run."""
        self._run_cancellation().drop_run_tracking(key)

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
        self._run_cancellation().on_run_task_done(task, key)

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
        """Compose the RunExecution boundary with its explicit ports."""
        from .runs.execution import RunExecution, RunExecutionPorts

        finalization = self._run_finalization()
        providers = self._provider_turn_lifecycle()
        ports = RunExecutionPorts(
            run_registry=self.run_registry,
            accessor_factory=self._accessor_factory,
            cleanup_session_processes=finalization.cleanup_session_processes,
            engine_registry_for_run=self._engine_registry_for_run,
            execute_external_run=self._execute_external_run,
            finalize_run=self._finalize_run,
            finish_mcp_recordings=finalization.finish_recordings,
            last_assistant_step_tokens=self.history.last_assistant_step_tokens,
            on_runner_event=self._on_runner_event,
            provider_factory=self._provider_factory,
            provider_turn_revocation_message=providers.revocation_message,
            provider_turn_service=self._provider_turn_service,
            record_run_interruption=self._record_run_interruption,
            resolve_run_model_limits=ProviderConfigService().model_limits,
            run_subagent_tool=self._run_subagent_tool,
            runner_factory=self._runner_factory,
            user_abort_requested=self._user_abort_requested,
            interactions=self.interactions,
            messages=self.messages,
            plugin_runtime=self.plugin_runtime,
            sessions=self.sessions,
            timeline=self.timeline,
            agent_configs=AgentConfigService().configs_by_agent,
        )
        return await RunExecution(ports).execute(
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
        from .engines.execution import ExternalExecutionPorts, execute_external_run

        projection = self._child_projection()
        finalization = self._run_finalization()
        providers = self._provider_turn_lifecycle()
        ports = ExternalExecutionPorts(
            begin_finalization=lambda: self.run_registry.ensure(
                str(session.id)
            ).begin_finalization(),
            accessor_factory=self._accessor_factory,
            cancel_owned_task=self._run_cancellation().cancel_owned_task,
            cleanup_session_processes=finalization.cleanup_session_processes,
            drop_run_tracking=self._drop_run_tracking,
            engine_registry_for_run=self._engine_registry_for_run,
            finalize_external_children=projection.finalize_children,
            finalize_owned_claude_error=self._finalize_owned_claude_error,
            finalize_run=self._finalize_run,
            finish_mcp_recordings=finalization.finish_recordings,
            on_external_child_event=projection.on_child_event,
            on_external_root_event=projection.on_root_event,
            provider_turn_revocation_message=providers.revocation_message,
            run_subagent_tool=self._run_subagent_tool,
            user_abort_requested=self._user_abort_requested,
            interactions=self.interactions,
            messages=self.messages,
            permissions=self.permissions,
            plugin_runtime=self.plugin_runtime,
            register_provider_use=self._register_provider_use,
            resolve_engine_auth=self._resolve_engine_auth,
        )
        await execute_external_run(
            ports,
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
        return self._run_cancellation().user_abort_requested(session)

    async def _record_run_interruption(
        self, session: HarnessSession, assistant: HarnessMessage, *, phase: str
    ) -> None:
        """Delegate to :class:`RunFinalization`."""
        await self._run_finalization().record_interruption(
            session, assistant, phase=phase
        )

    async def _finalize_unstarted_run(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> None:
        """Delegate to :class:`RunFinalization`."""
        await self._run_finalization().finalize_unstarted(session, assistant)

    async def _finalize_run(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> None:
        """Delegate to :class:`RunFinalization`."""
        await self._run_finalization().finalize(session, assistant)

    async def _finalize_owned_claude_error(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> None:
        """Delegate to :class:`RunFinalization`."""
        await self._run_finalization().finalize_owned_engine_error(session, assistant)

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
        return await self._subagent_coordinator().run_tool(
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
