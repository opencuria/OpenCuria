"""External engine execution with explicit runtime and lifecycle ports."""

from __future__ import annotations

import asyncio
import math
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Any, Unpack

import structlog
from django.db import DatabaseError

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.agent_settings.service import (
    ComputerUseSettings,
)
from apps.harness.computer_use.recordings import append_video_to_output
from apps.harness.contracts.engine import HarnessEngine, RunOptions, RunResult
from apps.harness.contracts.handover import (
    HANDOVER_FINISH,
    HandoverFailedError,
    PauseGate,
)
from apps.harness.engines.claude.runtime_state import CLI_TOTAL_COST_KEY
from apps.harness.engines.codex.catalog import codex_provider
from apps.harness.engines.external_runtime import (
    ExternalRuntime,
    prepare_external_runtime,
)
from apps.harness.engines.runs import RunOwnership
from apps.harness.engines.shared.session import SessionBinding, read_binding
from apps.harness.interactions.service import InteractionService
from apps.harness.mcp_client import runtime as mcp_runtime_module
from apps.harness.mcp_client.reload import PluginReloader
from apps.harness.mcp_client.runtime import McpRuntime
from apps.harness.models.engine_runs import HarnessRunStatus
from apps.harness.models.sessions import HarnessSession, HarnessSessionStatus
from apps.harness.permissions.service import PermissionService
from apps.harness.plugin_setup import settle_setups
from apps.harness.providers.base import Usage
from apps.harness.repositories.engine_turns import HarnessEngineRepository, TurnOutcome
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.runs.departure import RunDeparture, RunRecordings
from apps.harness.runs.run_tree import TreeBrokenError
from apps.harness.runs.state import AdmittedTurn
from apps.harness.runs.timeline import streamed_text, tail_remainder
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
from apps.harness.tools.subagents import TaskArgs
from apps.plugins.services.runtime_snapshot import PreparedPluginRuntime
from apps.runners.services.workspace_plugin_runtime import WorkspacePluginRuntimeService
from common.database_outages import outlast_outage, outlast_outage_sync
from common.exceptions import ConflictError

log = structlog.get_logger("apps.harness.services")


def _cli_total_cost_update(result: RunResult) -> dict[str, float] | None:
    """Return the cumulative CLI cost to persist as the next run's baseline."""
    value = result.metadata.get(CLI_TOTAL_COST_KEY)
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
    cleanup_session_processes: Callable[..., Any]
    departure: RunDeparture
    drop_run_tracking: Callable[..., Any]
    engine_registry_for_run: Callable[..., Any]
    finalize_external_children: Callable[..., Any]
    finalize_owned_claude_error: Callable[..., Any]
    finalize_run: Callable[..., Any]
    finish_mcp_recordings: Callable[..., Any]
    forget_lost_children: Callable[[str], None]
    forget_provider_turn: Callable[[dict[str, Any]], None]
    on_external_child_event: Callable[..., Any]
    on_external_root_event: Callable[..., Any]
    #: Where the run may leave this worker.
    pause: PauseGate
    provider_turn_revocation_message: Callable[..., Any]
    run_subagent_tool: Callable[..., Any]
    settle_stream: Callable[[HarnessSession], Awaitable[None]]
    #: Removes what engines keep of deleted chats in a workspace.
    sweep_engine_folders: Callable[[uuid.UUID], None]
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
            exc_info=failure,
            secret_safe=True,
        )
    finally:
        await run.teardown()


class _RedactedRunError(Exception):
    """An engine failure already recorded on the turn, with redacted text only.

    Engine errors can carry credentials: log only ``safe_error`` and this
    exception with ``secret_safe=True`` (its cause is the unredacted original;
    only its types and frames reach the log).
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
        self.recordings = RunRecordings(context.get("recordings", []))
        self.mcp_runtime: McpRuntime | None = None
        self.plugin_reloader: PluginReloader | None = None
        self.runtime: ExternalRuntime | None = None
        self.status: str = HarnessRunStatus.ERROR.value
        self.safe_error = ""
        #: The error a fenced shell shows when the turn cannot be finalized.
        self.public_error = ""
        self.public_recovery_error = ""
        #: When the account whose limit ended the turn is available again.
        self.retry_at: datetime | None = None
        self.cleanup_confirmed = True
        self.result: RunResult | None = None
        self.allowed_metadata: dict[str, Any] = {}
        self.remainder = ""
        #: The next worker continues the run.
        self.departed = False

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
        """Claim ownership, prepare tools and runtime, run the engine.

        A run that paused is given to the next worker instead of ending.
        """
        if self.ownership is None:
            raise RuntimeError(f"{self.label} run ownership was not initialized")
        ownership = self.ownership
        adopted = "resume" in self.turn
        if not await (ownership.still_owned() if adopted else ownership.start()):
            raise ConflictError(f"{self.label} run ownership was superseded")
        self.context["cleanup_confirmed"] = True
        await self.ensure_current()
        self.context["write_guard"] = self.ensure_current
        if self.ports.accessor_factory is None:
            raise RuntimeError(f"{self.label} engine requires a workspace accessor")
        accessor = await self.ports.accessor_factory(str(self.session.workspace_id))
        if (self.session.agent_name or "").lower() not in _HIDDEN_AGENTS:
            # Plugins whose setup is not ready join once it is.
            await settle_setups(
                self.ports.plugin_runtime,
                self.session.workspace_id,
                self.organization_id,
            )
        # The same credential snapshot is fail-closed for native and SDK tools.
        mcp_snapshot = await outlast_outage_sync(
            self.ports.plugin_runtime.prepare,
            self.session.workspace_id,
            self.organization_id,
        )
        tools, computer_options = await base_tools(
            accessor, self.organization_id, self.session.workspace_id
        )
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
            ensure_current=self.ensure_current,
        )
        self.runtime = runtime
        options = self._run_options(mcp_snapshot, computer_options)
        engine = self._engine(tools, accessor, runtime)
        await self.ensure_current()
        result = await self._run_engine(engine, runtime, options)
        if result.finish_reason == HANDOVER_FINISH:
            await self._leave(result)
            return
        for path in await self.recordings.finish():
            result.output = append_video_to_output(result.output or "", path)
        self.result = result
        await self._settle_result(result)

    async def _leave(self, result: RunResult) -> None:
        """Give the paused run away; its servers close in the task that opened them.

        Raises:
            HandoverFailedError: When the run ends here instead.
        """
        if result.handover is None:
            raise RuntimeError("A paused engine returned no state")
        await self._close_mcp(self.recordings.finish)
        if not self.cleanup_confirmed:
            raise HandoverFailedError("its tools could not be closed")
        await self.ports.finalize_external_children(self.session)
        try:
            await self.ports.departure.leave(
                self.turn, self.engine_id, result.handover, self.recordings.paths
            )
        except (DatabaseError, TreeBrokenError) as exc:
            raise HandoverFailedError("its state could not be stored") from exc
        self.departed = True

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
        self.mcp_runtime = self.recordings.runtime = mcp_runtime
        # What the agent does on the display ends with its servers.
        self.ports.pause.anchor(lambda: mcp_runtime.holds_desktop)
        setup = TurnSetup(
            self.turn,
            self.session.agent_name,
            computer_options,
            self.ports.plugin_runtime,
            user_id=self.context.get("initiated_by_id"),
        )
        accessor = await connect_mcp(mcp_runtime, setup, accessor, tools, mcp_snapshot)
        if self.engine_id == "claude":
            # Codex threads keep the dynamic tools they started with.
            self.plugin_reloader = plugin_reloader(setup, mcp_runtime, tools, accessor)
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
        gates = gate_callbacks(ports.interactions, session, assistant, ports.pause)

        async def run_subagent(
            args: TaskArgs, ctx: ToolContext, subtask_id: str
        ) -> ToolResult:
            return await ports.run_subagent_tool(
                parent=session,
                args=args,
                ctx=ctx,
                subtask_id=subtask_id,
                organization_id=self.organization_id,
            )

        options = RunOptions(
            **turn_scope(self.turn, session.agent_name, computer_options),
            current_user_message_id=str(self.context.get("user_message_id", "")),
            message_skills=self.context["message_skills"],
            skills=mcp_snapshot.snapshot.plugin_skills,
            on_permission=gates.on_permission,
            on_question=gates.on_question,
            steering=self.context.get("steering"),
            refresh_plugins=reloader.check if reloader is not None else None,
            run_subagent=run_subagent,
            pause=ports.pause,
            resume=self.turn.get("resume"),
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
            binding=self._binding(),
            engine_state=dict(self.session.engine_state or {}),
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
        finally:
            await self.ports.settle_stream(session)
            self.context.pop("write_guard", None)

    async def _settle_result(self, result: RunResult) -> None:
        """Record the answer's new tail, metadata, run status and error text."""
        await outlast_outage_sync(self.ports.messages.refresh, self.assistant)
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
        # Streamed text needs an owner that may still write.
        await self.ports.settle_stream(self.session)
        if self.engine_id == "codex":
            # Its last events follow once the runner confirmed the shutdown.
            # Preserve this owner's finalization authority, not tool use.
            self.context["engine_closing"] = True
        self._unconfirm_cleanup()
        if not await ownership.begin_close():
            raise ConflictError(f"{self.label} runner lease ownership was superseded")

    async def _owner_released(self, _owner: dict[str, str]) -> None:
        self.cleanup_confirmed = True
        self.context["cleanup_confirmed"] = True

    def _unconfirm_cleanup(self) -> None:
        self.cleanup_confirmed = False
        self.context["cleanup_confirmed"] = False

    def _binding(self) -> SessionBinding:
        session = self.session
        return read_binding(session.engine_state or {}, session.external_session_id)

    async def _on_binding(self, engine_state: dict[str, Any]) -> None:
        """Store the engine state of the chat, which names the engine's session."""
        ownership = self._owner()
        before = self._binding()
        stored = await outlast_outage_sync(
            partial(
                HarnessEngineRepository.store_engine_state_if_owner,
                ownership.run_id,
                ownership.owner_token,
                self.session.id,
                engine_state,
                codex_provider=codex_provider,
            )
        )
        if not stored:
            raise ConflictError(
                f"{self.label} session binding ownership was superseded"
            )
        self.session.external_session_id = ""
        self.session.engine_state = engine_state
        if self._binding().id not in ("", before.id):
            self.ports.sweep_engine_folders(self.session.workspace_id)

    async def _emit(self, event: dict[str, Any]) -> None:
        # Text is checked when it is stored: several deltas share one write.
        if "write_guard" not in self.context or streamed_text(event) is None:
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
        await outlast_outage_sync(self.ports.messages.refresh, self.assistant)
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
        self.public_recovery_error = ExternalRuntime.recovery_message(exc)
        self.retry_at = None if revocation else ExternalRuntime.retry_at(exc)
        if self.public_recovery_error and not revocation:
            self.public_error = self.public_recovery_error
        if await self._keep_pending_answer() and self.public_recovery_error:
            self.public_error = self.public_recovery_error

    async def teardown(self) -> None:
        """Close plugins and processes, settle ownership, finalize the turn."""
        if self.departed:
            self.ports.departure.let_go(self.session)
            return
        self.ports.begin_finalization()
        try:
            await self._close_mcp(
                partial(
                    self.ports.finish_mcp_recordings,
                    self.recordings,
                    self.session,
                    self.assistant,
                )
            )
            # The session's processes belong to whoever owns the run.
            if self.ownership is None or await self.ownership.still_owned():
                await self.ports.cleanup_session_processes(
                    workspace_id=str(self.session.workspace_id),
                    session_id=self.key,
                    reason="run_finished",
                )
                # The model need not come back to a call it asked the user for.
                await outlast_outage(
                    partial(self.ports.interactions.reject_pending, self.session)
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning(
                "claude_process_cleanup_failed",
                session_id=self.key,
                exc_info=True,
                secret_safe=True,
            )
            self.cleanup_confirmed = False
        finally:
            try:
                if self.ownership is not None:
                    await self._settle_ownership(self.ownership)
            except BaseException:
                # Recovery settles the run; it must not stay tracked here.
                self.context["cleanup_confirmed"] = False
                raise
            finally:
                await self._finalize()

    async def _close_mcp(self, keep: Callable[[], Awaitable[object]]) -> None:
        """Close the run's servers after *keep* saved their recordings."""
        closed = await close_mcp(self.mcp_runtime, self.plugin_reloader, keep, self.key)
        self.mcp_runtime = self.recordings.runtime = self.plugin_reloader = None
        if not closed:
            self.cleanup_confirmed = False

    async def _settle_ownership(self, ownership: RunOwnership) -> None:
        """Commit the turn while cleanup is proven, else keep a fenced shell."""
        # A confirmed SDK lease release is the only proof that an attempted
        # CLI process can no longer overlap the next run.
        try:
            if await ownership.is_current_owner():
                await ownership.begin_close()
        except Exception:
            log.warning(
                "external_run_close_failed",
                session_id=self.key,
                exc_info=True,
                secret_safe=True,
            )
            self.cleanup_confirmed = False
        finalized = False
        if self.cleanup_confirmed and await ownership.is_owner_for_finalization():
            self.public_error = self._public_error()
            finalized = await self._finalize_turn(ownership)
        if finalized:
            self.session.status = HarnessSessionStatus.IDLE
            await outlast_outage_sync(self.ports.messages.refresh, self.assistant)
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
        await outlast_outage_sync(self.ports.messages.refresh, self.assistant)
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
            "retry_at": self.retry_at,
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
            retry_at=self.retry_at,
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
            if self.ownership is not None and self.ownership.lost:
                self.ports.forget_lost_children(self.key)
                self.ports.forget_provider_turn(self.context)
            self.ports.drop_run_tracking(self.key)
