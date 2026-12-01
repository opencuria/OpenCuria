"""Compose the run collaborators of :class:`HarnessService` with their ports.

Collaborators are stateless views over the service's shared state (run
registry, repositories, background supervisor, provider-turn roots), so they
are built on use and always see the service's current seams.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from apps.harness.engines.child_projection import (
    ExternalChildProjection,
    ExternalChildProjectionPorts,
)
from apps.harness.engines.execution import ExternalExecutionPorts
from apps.harness.models import HarnessSession
from apps.harness.provider_turns.lifecycle import (
    ProviderTurnLifecycle,
    ProviderTurnLifecyclePorts,
)
from apps.harness.services import AgentConfigService, ProviderConfigService
from apps.harness.sessions.lifecycle import SessionLifecycle, SessionLifecyclePorts

from .admission import RunAdmission, RunAdmissionPorts
from .cancellation import RunCancellation, RunCancellationPorts
from .execution import RunExecution, RunExecutionPorts
from .finalization import RunFinalization, RunFinalizationPorts
from .preparation import RunPreparation, RunPreparationPorts
from .steering_service import SteeringPorts, SteeringService
from .subagent_coordinator import SubagentCoordinator, SubagentCoordinatorPorts

if TYPE_CHECKING:
    from apps.harness.harness_service import HarnessService


class HarnessCollaborators:
    """Build the run collaborators wired to one :class:`HarnessService`."""

    def __init__(self, service: HarnessService) -> None:
        self._service = service

    def cancellation(self) -> RunCancellation:
        """Stop, abort and run-task ownership."""
        s = self._service
        steering = self.steering()
        return RunCancellation(
            RunCancellationPorts(
                close_steering=steering.close,
                emit_empty_steer_queue=steering.emit_empty_queue,
                ensure_external_attempt_reconciled=s._ensure_external_attempt_reconciled,
                run_service_for_engine=s._run_service_for_engine,
                spawn_background=s._spawn_background,
                conversations=s.conversations,
                interactions=s.interactions,
                run_registry=s.run_registry,
                sessions=s.sessions,
            )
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
                provider_turn_roots=s._provider_turn_roots,
                provider_turn_service=s._provider_turn_service,
                interactions=s.interactions,
                run_registry=s.run_registry,
            )
        )

    def subagents(self) -> SubagentCoordinator:
        """Child sessions started by the native ``task`` tool."""
        s = self._service
        return SubagentCoordinator(
            SubagentCoordinatorPorts(
                agent_configs_map=AgentConfigService().configs_by_agent,
                catalog_efforts_for_model=ProviderConfigService().model_efforts,
                on_runner_event=s._on_runner_event,
                parent_stop_in_progress=self.cancellation().parent_stop_in_progress,
                provider_turn_context=s._provider_turn_context,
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
                ensure_external_attempt_reconciled=s._ensure_external_attempt_reconciled,
                forget_run=self.cancellation().forget_run,
                interactions=s.interactions,
                is_running=s.is_running,
                messages=s.messages,
                parts=s.parts,
                provider_turn_context=s._provider_turn_context,
                resolve_engine_auth=s._resolve_engine_auth,
                run_registry=s.run_registry,
                session_settings=s.session_settings,
                sessions=s.sessions,
                skills=s.skills,
                start_run=s.start_run,
                workspace_admission=s.workspace_admission,
            )
        )

    def steering(self) -> SteeringService:
        """Live steers queued into running turns."""
        s = self._service
        return SteeringService(
            SteeringPorts(
                closing=lambda: s._background.closing,
                conversations=s.conversations,
                emit_frontend=s._emit_frontend,
                is_running=s.is_running,
                parts=s.parts,
                run_registry=s.run_registry,
                spawn_background=s._spawn_background,
                start_run=s.start_run,
                timeline=s.timeline,
                user_abort_requested=s._user_abort_requested,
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
                closing=lambda: s._background.closing,
                conversation_events=s.conversation_events,
                drop_run_tracking=s._drop_run_tracking,
                emit_frontend=s._emit_frontend,
                finish_provider_hold=s._finish_provider_hold,
                finish_provider_turn=providers.finish_turn,
                forget_run=self.cancellation().forget_run,
                maybe_finish_provider_monitor=providers.maybe_finish_monitor,
                messages=s.messages,
                metadata=s.metadata,
                process_cleanup=s._process_cleanup,
                provider_turn_roots=s._provider_turn_roots,
                provider_turn_service=s._provider_turn_service,
                run_registry=s.run_registry,
                schedule_steer_followup=steering.schedule_followup,
                session_status_payload=s._session_status_payload,
                sessions=s.sessions,
                spawn_background=s._spawn_background,
                timeline=s.timeline,
                user_abort_requested=s._user_abort_requested,
                watch_provider_followup=s._watch_provider_followup,
            )
        )

    def child_projection(self) -> ExternalChildProjection:
        """Projection of external engines' subagents into child sessions."""
        s = self._service
        return ExternalChildProjection(
            ExternalChildProjectionPorts(
                drop_run_tracking=s._drop_run_tracking,
                messages=s.messages,
                on_runner_event=s._on_runner_event,
                run_registry=s.run_registry,
                sessions=s.sessions,
                timeline=s.timeline,
                user_abort_requested=s._user_abort_requested,
            )
        )

    def admission(self) -> RunAdmission:
        """Run admission with its preparation step."""
        s = self._service
        cancellation = self.cancellation()
        preparation = RunPreparation(
            RunPreparationPorts(
                accessor_factory=s._accessor_factory,
                available_session_skill_ids=self.session_lifecycle().available_skill_ids,
                capture_provider_account_ids=(
                    s._provider_turn_service.capture_account_ids
                ),
                forget_run=cancellation.forget_run,
                provider_turn_context=s._provider_turn_context,
                remember_run=cancellation.remember_run,
                reconcile_recovered_run=s.reconcile_recovered_run,
                resolve_engine_auth=s._resolve_engine_auth,
                run_service_for_engine=s._run_service_for_engine,
                session_settings=s.session_settings,
                sessions=s.sessions,
                skills=s.skills,
                user_abort_requested=s._user_abort_requested,
                validate_provider_for_run=s.validate_provider_for_run,
                workspace_admission=s.workspace_admission,
            )
        )
        ports = RunAdmissionPorts(
            run_registry=s.run_registry,
            cancel_owned_task=cancellation.cancel_owned_task,
            commit_message_edit=self.session_lifecycle().commit_edit,
            deliver_steers=self.steering().deliver,
            emit_frontend=s._emit_frontend,
            execute_run=s._execute_run,
            finalize_unstarted_run=s._finalize_unstarted_run,
            finish_provider_hold=s._finish_provider_hold,
            forget_run=cancellation.forget_run,
            monitor_provider_turn=self.provider_turns().monitor_turn,
            on_run_task_done=s._on_run_task_done,
            provider_turn_roots=s._provider_turn_roots,
            provider_turn_service=s._provider_turn_service,
            run_service_for_engine=s._run_service_for_engine,
            session_status_payload=s._session_status_payload,
            spawn_background=s._spawn_background,
            user_abort_requested=s._user_abort_requested,
            watch_provider_followup=s._watch_provider_followup,
            history=s.history,
            messages=s.messages,
            metadata=s.metadata,
            reserve_run=s.reserve_run,
            sessions=s.sessions,
        )
        return RunAdmission(ports, preparation)

    def execution(self) -> RunExecution:
        """Execution of one admitted native run."""
        s = self._service
        finalization = self.finalization()
        providers = self.provider_turns()
        return RunExecution(
            RunExecutionPorts(
                run_registry=s.run_registry,
                accessor_factory=s._accessor_factory,
                cleanup_session_processes=finalization.cleanup_session_processes,
                engine_registry_for_run=s._engine_registry_for_run,
                execute_external_run=s._execute_external_run,
                finalize_run=s._finalize_run,
                finish_mcp_recordings=finalization.finish_recordings,
                last_assistant_step_tokens=s.history.last_assistant_step_tokens,
                on_runner_event=s._on_runner_event,
                provider_factory=s._provider_factory,
                provider_turn_revocation_message=providers.revocation_message,
                provider_turn_service=s._provider_turn_service,
                record_run_interruption=s._record_run_interruption,
                resolve_run_model_limits=ProviderConfigService().model_limits,
                run_subagent_tool=s._run_subagent_tool,
                runner_factory=s._runner_factory,
                user_abort_requested=s._user_abort_requested,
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
            accessor_factory=s._accessor_factory,
            cancel_owned_task=self.cancellation().cancel_owned_task,
            cleanup_session_processes=finalization.cleanup_session_processes,
            drop_run_tracking=s._drop_run_tracking,
            engine_registry_for_run=s._engine_registry_for_run,
            finalize_external_children=projection.finalize_children,
            finalize_owned_claude_error=s._finalize_owned_claude_error,
            finalize_run=s._finalize_run,
            finish_mcp_recordings=finalization.finish_recordings,
            on_external_child_event=projection.on_child_event,
            on_external_root_event=projection.on_root_event,
            provider_turn_revocation_message=providers.revocation_message,
            run_subagent_tool=s._run_subagent_tool,
            user_abort_requested=s._user_abort_requested,
            interactions=s.interactions,
            messages=s.messages,
            permissions=s.permissions,
            plugin_runtime=s.plugin_runtime,
            register_provider_use=s._register_provider_use,
            resolve_engine_auth=s._resolve_engine_auth,
        )
