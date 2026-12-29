"""Native execution with explicit runtime and persistence dependencies."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Unpack

import anyio
import structlog
from asgiref.sync import sync_to_async

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.agent_settings.service import (
    ComputerUseSettings,
    ProviderConfigService,
)
from apps.harness.computer_use.recordings import append_video_to_output
from apps.harness.contracts.engine import RunOptions, RunResult
from apps.harness.contracts.handover import HANDOVER_FINISH
from apps.harness.engines.runs import RunOwnership
from apps.harness.interactions.service import InteractionService
from apps.harness.mcp_client import runtime as mcp_runtime_module
from apps.harness.mcp_client.reload import PluginChange, PluginReloader
from apps.harness.mcp_client.runtime import McpRuntime
from apps.harness.models.sessions import HarnessSession
from apps.harness.native.provider_steps import ModelBinding, ModelResolver
from apps.harness.native.runner import HarnessRunner
from apps.harness.plugin_setup import settle_setups
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.provider_turns.service import ProviderTurnService
from apps.harness.providers.base import ChatOptions, ProviderError
from apps.harness.providers.models_catalog import normalize_reasoning_effort
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.run_fence import RunOwnershipLostError
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.turn_setup import (
    TurnSetup,
    base_tools,
    close_mcp,
    connect_mcp,
    gate_callbacks,
    plugin_reloader,
    turn_scope,
)
from apps.harness.tools.base import ToolContext, ToolRegistry, ToolResult
from apps.harness.tools.skill import SkillCatalog, SkillTool
from apps.harness.tools.subagents import TaskArgs
from apps.plugins.services.runtime_snapshot import PreparedPluginRuntime
from apps.runners.services.workspace_plugin_runtime import WorkspacePluginRuntimeService
from common.database_outages import outlast_outage, outlast_outage_sync
from common.exceptions import AuthenticationError, NotFoundError
from common.generated import realtime_frontend as frontend_events

from .departure import RunDeparture, RunRecordings
from .state import AdmittedTurn, RunRegistry
from .timeline import (
    RunTimeline,
    tail_remainder,
)

log = structlog.get_logger(__name__)


async def _refresh_plugins(
    reloader: PluginReloader, tools: ToolRegistry
) -> PluginChange | None:
    """Apply mid-run plugin changes; offer the skill tool once skills exist."""
    change = await reloader.check()
    if change and reloader.catalog and "skill" not in tools:
        tools.register(SkillTool(reloader.catalog))
        change.tools.added_tools.append("skill")
    return change


EmitFn = Callable[[frontend_events.ServerEvent[Any], dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True)
class RunExecutionPorts:
    """Explicit collaborators for execution and finalization."""

    run_registry: RunRegistry
    accessor_factory: Callable[..., Any] | None
    cleanup_session_processes: Callable[..., Any]
    departure: RunDeparture
    engine_registry_for_run: Callable[..., Any]
    execute_external_run: Callable[..., Any]
    finalize_run: Callable[..., Any]
    finish_mcp_recordings: Callable[..., Any]
    last_assistant_step_tokens: Callable[..., Any]
    on_runner_event: Callable[..., Any]
    provider_factory: Callable[..., Any] | None
    provider_turn_revocation_message: Callable[..., Any]
    provider_turn_service: ProviderTurnService
    record_run_interruption: Callable[..., Any]
    resolve_run_model_limits: Callable[..., Any]
    run_subagent_tool: Callable[..., Any]
    runner_factory: Callable[..., Any] | None
    user_abort_requested: Callable[..., Any]
    interactions: InteractionService
    messages: type[HarnessMessageRepository]
    plugin_runtime: WorkspacePluginRuntimeService
    sessions: type[HarnessSessionRepository]
    timeline: RunTimeline
    agent_configs: Callable[..., Any]


#: Hidden harness agents run without plugins, MCP tools or skills.
_HIDDEN_AGENTS = frozenset({"title", "summary", "compaction"})


@dataclass
class _Models:
    """How the native loop resolves models for this run."""

    resolve: ModelResolver
    small_model: str = ""
    agent_configs: dict[str, dict[str, Any]] = field(
        default_factory=dict[str, dict[str, Any]]
    )


@dataclass(frozen=True)
class _Limits:
    """Context budget of the run's model and the previous turn's last step."""

    context_length: int
    max_output_tokens: int
    last_prompt_tokens: int
    last_completion_tokens: int
    last_total_tokens: int


@dataclass(frozen=True)
class _Workbench:
    """The run's tools, workspace access and plugin state."""

    tools: ToolRegistry
    accessor: WorkspaceAccessor | None
    computer_options: ComputerUseSettings
    skill_catalog: SkillCatalog | None = None


def _agent_defaults(
    session: HarnessSession, agent_configs: dict[str, dict[str, Any]]
) -> None:
    """Fill the session's model and effort from its agent config (in memory)."""
    agent_name = (session.agent_name or session.mode or "build").strip().lower()
    row = agent_configs.get(agent_name, {})
    inherit = bool(row.get("inherit_model"))
    agent_model = "" if inherit else str(row.get("model") or "").strip()
    agent_effort = (
        "" if inherit else normalize_reasoning_effort(str(row.get("effort") or ""))
    )
    model_default = session.model or agent_model
    if not model_default:
        raise ValueError("No model configured for harness run")
    session.model = model_default
    run_effort = normalize_reasoning_effort(agent_effort)
    if not (session.reasoning_effort or "").strip() and run_effort:
        session.reasoning_effort = run_effort


class _NativeRun:
    """State of one native loop run from setup to teardown."""

    def __init__(self, ports: RunExecutionPorts, turn: AdmittedTurn) -> None:
        self.ports = ports
        self.turn = turn
        self.session = turn["session"]
        self.assistant = turn["assistant"]
        self.organization_id = turn["organization_id"]
        self.key = str(self.session.id)
        self.agent_key = (self.session.agent_name or "").strip().lower()
        self.run_context = ports.run_registry.get_context(self.key)
        self.ownership: RunOwnership = self.run_context["ownership"]
        self.phase = "startup"
        self.pause = ports.run_registry.pause_gate(self.key)
        self.recordings = RunRecordings(self.run_context.get("recordings", []))
        self.mcp_runtime: McpRuntime | None = None
        self.plugin_reloader: PluginReloader | None = None
        #: The next worker continues the run.
        self.departed = False

    async def run(self) -> None:
        """Prepare models, tools and plugins, run the loop and store the answer.

        A run that paused is given to the next worker instead.
        """
        adopted = "resume" in self.turn
        if not await (
            self.ownership.still_owned() if adopted else self.ownership.start()
        ):
            raise RunOwnershipLostError
        if self.agent_key not in _HIDDEN_AGENTS:
            # Plugins whose setup is not ready join once it is.
            await settle_setups(
                self.ports.plugin_runtime,
                self.session.workspace_id,
                self.organization_id,
            )
        # Fail closed on missing plugin credentials before constructing provider
        # configuration or registering/calling any harness tools.
        mcp_snapshot = (
            await outlast_outage_sync(
                self.ports.plugin_runtime.prepare,
                self.session.workspace_id,
                self.organization_id,
            )
            if self.agent_key not in _HIDDEN_AGENTS
            else None
        )
        models = await self._models()
        model = self.session.model or "default"
        limits = await self._limits(model)
        bench = await self._workbench(mcp_snapshot)
        loop_runner = self._loop_runner(models.resolve, bench)
        opts = self._options(models, bench, limits)
        self.phase = "run"
        try:
            result = await loop_runner.run(
                self.turn["prompt"],
                self.session.agent_name or "build",
                model,
                self.session.mode,
                opts,
            )
        finally:
            await self.ports.timeline.settle_stream(self.session)
        if result.finish_reason == HANDOVER_FINISH:
            await self._leave(result)
            return
        for path in await self.recordings.finish():
            result.output = append_video_to_output(result.output or "", path)
        if self.ports.user_abort_requested(self.session):
            raise asyncio.CancelledError()
        await self._store(result)

    async def _leave(self, result: RunResult) -> None:
        """Give the paused run away; its servers close in the task that opened them."""
        if result.handover is None:
            raise RuntimeError("A paused engine returned no state")
        await self._close_mcp(self.recordings.finish)
        await self.ports.departure.leave(
            self.turn, "native", result.handover, self.recordings.paths
        )
        self.departed = True

    async def _models(self) -> _Models:
        """Resolve models with the injected provider or the frozen accounts."""
        if self.ports.provider_factory is not None:
            return _Models(
                StaticModelResolver(
                    self.ports.provider_factory(self.organization_id)
                ).resolve
            )
        config_service = ProviderConfigService()
        try:
            config = await outlast_outage_sync(
                config_service.get_config, self.organization_id
            )
        except NotFoundError:
            config = None
        self.run_context = self.ports.run_registry.get_context(self.key)
        turn_id = self.run_context.get("provider_turn_id")
        turns = self.ports.provider_turn_service

        def register_used(account_id: str) -> None:
            if turn_id:
                turns.register_use(turn_id, account_id)

        user_id = self.run_context.get("initiated_by_id")
        if user_id is None:
            # Provider accounts are personal: a run always has its initiator.
            raise AuthenticationError("Active organization membership required")
        resolver = await outlast_outage_sync(
            partial(
                config_service.build_resolver,
                self.organization_id,
                user_id=user_id,
                account_ids=dict(self.run_context.get("account_ids") or {}),
                on_account_used=register_used if turn_id else None,
            )
        )
        await outlast_outage_sync(resolver.prepare_adapters)
        agent_configs = await outlast_outage_sync(
            self.ports.agent_configs, self.organization_id
        )
        if "resume" not in self.turn:
            _agent_defaults(self.session, agent_configs)
        return _Models(
            resolver.resolve,
            ((config.small_model if config else "") or "").strip(),
            agent_configs,
        )

    async def _workbench(
        self, mcp_snapshot: PreparedPluginRuntime | None
    ) -> _Workbench:
        """Open workspace access and the tool registry, with MCP when allowed."""
        accessor = None
        if self.ports.accessor_factory is not None:
            accessor = await self.ports.accessor_factory(str(self.session.workspace_id))
        tools, computer_options = await base_tools(
            accessor, self.organization_id, self.session.workspace_id
        )
        if accessor is None or mcp_snapshot is None:
            # Hidden agents (no plugin snapshot) and runs without workspace
            # access get no MCP tools.
            return _Workbench(tools, accessor, computer_options)
        # MCP plugin runtime: snapshot + connections are prepared BEFORE the
        # runner is constructed so any injected runner_factory sees the same
        # fully-registered ToolRegistry (an injected factory may snapshot/copy
        # instead of holding the live reference).
        # Resolved at call time: tests replace the module's runtime class.
        mcp_runtime = mcp_runtime_module.McpRuntime()
        self.mcp_runtime = self.recordings.runtime = mcp_runtime
        # What the agent does on the display ends with its servers.
        self.pause.anchor(lambda: mcp_runtime.holds_desktop)
        setup = TurnSetup(
            self.turn,
            self.agent_key,
            computer_options,
            self.ports.plugin_runtime,
            user_id=self.run_context.get("initiated_by_id"),
        )
        accessor = await connect_mcp(mcp_runtime, setup, accessor, tools, mcp_snapshot)
        skill_catalog = SkillCatalog(mcp_snapshot.snapshot.skill_entries)
        reloader = plugin_reloader(setup, mcp_runtime, tools, accessor, skill_catalog)
        self.plugin_reloader = reloader
        await reloader.prime()
        if skill_catalog and "skill" not in tools:
            tools.register(SkillTool(skill_catalog))
        return _Workbench(tools, accessor, computer_options, skill_catalog)

    def _loop_runner(self, resolve: ModelResolver, bench: _Workbench) -> HarnessRunner:
        def emit(event: dict[str, Any]) -> Awaitable[None]:
            return self.ports.on_runner_event(self.session, self.assistant, event)

        if self.ports.runner_factory is not None:
            return self.ports.runner_factory(
                models=ModelBinding(resolve),
                tools=bench.tools,
                accessor=bench.accessor,
                emit=emit,
            )
        effort = (self.session.reasoning_effort or "").strip() or None
        return self.ports.engine_registry_for_run().create(
            "native",
            model_resolver=resolve,
            tools=bench.tools,
            accessor=bench.accessor,
            emit=emit,
            chat_options=ChatOptions(reasoning_effort=effort),
        )

    async def _limits(self, model: str) -> _Limits:
        """Read the model's context limits and the previous turn's last step."""
        context_length, max_output_tokens = await outlast_outage_sync(
            self.ports.resolve_run_model_limits,
            self.organization_id,
            model,
            self.run_context.get("initiated_by_id"),
            dict(self.run_context.get("account_ids") or {}),
        )
        last_step = await outlast_outage_sync(
            self.ports.last_assistant_step_tokens, self.session.id, self.assistant.id
        )
        return _Limits(context_length, max_output_tokens, *last_step)

    def _options(
        self, models: _Models, bench: _Workbench, limits: _Limits
    ) -> RunOptions:
        """Build the loop options: limits, history, skills, gates and subagents."""
        context = self.ports.run_registry.get_context(self.key)
        session = self.session
        gates = gate_callbacks(
            self.ports.interactions, session, self.assistant, self.pause
        )
        reloader = self.plugin_reloader
        agent_configs = dict(models.agent_configs)

        async def run_subagent(
            args: TaskArgs, ctx: ToolContext, subtask_id: str
        ) -> ToolResult:
            return await self.ports.run_subagent_tool(
                parent=session,
                args=args,
                ctx=ctx,
                subtask_id=subtask_id,
                organization_id=self.organization_id,
                agent_configs=agent_configs,
            )

        return RunOptions(
            **turn_scope(self.turn, self.agent_key, bench.computer_options),
            small_model=models.small_model,
            current_user_message_id=str(context.get("user_message_id", "")),
            # Selected skills come with the prompt; plugin skills are listed
            # and loaded on demand with the skill tool.
            message_skills=context["message_skills"],
            skill_catalog=bench.skill_catalog,
            refresh_plugins=(
                partial(_refresh_plugins, reloader, bench.tools)
                if reloader is not None
                else None
            ),
            steering=context.get("steering"),
            context_length=limits.context_length,
            max_output_tokens=limits.max_output_tokens,
            last_step_prompt_tokens=limits.last_prompt_tokens,
            last_step_completion_tokens=limits.last_completion_tokens,
            last_step_total_tokens=limits.last_total_tokens,
            on_permission=gates.on_permission,
            on_question=gates.on_question,
            run_subagent=run_subagent,
            pause=self.pause,
            resume=self.turn.get("resume"),
        )

    async def _store(self, result: RunResult) -> None:
        """Persist the answer's new tail, the session usage and completion.

        Text deltas were already appended to the assistant message
        incrementally (see RunTimeline.record); only genuinely new tail content
        still needs persisting. The runner's final ``output`` is the full
        assembled answer, so diff it against what is already stored instead of
        appending blindly (content drifts when a rerun/continuation re-emits a
        prefix). A remainder also gets its own text part so message content and
        parts never drift apart.
        """
        session, assistant = self.session, self.assistant
        await outlast_outage_sync(self.ports.messages.refresh, assistant)
        remainder = tail_remainder(assistant.content or "", result.output or "")
        if remainder:
            await outlast_outage_sync(
                self.ports.messages.append_content, assistant, remainder
            )
            await self.ports.timeline.append_tail_text(session, assistant, remainder)
        # Message usage is accumulated per step_finish so abort still keeps
        # completed steps. Session usage is applied once here.
        await outlast_outage_sync(
            partial(
                self.ports.sessions.add_usage,
                session,
                prompt_tokens=result.usage.prompt_tokens,
                completion_tokens=result.usage.completion_tokens,
                total_tokens=result.usage.total_tokens,
                cost=result.cost,
            )
        )
        await outlast_outage_sync(
            partial(
                self.ports.messages.complete, assistant, finish=result.finish_reason
            )
        )
        await outlast_outage(
            partial(self.ports.timeline.settle_open_stream_parts, assistant)
        )

    async def record_cancelled(self) -> None:
        """Record a stop: a revoked provider account, else a user interruption."""
        if self.ownership.lost:
            return
        revocation = await self.ports.provider_turn_revocation_message(self.session)
        if not revocation:
            await self.ports.record_run_interruption(
                self.session, self.assistant, phase=self.phase
            )
            return
        self.run_context["provider_revocation_message"] = revocation
        await self._fail_answer(revocation, finish="aborted")

    async def record_failure(self, exc: Exception) -> str:
        """Persist the failure on the answer; return the revocation, if any."""
        # SDK cancellation is level-triggered until its scopes are closed.
        revocation = await self.ports.provider_turn_revocation_message(self.session)
        await self._fail_answer(
            revocation or str(exc), finish="aborted" if revocation else "error"
        )
        return revocation

    async def _fail_answer(self, error: str, *, finish: str) -> None:
        with anyio.CancelScope(shield=True):
            await sync_to_async(self.ports.messages.complete)(
                self.assistant, finish=finish, error=error
            )
            await self.ports.timeline.fail_open_parts(
                self.assistant, state="error", output=error, session=self.session
            )

    async def teardown(self) -> None:
        """Close MCP scopes (LIFO), stop session processes, then finalize.

        MCP scopes belong to this task and must close here. Even a
        cancellation during teardown must reach status finalization. The
        session's processes belong to whoever owns the run.
        """
        if self.departed:
            self.ports.departure.let_go(self.session)
            return
        self.ports.run_registry.ensure(self.key).begin_finalization()
        try:
            try:
                await self._close_mcp(
                    partial(
                        self.ports.finish_mcp_recordings,
                        self.recordings,
                        self.session,
                        self.assistant,
                    )
                )
            finally:
                if await self.ownership.still_owned():
                    await self.ports.cleanup_session_processes(
                        workspace_id=str(self.session.workspace_id),
                        session_id=self.key,
                        reason="run_finished",
                    )
        finally:
            await self.ports.finalize_run(self.session, self.assistant)

    async def _close_mcp(self, keep: Callable[[], Awaitable[object]]) -> None:
        """Close the run's servers after *keep* saved their recordings."""
        await close_mcp(self.mcp_runtime, self.plugin_reloader, keep, self.key)
        self.mcp_runtime = self.recordings.runtime = self.plugin_reloader = None


class RunExecution:
    """Execute a turn using injected runtime, interaction and persistence ports."""

    def __init__(self, ports: RunExecutionPorts) -> None:
        self.ports = ports

    async def execute(self, **turn: Unpack[AdmittedTurn]) -> None:
        """Run the loop, persist events, and finalize the assistant message."""
        session = turn["session"]
        key = str(session.id)
        self.ports.run_registry.ensure(key).execution_started = True
        engine_id = (getattr(session, "harness_id", "native") or "native").strip()
        if engine_id != "native":
            await self.ports.execute_external_run(engine_id=engine_id, **turn)
            return
        run = _NativeRun(self.ports, turn)
        try:
            await self._run_recorded(run, key)
        except RunOwnershipLostError:
            log.warning("harness_run_ownership_lost", session_id=key)
        finally:
            await run.teardown()

    @staticmethod
    async def _run_recorded(run: _NativeRun, key: str) -> None:
        """Run the loop; a stop or failure becomes the answer."""
        try:
            await run.run()
        except asyncio.CancelledError:
            await outlast_outage(run.record_cancelled)
            raise
        except RunOwnershipLostError:
            raise
        except Exception as exc:
            # Run boundary: the failure is the answer; operators see unexpected
            # ones with a traceback, provider refusals without one.
            revoked = bool(await outlast_outage(partial(run.record_failure, exc)))
            if not revoked and isinstance(exc, ProviderError):
                # Expected: blocked endpoint, rejected key, provider outage.
                log.warning(
                    "harness_run_provider_failed",
                    session_id=key,
                    error_type=type(exc).__name__,
                    provider=exc.provider,
                    status_code=getattr(exc, "status_code", None),
                )
            elif not revoked:
                log.exception("harness_run_failed", session_id=key, secret_safe=True)
