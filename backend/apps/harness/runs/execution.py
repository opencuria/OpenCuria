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

from apps.harness import tools as harness_tools
from apps.harness.access.base import WorkspaceAccessor
from apps.harness.access.guest import guest_of
from apps.harness.agent_settings.service import (
    ComputerUseConfigService,
    ComputerUseSettings,
    ProviderConfigService,
)
from apps.harness.computer_use.recordings import append_video_to_output
from apps.harness.contracts.engine import RunOptions, RunResult
from apps.harness.interactions.service import InteractionService
from apps.harness.mcp_client import runtime as mcp_runtime_module
from apps.harness.mcp_client.reload import PluginChange, PluginReloader
from apps.harness.mcp_client.runtime import McpRuntime
from apps.harness.models.sessions import HarnessSession
from apps.harness.native.runner import HarnessRunner, ModelResolver
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.provider_turns.service import ProviderTurnService
from apps.harness.providers.base import ChatOptions, ProviderError
from apps.harness.providers.models_catalog import normalize_reasoning_effort
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.tools.base import ToolRegistry
from apps.harness.tools.skill import SkillCatalog, SkillTool
from apps.plugins.services.runtime_snapshot import PreparedPluginRuntime
from apps.runners.services.workspace_plugin_runtime import WorkspacePluginRuntimeService
from common.exceptions import AuthenticationError, NotFoundError
from common.generated import realtime_frontend as frontend_events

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
    agent_configs: dict[str, dict[str, Any]] = field(default_factory=dict)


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
        self.phase = "startup"
        self.mcp_runtime: McpRuntime | None = None
        self.plugin_reloader: PluginReloader | None = None

    async def run(self) -> None:
        """Prepare models, tools and plugins, run the loop and store the answer."""
        # Fail closed on missing plugin credentials before constructing provider
        # configuration or registering/calling any harness tools.
        mcp_snapshot = (
            await sync_to_async(self.ports.plugin_runtime.prepare)(
                self.session.workspace_id, self.organization_id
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
        result = await loop_runner.run(
            self.turn["prompt"],
            self.session.agent_name or "build",
            model,
            self.session.mode,
            opts,
        )
        if self.mcp_runtime is not None:
            for path in await self.mcp_runtime.finish():
                result.output = append_video_to_output(result.output or "", path)
        if self.ports.user_abort_requested(self.session):
            raise asyncio.CancelledError()
        await self._store(result)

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
            config = await sync_to_async(config_service.get_config)(
                self.organization_id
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
        resolver = await sync_to_async(config_service.build_resolver)(
            self.organization_id,
            user_id=user_id,
            account_ids=dict(self.run_context.get("account_ids") or {}),
            on_account_used=register_used if turn_id else None,
        )
        await sync_to_async(resolver.prepare_adapters)()
        agent_configs = await sync_to_async(self.ports.agent_configs)(
            self.organization_id
        )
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
        # Resolved at call time: tests extend the module's default registry.
        tools = harness_tools.default_tool_registry(guest_of(accessor))
        computer_options = await sync_to_async(
            ComputerUseConfigService().get_or_default
        )(self.organization_id)
        if accessor is None or mcp_snapshot is None:
            # Hidden agents (no plugin snapshot) and runs without workspace
            # access get no MCP tools.
            return _Workbench(tools, accessor, computer_options)
        # MCP plugin runtime: snapshot + connections are prepared BEFORE the
        # runner is constructed so any injected runner_factory sees the same
        # fully-registered ToolRegistry (an injected factory may snapshot/copy
        # instead of holding the live reference). Prepare ran in the sync ORM
        # context exactly once (no second ORM/decrypt round in setup).
        # Resolved at call time: tests replace the module's runtime class.
        mcp_runtime = mcp_runtime_module.McpRuntime()
        self.mcp_runtime = mcp_runtime
        await mcp_runtime.setup(
            accessor=accessor,
            core_tool_names=tools.names(),
            prepared=mcp_snapshot,
            owner_id=str(self.assistant.id),
            session_id=self.key,
            turn_id=str(self.assistant.id),
            runtime_options=dict(computer_options),
            mode=self.session.mode,
        )
        mcp_runtime.register_tools(tools)
        accessor = await mcp_runtime.execution_accessor(accessor)
        if self.agent_key == "computeruse":
            mcp_runtime.require_computer_use()
        if mcp_runtime.skipped:
            log.warning(
                "mcp_discovery_health", session_id=self.key, skipped=mcp_runtime.skipped
            )
        skill_catalog = SkillCatalog(mcp_snapshot.snapshot.skill_entries)
        reloader = PluginReloader(
            fingerprint=partial(
                self.ports.plugin_runtime.fingerprint, self.session.workspace_id
            ),
            prepare=partial(
                self.ports.plugin_runtime.prepare,
                self.session.workspace_id,
                self.organization_id,
            ),
            runtime=mcp_runtime,
            registry=tools,
            accessor=accessor,
            catalog=skill_catalog,
            session_id=self.key,
            turn_id=str(self.assistant.id),
            runtime_options=dict(computer_options),
        )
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
                model_resolver=resolve,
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
        context_length, max_output_tokens = await sync_to_async(
            self.ports.resolve_run_model_limits
        )(
            self.organization_id,
            model,
            self.run_context.get("initiated_by_id"),
            dict(self.run_context.get("account_ids") or {}),
        )
        last_step = await sync_to_async(self.ports.last_assistant_step_tokens)(
            self.session.id, self.assistant.id
        )
        return _Limits(context_length, max_output_tokens, *last_step)

    def _options(
        self, models: _Models, bench: _Workbench, limits: _Limits
    ) -> RunOptions:
        """Build the loop options: limits, history, skills, gates and subagents."""
        context = self.ports.run_registry.get_context(self.key)
        session, assistant = self.session, self.assistant
        interactions = self.ports.interactions
        reloader = self.plugin_reloader
        agent_configs = dict(models.agent_configs)
        return RunOptions(
            max_steps=bench.computer_options["max_steps"]
            if self.agent_key == "computeruse"
            else None,
            depth=self.turn["depth"],
            max_depth=self.turn["max_depth"],
            history=self.turn["history"],
            session_id=self.key,
            workspace_id=str(session.workspace_id),
            organization_id=str(self.organization_id),
            small_model=models.small_model,
            current_user_message_id=str(context.get("user_message_id", "")),
            # Selected skills apply in full; plugin skills are listed and
            # loaded on demand with the skill tool.
            skills=list(context.get("skill_bodies", [])),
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
            on_permission=lambda **kw: interactions.request_permission(
                session, assistant, **kw
            ),
            on_question=lambda **kw: interactions.ask_question(
                session, assistant, **kw
            ),
            run_subagent=lambda args, ctx, subtask_id: self.ports.run_subagent_tool(
                parent=session,
                args=args,
                ctx=ctx,
                subtask_id=subtask_id,
                organization_id=self.organization_id,
                agent_configs=agent_configs,
            ),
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
        await sync_to_async(self.ports.messages.refresh, thread_sensitive=True)(
            assistant
        )
        remainder = tail_remainder(assistant.content or "", result.output or "")
        if remainder:
            await sync_to_async(self.ports.messages.append_content)(
                assistant, remainder
            )
            await self.ports.timeline.append_tail_text(session, assistant, remainder)
        # Message usage is accumulated per step_finish so abort still keeps
        # completed steps. Session usage is applied once here.
        await sync_to_async(self.ports.sessions.add_usage)(
            session,
            prompt_tokens=result.usage.prompt_tokens,
            completion_tokens=result.usage.completion_tokens,
            total_tokens=result.usage.total_tokens,
            cost=result.cost,
        )
        await sync_to_async(self.ports.messages.complete)(
            assistant, finish=result.finish_reason
        )
        await self.ports.timeline.settle_open_stream_parts(assistant)

    async def record_cancelled(self) -> None:
        """Record a stop: a revoked provider account, else a user interruption."""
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
        cancellation during teardown must reach status finalization.
        """
        self.ports.run_registry.ensure(self.key).begin_finalization()
        try:
            try:
                await self._close_mcp()
            finally:
                await self.ports.cleanup_session_processes(
                    workspace_id=str(self.session.workspace_id),
                    session_id=self.key,
                    reason="run_finished",
                )
        finally:
            await self.ports.finalize_run(self.session, self.assistant)

    async def _close_mcp(self) -> None:
        if self.mcp_runtime is None:
            return
        try:
            try:
                await self.ports.finish_mcp_recordings(
                    self.mcp_runtime, self.session, self.assistant
                )
            finally:
                if self.plugin_reloader is not None:
                    await self.plugin_reloader.aclose()
                await self.mcp_runtime.aclose()
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
            log.warning("mcp_runtime_close_interrupted", session_id=self.key)
        except Exception:  # pragma: no cover -- best effort
            log.exception("mcp_runtime_close_failed", session_id=self.key)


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
            await run.run()
        except asyncio.CancelledError:
            await run.record_cancelled()
            raise
        except Exception as exc:
            # Run boundary: the failure is the answer; operators see unexpected
            # ones with a traceback, provider refusals without one.
            revoked = bool(await run.record_failure(exc))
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
                log.exception("harness_run_failed", session_id=key)
        finally:
            await run.teardown()
