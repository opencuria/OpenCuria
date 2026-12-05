"""External engine execution with explicit runtime and lifecycle ports."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any, Unpack

import structlog
from asgiref.sync import sync_to_async

from apps.harness import tools as harness_tools
from apps.harness.access.base import WorkspaceAccessor
from apps.harness.access.guest import guest_of
from apps.harness.agent_settings.service import (
    ComputerUseConfigService,
    ComputerUseSettings,
)
from apps.harness.computer_use.recordings import append_video_to_output
from apps.harness.contracts.engine import HarnessEngine, RunOptions, RunResult
from apps.harness.engines.claude.runtime_state import CLI_TOTAL_COST_KEY
from apps.harness.engines.codex.catalog import codex_provider
from apps.harness.engines.external_runtime import (
    ExternalRuntime,
    prepare_external_runtime,
)
from apps.harness.engines.runs import RunOwnership
from apps.harness.interactions.service import InteractionService
from apps.harness.mcp_client import runtime as mcp_runtime_module
from apps.harness.mcp_client.reload import PluginReloader
from apps.harness.mcp_client.runtime import McpRuntime
from apps.harness.models.engine_runs import HarnessRunStatus
from apps.harness.models.sessions import HarnessSessionStatus
from apps.harness.permissions.service import PermissionService
from apps.harness.providers.base import Usage
from apps.harness.repositories.engine_transcripts import (
    ExternalBinding,
    HarnessEngineRepository,
    TurnOutcome,
)
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.runs.state import AdmittedTurn
from apps.harness.runs.timeline import tail_remainder
from apps.harness.tools.base import ToolRegistry
from apps.plugins.services.runtime_snapshot import PreparedPluginRuntime
from apps.plugins.services.skills import PluginSkillService
from apps.runners.services.workspace_plugin_runtime import WorkspacePluginRuntimeService
from common.exceptions import ConflictError

log = structlog.get_logger("apps.harness.services")


def _cli_total_cost_update(result: RunResult) -> dict[str, float] | None:
    """Return the cumulative CLI cost to persist as the next run's baseline."""
    metadata = getattr(result, "metadata", None)
    value = metadata.get(CLI_TOTAL_COST_KEY) if isinstance(metadata, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return {CLI_TOTAL_COST_KEY: float(value)}


@dataclass(frozen=True)
class ExternalExecutionPorts:
    """Runtime dependencies; no access to orchestrator internals."""

    begin_finalization: Callable[..., Any]
    accessor_factory: Callable[..., Any] | None
    cancel_owned_task: Callable[..., Any]
    cleanup_session_processes: Callable[..., Any]
    drop_run_tracking: Callable[..., Any]
    engine_registry_for_run: Callable[..., Any]
    finalize_external_children: Callable[..., Any]
    finalize_owned_claude_error: Callable[..., Any]
    finalize_run: Callable[..., Any]
    finish_mcp_recordings: Callable[..., Any]
    on_external_child_event: Callable[..., Any]
    on_external_root_event: Callable[..., Any]
    provider_turn_revocation_message: Callable[..., Any]
    run_subagent_tool: Callable[..., Any]
    user_abort_requested: Callable[..., Any]
    interactions: InteractionService
    messages: type[HarnessMessageRepository]
    permissions: PermissionService
    plugin_runtime: WorkspacePluginRuntimeService
    register_provider_use: Callable[..., Any]
    resolve_engine_auth: Callable[..., Any]


#: Secret-free SDK result fields an assistant turn may keep.
_ALLOWED_METADATA = (
    "harness_id",
    "external_session_id",
    "cli_version",
    "sdk_version",
    "model",
    "reasoning_effort",
    "context_sources",
    "context_truncated",
)
_HIDDEN_AGENTS = frozenset({"title", "summary", "compaction"})


async def execute_external_run(
    ports: ExternalExecutionPorts,
    *,
    context: dict[str, Any],
    engine_id: str,
    **turn: Unpack[AdmittedTurn],
) -> None:
    """Run an external engine under durable ownership and common persistence."""
    run = _ExternalRun(ports, context, engine_id, turn)
    try:
        await run.run_recorded()
    except _RedactedRunError as failure:
        log.warning(
            "external_harness_run_failed",
            engine_id=engine_id,
            session_id=run.key,
            error=failure.safe_error,
        )
    finally:
        await run.teardown()


class _RedactedRunError(Exception):
    """An engine failure already recorded on the turn, with redacted text only.

    Engine errors can carry credentials: log only ``safe_error``, never this
    exception with ``exc_info`` (its cause is the unredacted original).
    """

    def __init__(self, safe_error: str) -> None:
        super().__init__(safe_error)
        self.safe_error = safe_error


class _ExternalRun:
    """State of one external engine run from ownership claim to finalization."""

    def __init__(
        self,
        ports: ExternalExecutionPorts,
        context: dict[str, Any],
        engine_id: str,
        turn: AdmittedTurn,
    ) -> None:
        self.ports = ports
        self.context = context
        self.engine_id = engine_id
        self.turn = turn
        self.session = turn["session"]
        self.assistant = turn["assistant"]
        self.organization_id = turn["organization_id"]
        self.label = "Codex" if engine_id == "codex" else "Claude"
        self.key = str(self.session.id)
        self.ownership: RunOwnership | None = context.get("ownership")
        self.mcp_runtime: McpRuntime | None = None
        self.plugin_reloader: PluginReloader | None = None
        self.runtime: ExternalRuntime | None = None
        self.status: str = HarnessRunStatus.ERROR.value
        self.safe_error = ""
        #: The error a fenced shell shows when the turn cannot be finalized.
        self.public_error = ""
        self.public_recovery_error = ""
        self.cleanup_confirmed = True
        self.result: RunResult | None = None
        self.allowed_metadata: dict[str, Any] = {}
        self.remainder = ""

    async def run_recorded(self) -> None:
        """Run, recording a stop or failure on the turn before it propagates."""
        try:
            await self.run()
        except asyncio.CancelledError:
            await self.record_cancelled()
            raise
        except Exception as exc:
            await self.record_failure(exc)
            raise _RedactedRunError(self.safe_error) from exc

    def _owner(self) -> RunOwnership:
        if self.ownership is None:
            raise ConflictError(f"{self.label} run ownership was not initialized")
        return self.ownership

    async def ensure_current(self) -> None:
        """Raise once this worker no longer owns the run's writes."""
        ownership = self._owner()
        check = (
            ownership.is_owner_for_finalization
            if self.engine_id == "codex" and self.context.get("engine_closing")
            else ownership.is_current_owner
        )
        if not await check():
            raise ConflictError(f"{self.label} run ownership was superseded")

    async def run(self) -> None:
        """Claim ownership, prepare tools and runtime, run the engine."""
        if self.ownership is None:
            raise RuntimeError(f"{self.label} run ownership was not initialized")
        ownership = self.ownership
        if not await ownership.start():
            raise ConflictError(f"{self.label} run ownership was superseded")
        ownership.start_heartbeat(
            on_lost=lambda: self.ports.cancel_owned_task(self.key)
        )
        self.context["cleanup_confirmed"] = True
        await self.ensure_current()
        if self.ports.accessor_factory is None:
            raise RuntimeError(f"{self.label} engine requires a workspace accessor")
        accessor = await self.ports.accessor_factory(str(self.session.workspace_id))
        # The same credential snapshot is fail-closed for native and SDK tools.
        mcp_snapshot = await sync_to_async(self.ports.plugin_runtime.prepare)(
            self.session.workspace_id, self.organization_id
        )
        # Resolved at call time: tests extend the module's default registry.
        tools = harness_tools.default_tool_registry(guest_of(accessor))
        computer_options = await sync_to_async(
            ComputerUseConfigService().get_or_default
        )(self.organization_id)
        if (self.session.agent_name or "").lower() not in _HIDDEN_AGENTS:
            accessor = await self._setup_mcp(
                accessor, tools, mcp_snapshot, computer_options
            )
        runtime = await prepare_external_runtime(
            register_provider_use=self.ports.register_provider_use,
            resolve_engine_auth=self.ports.resolve_engine_auth,
            engine_id=self.engine_id,
            session=self.session,
            organization_id=self.organization_id,
            context=self.context,
            ownership=ownership,
            ensure_current=self.ensure_current,
        )
        self.runtime = runtime
        options = self._run_options(mcp_snapshot, computer_options)
        engine = self._engine(tools, accessor, runtime)
        await self.ensure_current()
        result = await self._run_engine(engine, runtime, options)
        if self.mcp_runtime is not None:
            for path in await self.mcp_runtime.finish():
                result.output = append_video_to_output(result.output or "", path)
        self.result = result
        await self._settle_result(result)

    async def _setup_mcp(
        self,
        accessor: WorkspaceAccessor,
        tools: ToolRegistry,
        mcp_snapshot: PreparedPluginRuntime,
        computer_options: ComputerUseSettings,
    ) -> WorkspaceAccessor:
        """Connect plugin MCP servers; Claude also reloads plugins mid-run."""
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
        if self.session.agent_name == "computeruse":
            mcp_runtime.require_computer_use()
        if mcp_runtime.skipped:
            log.warning(
                "mcp_discovery_health", session_id=self.key, skipped=mcp_runtime.skipped
            )
        if self.engine_id == "claude":
            # Codex threads keep the dynamic tools they started with.
            self.plugin_reloader = PluginReloader(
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
                session_id=self.key,
                turn_id=str(self.assistant.id),
                runtime_options=dict(computer_options),
            )
            await self.plugin_reloader.prime()
        return accessor

    def _effort(self) -> str:
        return self.session.reasoning_effort or (
            "" if self.engine_id == "codex" else "high"
        )

    def _run_options(
        self,
        mcp_snapshot: PreparedPluginRuntime,
        computer_options: ComputerUseSettings,
    ) -> RunOptions:
        session, assistant, ports = self.session, self.assistant, self.ports
        reloader = self.plugin_reloader
        options = RunOptions(
            max_steps=computer_options["max_steps"]
            if session.agent_name == "computeruse"
            else None,
            depth=self.turn["depth"],
            max_depth=self.turn["max_depth"],
            history=self.turn["history"],
            session_id=self.key,
            workspace_id=str(session.workspace_id),
            organization_id=str(self.organization_id),
            current_user_message_id=str(self.context.get("user_message_id", "")),
            skills=PluginSkillService.merge_bodies(
                self.context.get("skill_bodies", []),
                mcp_snapshot.snapshot.plugin_skills,
            ),
            on_permission=lambda **kw: ports.interactions.request_permission(
                session, assistant, **kw
            ),
            on_question=lambda **kw: ports.interactions.ask_question(
                session, assistant, **kw
            ),
            steering=self.context.get("steering"),
            refresh_plugins=reloader.check if reloader is not None else None,
            run_subagent=lambda args, ctx, subtask_id: ports.run_subagent_tool(
                parent=session,
                args=args,
                ctx=ctx,
                subtask_id=subtask_id,
                organization_id=self.organization_id,
            ),
        )
        options.authorize_file_read = lambda path: (
            ports.interactions.authorize_file_read(session, assistant, path)
        )
        options.reasoning_effort = self._effort()
        return options

    def _engine(
        self, tools: ToolRegistry, accessor: WorkspaceAccessor, runtime: ExternalRuntime
    ) -> HarnessEngine:
        return self.ports.engine_registry_for_run().create(
            self.engine_id,
            tools=tools,
            accessor=accessor,
            emit=self._emit,
            **runtime.engine_options,
            external_session_id=self.session.external_session_id or "",
            engine_state=dict(self.session.engine_state or {}),
            session_store=runtime.session_store,
            on_binding=self._on_binding,
            on_child_event=self._on_child_event,
            on_owner=self._on_owner,
            evaluator=self.ports.permissions.evaluator,
            effort=self._effort(),
        )

    async def _run_engine(
        self, engine: HarnessEngine, runtime: ExternalRuntime, options: RunOptions
    ) -> RunResult:
        """Run the engine; a failure under revocation counts as a stop."""
        session = self.session
        try:
            return await engine.run(
                self.turn["prompt"],
                session.agent_name or session.mode or "build",
                session.model or runtime.default_model,
                session.mode or "build",
                options,
            )
        except Exception:
            revocation = await self.ports.provider_turn_revocation_message(session)
            if revocation:
                self.context["provider_revocation_message"] = revocation
                raise asyncio.CancelledError() from None
            raise

    async def _settle_result(self, result: RunResult) -> None:
        """Record the answer's new tail, metadata, run status and error text."""
        await sync_to_async(self.ports.messages.refresh, thread_sensitive=True)(
            self.assistant
        )
        self.remainder = tail_remainder(
            self.assistant.content or "", result.output or ""
        )
        metadata = dict(getattr(result, "metadata", {}) or {})
        # Persist only bounded, explicitly secret-free SDK result fields.
        self.allowed_metadata = {
            name: metadata[name] for name in _ALLOWED_METADATA if name in metadata
        }
        self.status = (
            HarnessRunStatus.INTERRUPTED.value
            if result.finish_reason == "aborted"
            else HarnessRunStatus.COMPLETED.value
        )
        revocation = await self.ports.provider_turn_revocation_message(self.session)
        if revocation:
            self.status = HarnessRunStatus.INTERRUPTED.value
            self.context["provider_revocation_message"] = revocation
        if self.context.get("provider_revocation_message"):
            self.safe_error = str(self.context["provider_revocation_message"])
        elif self.status == HarnessRunStatus.INTERRUPTED.value:
            self.safe_error = (
                "aborted by user"
                if self.ports.user_abort_requested(self.session)
                else f"{self.label} run was aborted"
            )

    async def _on_owner(self, owner: dict[str, str], owner_phase: str) -> None:
        handler = {
            "reserved": self._owner_reserved,
            "closing": self._owner_closing,
            "released": self._owner_released,
        }.get(owner_phase)
        if handler is not None:
            await handler(owner)

    async def _owner_reserved(self, owner: dict[str, str]) -> None:
        self._unconfirm_cleanup()
        if not await self._owner().bind_runner_lease(
            str(owner.get("lease_id", "")), str(owner.get("epoch", ""))
        ):
            raise ConflictError(f"{self.label} runner lease ownership was superseded")
        await self.ensure_current()

    async def _owner_closing(self, _owner: dict[str, str]) -> None:
        ownership = self._owner()
        if self.engine_id == "codex":
            # Checkpoint persistence follows runner-confirmed shutdown.
            # Preserve this owner's finalization authority, not tool use.
            await ownership.stop_heartbeat()
            self.context["engine_closing"] = True
        self._unconfirm_cleanup()
        if not await ownership.begin_close():
            raise ConflictError(f"{self.label} runner lease ownership was superseded")
        if self.engine_id == "codex" and (
            await self.ports.provider_turn_revocation_message(self.session)
        ):
            raise ConflictError("Codex checkpoint authorization was revoked")

    async def _owner_released(self, _owner: dict[str, str]) -> None:
        self.cleanup_confirmed = True
        self.context["cleanup_confirmed"] = True

    def _unconfirm_cleanup(self) -> None:
        self.cleanup_confirmed = False
        self.context["cleanup_confirmed"] = False

    async def _on_binding(self, external_id: str, metadata: dict[str, Any]) -> None:
        if (
            self.engine_id == "codex"
            and metadata.get("codex_dirty") is False
            and (await self.ports.provider_turn_revocation_message(self.session))
        ):
            raise ConflictError("Codex checkpoint authorization was revoked")
        ownership = self._owner()
        bound = await sync_to_async(
            HarnessEngineRepository.bind_external_session_if_owner,
            thread_sensitive=True,
        )(
            ownership.run_id,
            ownership.owner_token,
            self.session.id,
            ExternalBinding(external_id, dict(metadata or {})),
            codex_provider=codex_provider,
        )
        if not bound:
            raise ConflictError(
                f"{self.label} session binding ownership was superseded"
            )
        if external_id:
            self.session.external_session_id = external_id
        self.session.engine_state = {
            **(self.session.engine_state or {}),
            **(metadata or {}),
        }

    async def _emit(self, event: dict[str, Any]) -> None:
        await self.ensure_current()
        await self.ports.on_external_root_event(self.session, self.assistant, event)

    async def _on_child_event(self, parent_call_id: str, event: dict[str, Any]) -> None:
        await self.ensure_current()
        await self.ports.on_external_child_event(self.key, parent_call_id, event)

    async def _keep_pending_answer(self) -> bool:
        """Remember the streamed answer while this worker may still finalize.

        Without finalization authority the cleanup proof is lost instead.
        """
        if (
            self.ownership is None
            or not await self.ownership.is_owner_for_finalization()
        ):
            self.cleanup_confirmed = False
            return False
        await sync_to_async(self.ports.messages.refresh, thread_sensitive=True)(
            self.assistant
        )
        self.context["pending_assistant_content"] = self.assistant.content or ""
        return True

    async def record_cancelled(self) -> None:
        """Mark a stop: revoked accounts, a user stop or an unexpected end."""
        self.status = HarnessRunStatus.INTERRUPTED.value
        revocation = await self.ports.provider_turn_revocation_message(self.session)
        if revocation:
            self.context["provider_revocation_message"] = revocation
            self.safe_error = revocation
        else:
            self.safe_error = (
                "aborted by user"
                if self.ports.user_abort_requested(self.session)
                else "Run interrupted unexpectedly"
            )
        self.public_error = self.safe_error
        await self._keep_pending_answer()

    async def record_failure(self, exc: Exception) -> None:
        """Mark a failure with a redacted diagnostic and public recovery text."""
        self.status = HarnessRunStatus.ERROR.value
        self.public_error = f"{self.label} run failed."
        runtime = self.runtime
        self.safe_error = (
            runtime.redact_error(exc) if runtime else f"{self.label} run failed"
        )
        revocation = await self.ports.provider_turn_revocation_message(self.session)
        if revocation:
            self.context["provider_revocation_message"] = revocation
            self.status = HarnessRunStatus.INTERRUPTED.value
            self.safe_error = revocation
            self.public_error = revocation
        self.public_recovery_error = runtime.recovery_message(exc) if runtime else ""
        if self.public_recovery_error and not revocation:
            self.public_error = self.public_recovery_error
        if await self._keep_pending_answer() and self.public_recovery_error:
            self.public_error = self.public_recovery_error

    async def teardown(self) -> None:
        """Close plugins and processes, settle ownership, finalize the turn."""
        self.ports.begin_finalization()
        try:
            await self._close_mcp()
            await self.ports.cleanup_session_processes(
                workspace_id=str(self.session.workspace_id),
                session_id=self.key,
                reason="run_finished",
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning(
                "claude_process_cleanup_failed", session_id=self.key, exc_info=True
            )
            self.cleanup_confirmed = False
        finally:
            if self.ownership is not None:
                await self._settle_ownership(self.ownership)
            await self._finalize()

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
            self.cleanup_confirmed = False
        except Exception:
            log.warning("mcp_runtime_close_failed", session_id=self.key, exc_info=True)
            self.cleanup_confirmed = False

    async def _settle_ownership(self, ownership: RunOwnership) -> None:
        """Commit the turn while cleanup is proven, else keep a fenced shell."""
        await ownership.stop_heartbeat()
        # A confirmed SDK lease release is the only proof that an attempted
        # CLI process can no longer overlap the next run.
        try:
            if await ownership.is_current_owner():
                await ownership.begin_close()
        except Exception:
            log.warning("external_run_close_failed", session_id=self.key, exc_info=True)
            self.cleanup_confirmed = False
        finalized = False
        if self.cleanup_confirmed and await ownership.is_owner_for_finalization():
            self.public_error = self._public_error()
            finalized = await self._finalize_turn(ownership)
        if finalized:
            self.session.status = HarnessSessionStatus.IDLE
            await sync_to_async(self.ports.messages.refresh, thread_sensitive=True)(
                self.assistant
            )
            return
        # A replaced owner or unconfirmed process cleanup must not release
        # durable admission or publish terminal UI.
        self.context["cleanup_confirmed"] = False
        if await ownership.is_owner_for_finalization():
            await self._settle_shell(ownership)

    async def _answer_content(self) -> str:
        if self.result is None:
            return self.context.get(
                "pending_assistant_content", self.assistant.content or ""
            )
        await sync_to_async(self.ports.messages.refresh, thread_sensitive=True)(
            self.assistant
        )
        return (self.assistant.content or "") + self.remainder

    def _public_error(self) -> str:
        if self.context.get("provider_revocation_message"):
            return str(self.context["provider_revocation_message"])
        if self.status == HarnessRunStatus.INTERRUPTED.value:
            return (
                "aborted by user"
                if self.ports.user_abort_requested(self.session)
                else "Run interrupted unexpectedly"
            )
        if self.status == HarnessRunStatus.ERROR.value:
            return self.public_recovery_error or f"{self.label} run failed."
        return ""

    def _finish(self) -> str:
        if self.status == HarnessRunStatus.INTERRUPTED.value:
            return "aborted"
        if self.status == HarnessRunStatus.ERROR.value:
            return "error"
        return str(getattr(self.result, "finish_reason", "stop") or "stop")

    async def _finalize_turn(self, ownership: RunOwnership) -> bool:
        result = self.result
        completed = (
            result is not None and self.status == HarnessRunStatus.COMPLETED.value
        )
        outcome: TurnOutcome = {
            "status": self.status,
            "finish": self._finish(),
            "error": self.public_error,
            "assistant_content": await self._answer_content(),
            "engine_meta": self.allowed_metadata or None,
            "session_usage": None,
            "session_cost": 0.0,
            "engine_state_updates": None,
            "tail_remainder": "",
        }
        if completed and result is not None:
            usage = result.usage or Usage()
            outcome["session_usage"] = {
                "prompt": usage.prompt_tokens,
                "completion": usage.completion_tokens,
                "total": usage.total_tokens,
            }
            outcome["session_cost"] = float(result.cost or 0.0)
            outcome["engine_state_updates"] = _cli_total_cost_update(result)
            outcome["tail_remainder"] = self.remainder
        return await ownership.finalize_turn(**outcome)

    async def _settle_shell(self, ownership: RunOwnership) -> None:
        await ownership.settle_shell(
            finish="aborted"
            if self.status == HarnessRunStatus.INTERRUPTED.value
            else "error",
            error=(
                f"{self.label} process cleanup could not be confirmed"
                if self.status == HarnessRunStatus.COMPLETED.value
                else self.public_error
            ),
            assistant_content=await self._answer_content(),
            engine_meta=self.allowed_metadata or None,
        )

    async def _finalize(self) -> None:
        if self.context.get("cleanup_confirmed", True):
            await self.ports.finalize_external_children(self.session)
            if self.status != HarnessRunStatus.ERROR.value:
                await self.ports.finalize_run(self.session, self.assistant)
            else:
                await self.ports.finalize_owned_claude_error(
                    self.session, self.assistant
                )
        else:
            # Tracking may be released locally, but the durable busy state and
            # unresolved CLOSING attempt remain the admission fence for the
            # next worker.
            self.ports.drop_run_tracking(self.key)
