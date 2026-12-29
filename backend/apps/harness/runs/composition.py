"""Compose the run collaborators of :class:`HarnessService` with their ports.

Collaborators are stateless views over the service's shared state (run
registry, repositories, background supervisor, provider-turn roots), so they
are built on use and always see the service's current seams.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from apps.harness.access.base import AccessorFactory
from apps.harness.agent_settings.service import (
    AgentConfigService,
    ProviderConfigService,
)
from apps.harness.interactions.service import InteractionService
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.native.runner import HarnessRunner
from apps.harness.permissions.service import PermissionService
from apps.harness.provider_turns.service import ProviderTurnService
from apps.harness.providers.base import ProviderAdapter
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.repositories.run_recovery import RunRecoveryRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.background_tasks import BackgroundTaskSupervisor
from apps.harness.runs.child_projection import (
    ExternalChildProjection,
    ExternalChildProjectionPorts,
)
from apps.harness.runs.external_execution import ExternalExecutionPorts
from apps.harness.runs.local_runs import LocalRuns
from apps.harness.runs.provider_turns import (
    ProviderTurnLifecycle,
    ProviderTurnLifecyclePorts,
)
from apps.harness.runs.state import RunRegistry
from apps.harness.runs.steering import SteeringPorts, SteeringService
from apps.harness.runs.timeline import RunTimeline
from apps.harness.sessions.conversations import ConversationService
from apps.harness.sessions.engine_folders import EngineFolders
from apps.harness.sessions.events import ConversationEvents
from apps.harness.sessions.history import ProviderHistoryService
from apps.harness.sessions.lifecycle import SessionLifecycle, SessionLifecyclePorts
from apps.harness.sessions.metadata import SessionMetadataService
from apps.harness.sessions.settings import SessionSettingsService
from apps.plugins.services.skills import PluginSkillService
from apps.runners.services.workspace_admission import WorkspaceAdmissionService
from apps.runners.services.workspace_plugin_runtime import (
    WorkspacePluginRuntimeService,
)

from .admission import RunAdmission, RunAdmissionPorts
from .cancellation import RunCancellation, RunCancellationPorts
from .departure import RunDeparture, RunDeparturePorts
from .execution import RunExecution, RunExecutionPorts
from .finalization import ProcessCleanup, RunFinalization, RunFinalizationPorts
from .handover import RunHandoverPorts, RunHandovers
from .launch import RunLaunch, RunLaunchPorts
from .preparation import RunPreparation, RunPreparationPorts
from .resumption import RunResumption, RunResumptionPorts
from .subagent_coordinator import SubagentCoordinator, SubagentCoordinatorPorts

#: Builds the provider adapter of an organization (tests inject fakes).
ProviderFactory = Callable[[uuid.UUID], ProviderAdapter]


class ComposedHarness(Protocol):
    """State and operations of :class:`HarnessService` its run collaborators use."""

    conversation_events: ConversationEvents
    conversations: ConversationService
    handovers: RunHandovers
    history: ProviderHistoryService
    interactions: InteractionService
    messages: type[HarnessMessageRepository]
    metadata: SessionMetadataService
    parts: type[HarnessPartRepository]
    permissions: PermissionService
    plugin_runtime: WorkspacePluginRuntimeService
    run_registry: RunRegistry
    session_settings: SessionSettingsService
    sessions: type[HarnessSessionRepository]
    skills: PluginSkillService
    timeline: RunTimeline
    workspace_admission: WorkspaceAdmissionService
    accessor_factory: AccessorFactory | None
    background: BackgroundTaskSupervisor
    process_cleanup: ProcessCleanup | None
    provider_factory: ProviderFactory | None
    provider_turn_roots: dict[str, dict[str, Any]]
    runner_factory: Callable[..., HarnessRunner] | None

    @property
    def abort_run(self) -> Callable[..., Awaitable[HarnessSession]]:
        """Cancel the active run tree, reject pending user gates, and mark aborted."""
        ...

    @property
    def create_session(self) -> Callable[..., HarnessSession]:
        """Create a session row (prompt persisted on run start)."""
        ...

    @property
    def is_running(self) -> Callable[..., bool]:
        """Return True when a run task is active for *session_id*."""
        ...

    @property
    def reconcile_recovered_run(self) -> Callable[..., None]:
        """Reconcile local stop/projection state after confirmed durable recovery."""
        ...

    @property
    def reserve_run(self) -> Callable[..., Any]:
        """Mark *session* busy and store its turn, in one transaction (sync)."""
        ...

    @property
    def start_run(self) -> Callable[..., Awaitable[HarnessMessage]]:
        """Admit and start a run of *session* with *prompt*."""
        ...

    @property
    def leave_message(self) -> Callable[..., Awaitable[object]]:
        """Start a run with what a settled one leaves behind, in the active worker."""
        ...

    @property
    def validate_provider_for_run(self) -> Callable[..., str]:
        """Ensure provider config and model are present before starting a run."""
        ...

    @property
    def drop_run_tracking(self) -> Callable[..., None]:
        """Release local tracking of a settled run."""
        ...

    @property
    def emit_frontend(self) -> Callable[..., Awaitable[None]]:
        """Forward an event to subscribed frontend clients (never breaks)."""
        ...

    @property
    def engine_registry_for_run(self) -> Callable[..., Any]:
        """Return the configured factory or the default native/Claude adapter."""
        ...

    @property
    def ensure_run_reconciled(self) -> Callable[..., Awaitable[bool]]:
        """Reject mutations that could erase a run another worker drives."""
        ...

    @property
    def execute_external_run(self) -> Callable[..., Awaitable[None]]:
        """Delegate external engine lifecycle work to its execution module."""
        ...

    @property
    def execute_run(self) -> Callable[..., Awaitable[None]]:
        """Execute one admitted run (native loop or external engine)."""
        ...

    @property
    def finalize_owned_claude_error(self) -> Callable[..., Awaitable[None]]:
        """Delegate to :class:`RunFinalization`."""
        ...

    @property
    def finalize_run(self) -> Callable[..., Awaitable[None]]:
        """Delegate to :class:`RunFinalization`."""
        ...

    @property
    def finalize_unstarted_run(self) -> Callable[..., Awaitable[None]]:
        """Delegate to :class:`RunFinalization`."""
        ...

    @property
    def finish_provider_hold(self) -> Callable[..., Awaitable[None]]:
        """Release a follower's hold on the provider turn."""
        ...

    @property
    def on_run_task_done(self) -> Callable[..., None]:
        """Settle tracking when a run task ends (done callback)."""
        ...

    @property
    def on_runner_event(self) -> Callable[..., Awaitable[None]]:
        """Persist a runner event; preflight and monitor own account revocation."""
        ...

    @property
    def provider_turn_context(self) -> Callable[..., dict[str, Any]]:
        """Return the run's provider-turn context (accounts, turn id)."""
        ...

    @property
    def provider_turn_service(self) -> ProviderTurnService:
        """Lazily construct and cache the per-answer domain service."""
        ...

    @property
    def publish_recovered_run(self) -> Callable[..., Awaitable[None]]:
        """Tell clients that a run ended which nobody could continue."""
        ...

    @property
    def record_run_interruption(self) -> Callable[..., Awaitable[None]]:
        """Delegate to :class:`RunFinalization`."""
        ...

    @property
    def register_provider_use(self) -> Callable[..., Awaitable[None]]:
        """Record that the turn used *account_id* (revocation monitoring)."""
        ...

    @property
    def resolve_engine_auth(self) -> Callable[..., Any]:
        """Resolve owned personal authorization without persisting credentials."""
        ...

    @property
    def run_service_for_engine(self) -> Callable[..., Any]:
        """See :class:`HarnessService`."""
        ...

    @property
    def run_subagent_tool(self) -> Callable[..., Awaitable[Any]]:
        """Run a ``task`` tool call as a child session (native runner port)."""
        ...

    @property
    def session_status_payload(self) -> Callable[..., dict[str, Any]]:
        """Shape a ``harness.session_status`` frontend payload."""
        ...

    @property
    def spawn_background(self) -> Callable[..., asyncio.Task[None]]:
        """Start *coro* as supervised work detached from the request context."""
        ...

    @property
    def user_abort_requested(self) -> Callable[..., bool]:
        """Return True when a user stop is pending for the session's run tree."""
        ...

    @property
    def watch_provider_followup(self) -> Callable[..., None]:
        """Cancel the follower task when its provider turn is revoked."""
        ...


class HarnessCollaborators:
    """Build the run collaborators wired to one :class:`HarnessService`."""

    def __init__(self, service: ComposedHarness) -> None:
        self._service = service

    def cancellation(self) -> RunCancellation:
        """Stop, abort and run-task ownership."""
        s = self._service
        steering = self.steering()
        return RunCancellation(
            RunCancellationPorts(
                close_steering=steering.close,
                emit_empty_steer_queue=steering.emit_empty_queue,
                ensure_run_reconciled=s.ensure_run_reconciled,
                release_stale_busy=RunRecoveryRepository.release_stale_busy,
                run_service_for_engine=s.run_service_for_engine,
                spawn_background=s.spawn_background,
                conversations=s.conversations,
                interactions=s.interactions,
                run_registry=s.run_registry,
                sessions=s.sessions,
            )
        )

    def local_runs(self) -> LocalRuns:
        """Return the runs this process owns, for its execution worker."""
        return LocalRuns(
            self._service.run_registry, self.cancellation().cancel_owned_task
        )

    def provider_turns(self) -> ProviderTurnLifecycle:
        """Provider-account holds, monitoring and revocation per answer."""
        s = self._service
        cancellation = self.cancellation()
        return ProviderTurnLifecycle(
            ProviderTurnLifecyclePorts(
                cancel_owned_task=cancellation.cancel_owned_task,
                descendant_keys=cancellation.descendant_keys,
                owned_run_task=cancellation.owned_run_task,
                provider_turn_roots=s.provider_turn_roots,
                provider_turn_service=s.provider_turn_service,
                spawn_background=s.spawn_background,
                interactions=s.interactions,
                run_registry=s.run_registry,
            )
        )

    def launch(self) -> RunLaunch:
        """Start the tasks of an admitted or adopted turn."""
        s = self._service
        return RunLaunch(
            RunLaunchPorts(
                execute_run=s.execute_run,
                finalize_unstarted_run=s.finalize_unstarted_run,
                finish_provider_hold=s.finish_provider_hold,
                on_run_task_done=s.on_run_task_done,
                run_registry=s.run_registry,
                spawn_background=s.spawn_background,
                watch_provider_followup=s.watch_provider_followup,
                messages=s.messages,
                metadata=s.metadata,
            )
        )

    def departure(self) -> RunDeparture:
        """Give paused runs to the next execution worker."""
        s = self._service
        return RunDeparture(
            RunDeparturePorts(
                drop_run_tracking=s.drop_run_tracking,
                forget_provider_turn=self.provider_turns().forget_turn,
                user_abort_requested=s.user_abort_requested,
                launch=self.launch(),
                run_registry=s.run_registry,
            )
        )

    def resumption(self) -> RunResumption:
        """Continue the runs another execution worker gave away."""
        s = self._service
        cancellation = self.cancellation()
        return RunResumption(
            RunResumptionPorts(
                deliver_steers=self.steering().deliver,
                follow_provider_turn=self.provider_turns().follow,
                forget_run=cancellation.forget_run,
                publish_recovered_run=s.publish_recovered_run,
                remember_run=cancellation.remember_run,
                run_registry=s.run_registry,
                run_service=s.run_service_for_engine(),
                launch=self.launch(),
            )
        )

    def handovers(self) -> RunHandovers:
        """Decide when this worker's runs leave; one object for all of them."""
        return RunHandovers(
            RunHandoverPorts(
                resumption=self.resumption, run_registry=self._service.run_registry
            )
        )

    def subagents(self) -> SubagentCoordinator:
        """Child sessions started by the native ``task`` tool."""
        s = self._service
        return SubagentCoordinator(
            SubagentCoordinatorPorts(
                agent_configs_map=AgentConfigService().configs_by_agent,
                catalog_efforts_for_model=ProviderConfigService().model_efforts,
                on_runner_event=s.on_runner_event,
                parent_stop_in_progress=self.cancellation().parent_stop_in_progress,
                provider_turn_context=s.provider_turn_context,
                create_session=s.create_session,
                is_running=s.is_running,
                messages=s.messages,
                run_registry=s.run_registry,
                session_settings=s.session_settings,
                sessions=s.sessions,
                start_run=s.start_run,
            )
        )

    def session_lifecycle(self) -> SessionLifecycle:
        """Session creation, user-message edits and deletion."""
        s = self._service
        return SessionLifecycle(
            SessionLifecyclePorts(
                abort_run=s.abort_run,
                conversation_events=s.conversation_events,
                conversations=s.conversations,
                ensure_run_reconciled=s.ensure_run_reconciled,
                forget_run=self.cancellation().forget_run,
                interactions=s.interactions,
                is_running=s.is_running,
                messages=s.messages,
                parts=s.parts,
                provider_turn_context=s.provider_turn_context,
                resolve_engine_auth=s.resolve_engine_auth,
                run_registry=s.run_registry,
                session_settings=s.session_settings,
                sessions=s.sessions,
                skills=s.skills,
                start_run=s.start_run,
                sweep_engine_folders=self.engine_folders().sweep,
                workspace_admission=s.workspace_admission,
            )
        )

    def engine_folders(self) -> EngineFolders:
        """Cleanup of what external engines keep of deleted chats."""
        s = self._service
        return EngineFolders(s.sessions, s.accessor_factory, s.spawn_background)

    def steering(self) -> SteeringService:
        """Live steers queued into running turns."""
        s = self._service
        return SteeringService(
            SteeringPorts(
                closing=lambda: s.background.closing,
                conversations=s.conversations,
                emit_frontend=s.emit_frontend,
                is_running=s.is_running,
                leave_message=s.leave_message,
                parts=s.parts,
                run_registry=s.run_registry,
                skills=s.skills,
                spawn_background=s.spawn_background,
                timeline=s.timeline,
                user_abort_requested=s.user_abort_requested,
            )
        )

    def finalization(self) -> RunFinalization:
        """Terminal persistence, cleanup and follow-ups of a run."""
        s = self._service
        steering = self.steering()
        providers = self.provider_turns()
        return RunFinalization(
            RunFinalizationPorts(
                close_steering=steering.close,
                closing=lambda: s.background.closing,
                conversation_events=s.conversation_events,
                drop_run_tracking=s.drop_run_tracking,
                emit_frontend=s.emit_frontend,
                finish_provider_hold=s.finish_provider_hold,
                finish_provider_turn=providers.finish_turn,
                forget_provider_turn=providers.forget_turn,
                forget_run=self.cancellation().forget_run,
                maybe_finish_provider_monitor=providers.maybe_finish_monitor,
                messages=s.messages,
                metadata=s.metadata,
                process_cleanup=s.process_cleanup,
                provider_turn_roots=s.provider_turn_roots,
                provider_turn_service=s.provider_turn_service,
                run_registry=s.run_registry,
                schedule_steer_followup=steering.schedule_followup,
                session_status_payload=s.session_status_payload,
                spawn_background=s.spawn_background,
                timeline=s.timeline,
                user_abort_requested=s.user_abort_requested,
                watch_provider_followup=s.watch_provider_followup,
            )
        )

    def child_projection(self) -> ExternalChildProjection:
        """Projection of external engines' subagents into child sessions."""
        s = self._service
        return ExternalChildProjection(
            ExternalChildProjectionPorts(
                drop_run_tracking=s.drop_run_tracking,
                messages=s.messages,
                on_runner_event=s.on_runner_event,
                run_registry=s.run_registry,
                sessions=s.sessions,
                timeline=s.timeline,
                user_abort_requested=s.user_abort_requested,
            )
        )

    def admission(self) -> RunAdmission:
        """Run admission with its preparation step."""
        s = self._service
        cancellation = self.cancellation()
        preparation = RunPreparation(
            RunPreparationPorts(
                accessor_factory=s.accessor_factory,
                capture_provider_account_ids=(
                    s.provider_turn_service.capture_account_ids
                ),
                forget_run=cancellation.forget_run,
                provider_turn_context=s.provider_turn_context,
                remember_run=cancellation.remember_run,
                reconcile_recovered_run=s.reconcile_recovered_run,
                release_stale_busy=RunRecoveryRepository.release_stale_busy,
                resolve_engine_auth=s.resolve_engine_auth,
                run_service_for_engine=s.run_service_for_engine,
                sessions=s.sessions,
                skills=s.skills,
                user_abort_requested=s.user_abort_requested,
                validate_provider_for_run=s.validate_provider_for_run,
                workspace_admission=s.workspace_admission,
            )
        )
        ports = RunAdmissionPorts(
            run_registry=s.run_registry,
            cancel_owned_task=cancellation.cancel_owned_task,
            commit_message_edit=self.session_lifecycle().commit_edit,
            deliver_steers=self.steering().deliver,
            emit_frontend=s.emit_frontend,
            finish_provider_hold=s.finish_provider_hold,
            follow_provider_turn=self.provider_turns().follow,
            forget_run=cancellation.forget_run,
            provider_turn_service=s.provider_turn_service,
            run_service_for_engine=s.run_service_for_engine,
            session_status_payload=s.session_status_payload,
            tree_for=s.handovers.tree_for,
            user_abort_requested=s.user_abort_requested,
            history=s.history,
            launch=self.launch(),
            messages=s.messages,
            reserve_run=s.reserve_run,
            sessions=s.sessions,
        )
        return RunAdmission(ports, preparation)

    def execution(self) -> RunExecution:
        """Build the executor of admitted native runs."""
        s = self._service
        finalization = self.finalization()
        providers = self.provider_turns()
        return RunExecution(
            RunExecutionPorts(
                run_registry=s.run_registry,
                accessor_factory=s.accessor_factory,
                cleanup_session_processes=finalization.cleanup_session_processes,
                departure=self.departure(),
                engine_registry_for_run=s.engine_registry_for_run,
                execute_external_run=s.execute_external_run,
                finalize_run=s.finalize_run,
                finish_mcp_recordings=finalization.finish_recordings,
                last_assistant_step_tokens=s.history.last_assistant_step_tokens,
                on_runner_event=s.on_runner_event,
                provider_factory=s.provider_factory,
                provider_turn_revocation_message=providers.revocation_message,
                provider_turn_service=s.provider_turn_service,
                record_run_interruption=s.record_run_interruption,
                resolve_run_model_limits=ProviderConfigService().model_limits,
                run_subagent_tool=s.run_subagent_tool,
                runner_factory=s.runner_factory,
                user_abort_requested=s.user_abort_requested,
                interactions=s.interactions,
                messages=s.messages,
                plugin_runtime=s.plugin_runtime,
                sessions=s.sessions,
                timeline=s.timeline,
                agent_configs=AgentConfigService().configs_by_agent,
            )
        )

    def external_execution(self, session: HarnessSession) -> ExternalExecutionPorts:
        """Ports of one external engine (Claude, Codex) run of *session*."""
        s = self._service
        projection = self.child_projection()
        finalization = self.finalization()
        providers = self.provider_turns()
        return ExternalExecutionPorts(
            begin_finalization=lambda: s.run_registry.ensure(
                str(session.id)
            ).begin_finalization(),
            accessor_factory=s.accessor_factory,
            cleanup_session_processes=finalization.cleanup_session_processes,
            departure=self.departure(),
            drop_run_tracking=s.drop_run_tracking,
            engine_registry_for_run=s.engine_registry_for_run,
            finalize_external_children=projection.finalize_children,
            finalize_owned_claude_error=s.finalize_owned_claude_error,
            finalize_run=s.finalize_run,
            finish_mcp_recordings=finalization.finish_recordings,
            forget_lost_children=projection.forget_children,
            forget_provider_turn=providers.forget_turn,
            on_external_child_event=projection.on_child_event,
            on_external_root_event=projection.on_root_event,
            pause=s.run_registry.pause_gate(str(session.id)),
            provider_turn_revocation_message=providers.revocation_message,
            run_subagent_tool=s.run_subagent_tool,
            settle_stream=s.timeline.settle_stream,
            sweep_engine_folders=self.engine_folders().sweep,
            user_abort_requested=s.user_abort_requested,
            interactions=s.interactions,
            messages=s.messages,
            permissions=s.permissions,
            plugin_runtime=s.plugin_runtime,
            register_provider_use=s.register_provider_use,
            resolve_engine_auth=s.resolve_engine_auth,
        )
