"""Pinned official Codex app-server engine, scoped to one fenced workspace lease."""

from __future__ import annotations

import asyncio
import base64
import uuid
from collections.abc import Coroutine, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import partial
from typing import Any, Protocol, TypeVar

import structlog

from apps.harness.access.base import WorkspaceAccessor, sanitize_exec_workdir
from apps.harness.access.guest import GuestPlatform, guest_of
from apps.harness.agents.definitions import AgentDefinition, get_agent
from apps.harness.computer_use.desktop_leases import DesktopLease
from apps.harness.contracts.engine import RunOptions, RunResult
from apps.harness.engines.shared.observers import EngineObservers
from apps.harness.engines.shared.tasks import cancel_current_task
from apps.harness.mcp_client.scopes import close_desktop_agent_scope
from apps.harness.media.context import mcp_content_blocks
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.prompts.opencuria import opencuria_context
from apps.harness.providers.base import LLMMessage
from apps.harness.redaction import redact_text, redact_value
from apps.harness.tools.base import ToolRegistry

from .app_server import CodexAppServer
from .auth import AuthRefresh, CodexAuthConfiguration, refresh_codex_auth
from .catalog import CODEX_VERSION, codex_provider
from .configuration import CodexSettings, config_file, runtime_argv, runtime_settings
from .errors import CodexRecoveryError
from .events import CodexEventProjector
from .mcp_bridge import ManagedMcpCalls
from .media import image_attachments, user_input
from .protocol import (
    CodexEventBufferError,
    CodexProtocol,
    CodexProtocolError,
    CodexRPCError,
    Message,
)
from .session_store import (
    CodexSessionStore,
    ThreadCheckpoint,
    capture,
    home_for,
    prepare_home,
    state_action,
)
from .tools import (
    CodexToolPlan,
    ManagedToolInvoker,
    NativeRelayTool,
    ToolCallScope,
    plan_tools,
)
from .turn_stream import CodexTurnStream

log = structlog.get_logger(__name__)

_T = TypeVar("_T")

_NOT_CHECKPOINTED = (
    "execution was not checkpointed. "
    "Workspace effects may remain; fork or start a new conversation."
)


async def _finish_cleanup(
    cleanup: Coroutine[object, object, _T], *, propagate_cancel: bool = False
) -> _T:
    """Join one bounded cleanup task despite repeated outer cancellation."""
    task = asyncio.create_task(cleanup)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
            continue
    result = task.result()
    if cancelled and propagate_cancel:
        raise asyncio.CancelledError()
    return result


class SteerRpc(Protocol):
    """The protocol call that delivers a steering message."""

    async def request(self, method: str, params: Message) -> Message:
        """Await one correlated reply."""
        ...


@dataclass(frozen=True)
class CodexSession:
    """The harness session a Codex engine runs: account, thread, checkpoints."""

    #: Server-side resolved account authorization (never put into events).
    auth: CodexAuthConfiguration
    #: Re-resolves *auth* when the app-server asks for fresh ChatGPT tokens.
    refresh_auth: AuthRefresh | None = None
    #: Codex thread to resume ("" starts a new one).
    external_session_id: str = ""
    #: Engine state stored with the session (binding, tools, checkpoint).
    engine_state: Mapping[str, object] | None = None
    session_store: CodexSessionStore | None = None
    effort: str = "low"


@dataclass(frozen=True)
class _TurnLaunch:
    """Everything the app-server process of one turn starts with."""

    provider: str
    home: str
    cwd: str
    native_cwd: str
    plan: CodexToolPlan
    readonly: bool
    settings: CodexSettings
    provider_name: str
    wire_model: str
    instructions: str
    content: list[dict[str, Any]]
    binary: str


@dataclass
class _TurnProcess:
    """The resources one turn acquired; cleanup releases them on every exit."""

    lease: DesktopLease
    server: CodexAppServer
    rpc: CodexProtocol | None = None
    steer: asyncio.Task[None] | None = None
    error: BaseException | None = None
    result: RunResult | None = None
    callback_error: Exception | None = None


def _validated_binary(binary: object, guest: GuestPlatform) -> str:
    """Return the provisioned Codex executable path or fail closed."""
    if isinstance(binary, dict):
        binary = binary.get("path")
    if (
        not isinstance(binary, str)
        or not binary.startswith("/")
        or not binary.endswith(guest.executable_suffix)
    ):
        raise ValueError("Codex provisioner returned an invalid binary path")
    return binary


def _accepts(
    params: Message, child: dict[str, Any] | None, *, thread_id: str, turn_id: str
) -> bool:
    """Return whether a server request belongs to the live root or child turn."""
    if child is None:
        return params.get("threadId") == thread_id and params.get("turnId") == turn_id
    turn = params.get("turnId")
    return not child["finished"] and bool(turn) and child.get("turn_id") in {None, turn}


class CodexEngine:
    """Drive one official app-server turn under a durable workspace owner fence."""

    def __init__(
        self,
        *,
        tools: ToolRegistry,
        accessor: WorkspaceAccessor,
        session: CodexSession,
        observers: EngineObservers | None = None,
        evaluator: PermissionEvaluator | None = None,
    ) -> None:
        """Configure authorized tools, checkpoint storage and ownership callbacks."""
        observers = observers or EngineObservers()
        self.tools, self.accessor, self.emit = tools, accessor, observers.emit
        self.auth, self.refresh_auth = session.auth, session.refresh_auth
        self.external_session_id = str(session.external_session_id or "")
        if self.external_session_id:
            uuid.UUID(self.external_session_id)
        self.engine_state: dict[str, Any] = dict(session.engine_state or {})
        self.session_store = session.session_store
        self.on_binding, self.on_owner = observers.on_binding, observers.on_owner
        self.on_child_event = observers.on_child_event
        self.evaluator, self.effort = evaluator, session.effort
        self.opts = RunOptions()
        self.agent = get_agent("build")
        self.model = ""
        self.mode = "build"
        self.projector = self._create_projector()
        self._child_scope: ContextVar[str | None] = ContextVar(
            "codex_child", default=None
        )
        self._running = False
        self._stopping = False
        self.turn_id = ""
        self.status: str | None = None
        self.thread_id = self.external_session_id
        self._image_history: list[LLMMessage] = []
        self.terminal = asyncio.Event()
        self.turn_ready = asyncio.Event()
        self.allowed: set[str] = set()
        self.native_managed_tools: set[str] = set()
        self.secret_values = [
            str(x) for x in session.auth.credentials.values() if isinstance(x, str)
        ]
        self.invoker = ManagedToolInvoker(
            tools, accessor, self._send, evaluator, secrets=lambda: self.secret_values
        )
        self.mcp_calls = ManagedMcpCalls()
        self.stream = self._create_stream()

    async def _invoke_managed_mcp(self, params: Message) -> Message:
        """Attribute MCP calls using pinned Codex call IDs and observed threads."""
        context = await self.mcp_calls.claim(params, lambda: self.thread_id)
        response = await self._server_request("item/tool/call", {**params, **context})
        return {
            "content": mcp_content_blocks(response["contentItems"]),
            "isError": not response["success"],
        }

    def _create_projector(self) -> CodexEventProjector:
        """Wire event projection without exposing the engine or workspace to it."""
        return CodexEventProjector(
            emit=self._send,
            model=lambda: self.model,
            is_managed_tool=lambda name: (
                name in self.allowed or name in self.native_managed_tools
            ),
            image_attachments=partial(
                image_attachments,
                accessor=self.accessor,
                authorize_read=self._authorize_read,
            ),
            to_workspace_path=guest_of(self.accessor).to_workspace_path,
        )

    def _create_stream(
        self, usage_total: dict[str, Any] | None = None
    ) -> CodexTurnStream:
        """Start a root turn's stream on the current projector."""
        return CodexTurnStream(
            send=self._send,
            projector=self.projector,
            secret_values=self.secret_values,
            usage_total=usage_total,
        )

    async def _send(self, event: dict[str, Any], parent: str | None = None) -> None:
        """Redact events and route projected children or the managed tool scope."""
        if event.get("type") == "subtask_finished" and event.get("turn_id"):
            thread = str(event.get("subtask_id", "")).split(":", 1)[0]
            self.mcp_calls.scope_finished(thread, event["turn_id"])
            await close_desktop_agent_scope(
                self.tools, f"codex:{thread}:{event['turn_id']}"
            )
        safe = redact_value(event, self.secret_values)
        safe_event: dict[str, Any] = safe if isinstance(safe, dict) else {}
        child = parent or self._child_scope.get()
        try:
            if child and self.on_child_event:
                await self.on_child_event(child, safe_event)
            elif not parent and self.emit:
                # Only an implicit managed scope may fall back to the root sink.
                await self.emit(safe_event)
        except asyncio.CancelledError:
            # The timeline rejects late events after Stop. Its cancellation
            # must not prevent shielded cleanup from observing turn/completed.
            task = asyncio.current_task()
            if not self._stopping or (task is not None and task.cancelling()):
                raise
        if event.get("type") == "subtask_started":
            # The root sink admits/persists the child before its first managed
            # call can publish events into that child's timeline.
            self.mcp_calls.scope_started(str(event["subtask_id"]))

    async def _bind(self, **state: object) -> None:
        """Publish checkpoint metadata through the execution owner fence."""
        metadata = {**self.engine_state, **state}
        if self.on_binding is None:
            if self.session_store is not None:
                raise RuntimeError(
                    "Durable Codex requires an owner-fenced binding callback"
                )
        else:
            await self.on_binding(self.thread_id, metadata)
        self.engine_state = metadata

    async def _owner(self, lease: DesktopLease, phase: str) -> None:
        """Publish a workspace-owner lifecycle transition."""
        if self.on_owner:
            await self.on_owner({**lease.owner, "owner_id": lease.owner_id}, phase)

    async def _server_request(self, method: str, params: Message) -> Message:
        """Handle only current-turn tools and exact-account credential refresh."""
        if method == "account/chatgptAuthTokens/refresh":
            return await self._refreshed_tokens(params)
        if method == "item/tool/call" and not self.turn_ready.is_set():
            await asyncio.wait_for(self.turn_ready.wait(), 5)
        child = self.projector.children.get(str(params.get("threadId") or ""))
        if (
            not self.turn_id
            or self._stopping
            or self.terminal.is_set()
            or not _accepts(
                params, child, thread_id=self.thread_id, turn_id=self.turn_id
            )
        ):
            raise RuntimeError("Stale Codex server request rejected")
        if method == "item/tool/call":
            return await self._call_managed_tool(params, child)
        if method == "mcpServer/elicitation/request":
            return {"action": "decline"}  # No automatic consent to native MCP prompts.
        if method.endswith("/requestApproval"):
            return {"decision": "decline"}
        # Built-in user questions cannot represent OpenCuria's persistent gates.
        # Only the managed question tool is advertised/accepted.
        raise RuntimeError("Use an authorized OpenCuria managed tool instead")

    async def _refreshed_tokens(self, params: Message) -> Message:
        """Answer a token refresh for exactly the bound ChatGPT account."""
        fresh = await refresh_codex_auth(
            self.auth, self.refresh_auth, params.get("previousAccountId")
        )
        self.auth = fresh
        self.secret_values.extend(
            str(x) for x in fresh.credentials.values() if isinstance(x, str)
        )
        data = fresh.login_data
        return {
            "accessToken": data["accessToken"],
            "chatgptAccountId": data["chatgptAccountId"],
        }

    async def _call_managed_tool(
        self, params: Message, child: dict[str, Any] | None
    ) -> Message:
        """Dispatch a managed tool call of the root turn or a native child."""
        token = self._child_scope.set(child["parent_tool_use_id"] if child else None)
        try:
            scope = ToolCallScope(
                agent=get_agent("general") if child else self.agent,
                mode=self.mode,
                opts=replace(self.opts, depth=self.opts.depth + 1)
                if child
                else self.opts,
                model=self.model,
                allowed=self.allowed,
            )
            agent_scope = (
                f"codex:{params['threadId']}:{params['turnId']}" if child else ""
            )
            return await self.invoker.invoke(
                {**params, "agentScope": agent_scope}, scope
            )
        finally:
            self._child_scope.reset(token)

    async def _authorize_read(self, path: str) -> bool:
        """Apply current tool read policy before hydrating user media."""
        return await self.invoker.authorize_read(self.agent, path, self.mode, self.opts)

    async def _steer(self, rpc: SteerRpc) -> None:
        """Deliver reserved steering messages only after upstream acceptance."""
        channel = self.opts.steering
        if channel is None:
            return
        while not self.terminal.is_set():
            # Do not call next()/take(): those mark delivery BEFORE acceptance.
            # Peek public pending(), then withdraw and deliver only on RPC ACK.
            pending = channel.pending()
            entry = channel.reserve(pending[0].id) if pending else None
            if entry is None:
                await asyncio.sleep(0.05)
                continue
            sent = False
            try:
                content = await user_input(
                    entry.content,
                    accessor=self.accessor,
                    opts=replace(self.opts, history=self._image_history),
                    include_history=False,
                )
                sent = True
                await rpc.request(
                    "turn/steer",
                    {
                        "threadId": self.thread_id,
                        "expectedTurnId": self.turn_id,
                        "input": content,
                    },
                )
            except CodexRPCError:
                channel.release(entry.id)
                return  # Explicit rejection: keep pending for a follow-up.
            except BaseException:
                channel.release(entry.id, uncertain=sent)
                raise
            await channel.acknowledge(entry.id)
            self._image_history.append(LLMMessage(role="user", content=entry.content))

    async def run(
        self,
        prompt: str,
        agent: str,
        model: str,
        mode: str = "build",
        opts: RunOptions | None = None,
    ) -> RunResult:
        """Run one non-overlapping turn, preserving resumable checkpoint identity."""
        if self._running:
            raise RuntimeError("Codex engine already running")
        self._running = True
        try:
            return await self._run(prompt, agent, model, mode, opts or RunOptions())
        finally:
            self._running = False

    async def _run(
        self, prompt: str, agent_name: str, model: str, mode: str, opts: RunOptions
    ) -> RunResult:
        """Compose context, launch/resume, execute, and fence checkpoint cleanup."""
        provider = self._start_turn(prompt, get_agent(agent_name), model, mode, opts)
        launch = await self._prepare_launch(prompt, provider)
        process = self._open_process()
        try:
            result = process.result = await self._execute(launch, process)
        except BaseException as exc:
            process.error = exc
            await self._abort(exc, process)
            raise
        finally:
            try:
                await _finish_cleanup(
                    self._cleanup(launch, process),
                    propagate_cancel=process.error is None,
                )
            except BaseException:
                if process.error is None:
                    raise
        return result

    def _start_turn(
        self,
        prompt: str,
        agent: AgentDefinition,
        model: str,
        mode: str,
        opts: RunOptions,
    ) -> str:
        """Validate the turn, set its run inputs and reset turn state."""
        if mode not in {"plan", "build"} or not prompt.strip():
            raise ValueError("Codex requires a prompt and build|plan mode")
        self.opts, self.agent, self.model, self.mode = opts, agent, model, mode
        if agent.name == "computeruse" or agent.mode == "hidden":
            raise ValueError("Codex does not support computeruse or hidden agents")
        if opts.depth < 0 or opts.depth > opts.max_depth:
            raise ValueError("Codex subagent depth exceeded")
        provider = codex_provider(model, self.engine_state)
        if provider != self.auth.provider_id:
            raise ValueError("Codex account and model provider mismatch")
        if self.engine_state.get("codex_dirty"):
            raise CodexRecoveryError("Codex previous " + _NOT_CHECKPOINTED)
        opts.once_approved = set()
        self.terminal = asyncio.Event()
        self.turn_ready = asyncio.Event()
        self.turn_id = ""
        self.status = None
        self._stopping = False
        self.invoker.seen.clear()
        return provider

    def _plan_tools(self) -> CodexToolPlan:
        """Plan the turn's dynamic and relayed tools and remember who owns calls."""
        plan = plan_tools(
            self.tools,
            self.invoker.schemas(),
            engine_state=self.engine_state,
            resumed=bool(self.external_session_id),
            session_id=self.opts.session_id,
        )
        self.allowed = plan.allowed
        self.native_managed_tools = plan.native_managed_tools
        self.mcp_calls.reset()
        return plan

    def _readonly(self) -> bool:
        """Return whether native tools must stay read-only this turn.

        Native YOLO tools cannot consult arbitrary OpenCuria per-call rules.
        With any explicit policy layer, disable native shell and keep native
        edits read-only; managed tools retain the exact common evaluator.
        """
        restricted = self.evaluator is not None and self.evaluator.has_rules
        return (
            self.agent.name in {"plan", "explore"}
            or (self.agent.name == "build" and self.mode == "plan")
            or restricted
        )

    async def _prepare_launch(self, prompt: str, provider: str) -> _TurnLaunch:
        """Build the turn's tools, settings, instructions, input and binary."""
        opts = self.opts
        home = home_for(opts.session_id)
        cwd = sanitize_exec_workdir(opts.cwd)
        guest = guest_of(self.accessor)
        # JSON-RPC payloads reach native Codex unconverted: send its own cwd.
        native_cwd = guest.to_native_path(cwd)
        plan = self._plan_tools()
        readonly = self._readonly()
        settings, provider_name, wire_model = runtime_settings(
            self.auth, self.model, readonly=readonly, native_shell=guest.native_shell
        )
        # This is an authorized disposable workspace. Let Codex discover its
        # native project instructions, skills, MCP servers and configuration.
        settings["projects"] = {native_cwd: {"trust_level": "trusted"}}
        instructions = opencuria_context(self.agent, guest)
        if opts.authorize_file_read is None:
            opts.authorize_file_read = self._authorize_read
        content = await user_input(
            prompt,
            accessor=self.accessor,
            opts=opts,
            include_history=not self.external_session_id,
        )
        self._image_history = [*opts.history, LLMMessage(role="user", content=prompt)]
        binary = _validated_binary(
            await self.accessor.ensure_runtime_artifact("codex-agent", CODEX_VERSION),
            guest,
        )
        return _TurnLaunch(
            provider=provider,
            home=home,
            cwd=cwd,
            native_cwd=native_cwd,
            plan=plan,
            readonly=readonly,
            settings=settings,
            provider_name=provider_name,
            wire_model=wire_model,
            instructions=instructions,
            content=content,
            binary=binary,
        )

    def _open_process(self) -> _TurnProcess:
        """Create the turn's lease, app-server and fresh projection state."""
        lease = DesktopLease(
            self.accessor,
            kind="agent",
            owner_id=str(uuid.UUID(self.opts.session_id)),
            on_failure=cancel_current_task(),
        )
        process = _TurnProcess(
            lease=lease,
            server=CodexAppServer(self.accessor, lease, self._server_request),
        )
        self.projector = self._create_projector()
        # Later snapshots are absolute thread totals: resumed history is the
        # turn's usage baseline.
        self.stream = self._create_stream(
            self.engine_state.get("codex_usage_total") or {}
        )
        return process

    async def _execute(self, launch: _TurnLaunch, process: _TurnProcess) -> RunResult:
        """Launch or resume the thread, run one turn and return its result."""
        rpc = process.rpc = await self._launch(launch, process)
        await self._open_thread(launch, rpc)
        await self._send({"type": "step_start", "step": 1})
        response = await rpc.request(
            "turn/start",
            {
                "threadId": self.thread_id,
                "input": launch.content,
                "model": launch.wire_model,
                "effort": self.effort or None,
                "approvalPolicy": "never",
                "sandboxPolicy": {
                    "type": "readOnly" if launch.readonly else "dangerFullAccess"
                },
                "cwd": launch.native_cwd,
            },
        )
        self.turn_id = response["turn"]["id"]
        self.turn_ready.set()
        steer = process.steer = asyncio.create_task(self._steer(rpc))
        while not self.terminal.is_set():
            await self._notification(await rpc.event())
            if steer.done():
                steer.result()
        # Settle an in-flight steer ACK before ending the feed. Cancelling
        # it here could replay a message already accepted upstream.
        await asyncio.wait_for(asyncio.shield(steer), 16)
        if self.opts.steering:
            self.opts.steering.end_feed()
        return self._result()

    async def _launch(
        self, launch: _TurnLaunch, process: _TurnProcess
    ) -> CodexProtocol:
        """Reserve the lease, prepare the managed home and start the app-server."""
        lease = process.lease
        await lease.reserve()
        await self._owner(lease, "reserved")
        await prepare_home(
            self.accessor,
            launch.home,
            ThreadCheckpoint(
                store=self.session_store,
                external_id=self.external_session_id,
                generation=self.engine_state.get("codex_generation"),
            ),
            self.opts.skills,
        )
        launch.settings.update(
            await process.server.start_relays(
                launch.plan, self._invoke_managed_mcp, launch.cwd
            )
        )
        await state_action(
            self.accessor,
            "config",
            launch.home,
            base64.b64encode(config_file(launch.settings).encode()).decode(),
        )
        # Empty external ID means a state-only owner-fenced update before
        # the first launch. Execution must not manufacture a thread binding.
        await self._bind_dirty(launch)
        return await process.server.launch(
            runtime_argv(launch.binary, launch.settings),
            launch.cwd,
            {"CODEX_HOME": launch.home, **self.auth.secret_env},
            self.auth,
        )

    async def _bind_dirty(self, launch: _TurnLaunch) -> None:
        """Mark the thread as executing (not checkpointed) with its tool set."""
        await self._bind(
            provider_id=launch.provider,
            codex_dirty=True,
            codex_tools=launch.plan.fingerprint,
            codex_dynamic_tools=launch.plan.thread_dynamic,
        )

    async def _open_thread(self, launch: _TurnLaunch, rpc: CodexProtocol) -> None:
        """Resume the bound thread or start a new one with its dynamic tools."""
        params: Message = {
            "model": launch.wire_model,
            "modelProvider": launch.provider_name,
            "cwd": launch.native_cwd,
            "approvalPolicy": "never",
            "sandbox": "read-only" if launch.readonly else "danger-full-access",
            "config": launch.settings,
            "developerInstructions": launch.instructions,
            "runtimeWorkspaceRoots": [launch.native_cwd],
        }
        if self.external_session_id:
            response = await rpc.request(
                "thread/resume", {**params, "threadId": self.external_session_id}
            )
        else:
            response = await rpc.request(
                "thread/start",
                {
                    **params,
                    "dynamicTools": launch.plan.dynamic_schemas,
                    "historyMode": "paginated",
                },
            )
        self.thread_id = str(uuid.UUID(response["thread"]["id"]))
        await self._bind_dirty(launch)

    def _result(self) -> RunResult:
        """Return the finished turn's redacted result."""
        return RunResult(
            output=redact_text(self.stream.output(), self.secret_values),
            steps=1,
            usage=self.stream.usage,
            cost=0.0,
            finish_reason="aborted" if self.status == "interrupted" else "stop",
            metadata={
                "harness_id": "codex",
                "external_session_id": self.thread_id,
                "cli_version": CODEX_VERSION,
                "model": self.model,
                "reasoning_effort": self.effort,
                "context_sources": [],
                "context_truncated": False,
            },
        )

    async def _abort(self, exc: BaseException, process: _TurnProcess) -> None:
        """Interrupt a cancelled turn; map protocol failures to recovery errors."""
        cancelled = isinstance(exc, asyncio.CancelledError)
        self._stopping = cancelled
        rpc = process.rpc
        if cancelled and rpc and self.turn_id and not self.terminal.is_set():
            await _finish_cleanup(self._interrupt(rpc))
        if isinstance(exc, CodexProtocolError):
            detail = (
                " (event buffer limit exceeded)"
                if isinstance(exc, CodexEventBufferError)
                else ""
            )
            raise CodexRecoveryError(
                f"Codex protocol failed{detail}; " + _NOT_CHECKPOINTED
            ) from None

    async def _interrupt(self, rpc: CodexProtocol) -> None:
        """Request interruption and briefly drain terminal notifications."""
        try:
            await rpc.request(
                "turn/interrupt", {"threadId": self.thread_id, "turnId": self.turn_id}
            )
            async with asyncio.timeout(5):
                while not self.terminal.is_set():
                    await self._notification(await rpc.event())
        except Exception:
            # Best effort while stopping: cleanup still fences the process tree.
            log.info("codex_interrupt_unconfirmed", exc_info=True)

    async def _cleanup(self, launch: _TurnLaunch, process: _TurnProcess) -> None:
        """Fence process death before taking and publishing a checkpoint."""
        if process.steer:
            process.steer.cancel()
            await asyncio.gather(process.steer, return_exceptions=True)
        # Capture protocol health before close deliberately marks it failed.
        interrupted = self._interrupted_cleanly(process)
        transport_error = await self._release(process)
        error, callback_error = process.error, process.callback_error
        if callback_error and error is None:
            raise callback_error
        if (error is None and process.result is not None) or (
            interrupted and callback_error is None and transport_error is None
        ):
            await self._checkpoint(launch.home)
            if error is None:
                # A cancelled turn keeps its cancellation and invents no usage.
                await self._send(self.stream.step_finish_event())
        elif transport_error and error is None:
            raise RuntimeError("Codex process cleanup unconfirmed")

    def _interrupted_cleanly(self, process: _TurnProcess) -> bool:
        """Return whether a stopped turn was fully observed and may checkpoint.

        An uncertain RPC (including an in-flight steer) cannot certify a fully
        observed turn, even if a terminal arrived earlier.
        """
        rpc = process.server.rpc
        healthy = rpc is not None and rpc.failure is None and process.lease.healthy
        return (
            isinstance(process.error, asyncio.CancelledError)
            and self.terminal.is_set()
            and self.status in {"interrupted", "completed"}
            and healthy
        )

    async def _release(self, process: _TurnProcess) -> Exception | None:
        """Close the app-server and release the lease; return a transport error."""
        lease = process.lease
        process.callback_error = await self._owner_phase(lease, "closing")
        transport_error = await process.server.close()
        # Runner release confirms all tree members dead even if EOF or
        # stream close itself failed. No snapshot precedes this fence.
        await asyncio.wait_for(lease.aclose(), 20)
        released = await self._owner_phase(lease, "released")
        process.callback_error = process.callback_error or released
        await asyncio.wait_for(self.invoker.finish_abandoned(), 3)
        await asyncio.wait_for(self.projector.finish(), 5)
        return transport_error

    async def _owner_phase(self, lease: DesktopLease, phase: str) -> Exception | None:
        """Publish an owner phase during teardown; return its failure, if any."""
        try:
            await asyncio.wait_for(self._owner(lease, phase), 5)
        except Exception as exc:
            # Teardown boundary: release continues; the run reports the error.
            log.warning("codex_owner_phase_failed", phase=phase, exc_info=True)
            return exc
        return None

    async def _checkpoint(self, home: str) -> None:
        """Store the managed home's state and bind the clean generation."""
        generation = str(uuid.uuid4())
        if self.session_store is not None:
            snapshot = await capture(self.accessor, home)
            await self.session_store.save(self.thread_id, generation, snapshot)
        await self._bind(
            codex_dirty=False,
            codex_generation=generation,
            codex_usage_total=self.stream.usage_total,
        )
        self.external_session_id = self.thread_id

    async def _notification(self, message: Message) -> None:
        """Map only current-turn notifications into canonical harness events."""
        method = str(message.get("method") or "")
        params = message.get("params", {})
        self._observe_native_call(method, params)
        if params.get("threadId") != self.thread_id:
            await self.projector.child_notification(message)
            return
        turn = params.get("turn") or {}
        event_turn = params.get("turnId") or turn.get("id")
        if not self.turn_id or event_turn != self.turn_id or self.terminal.is_set():
            return
        if method == "turn/completed":
            await self._complete_turn(turn)
        elif method == "turn/plan/updated":
            if self.opts.depth == 0:
                await self.stream.plan(params)
        else:
            await self.stream.notification(method, params)

    def _observe_native_call(self, method: str, params: Message) -> None:
        """Remember a started native MCP call of a managed relay tool."""
        item = params.get("item") or {}
        if method != "item/started" or item.get("type") != "mcpToolCall":
            return
        if f"mcp__{item.get('server')}__{item.get('tool')}" not in (
            self.native_managed_tools
        ):
            return
        registered = next(
            tool
            for tool in self.tools.list()
            if isinstance(tool, NativeRelayTool)
            and tool.native_mcp_server == item.get("server")
            and tool.original_name == item.get("tool")
        )
        self.mcp_calls.observe(params, item["id"], registered.name)

    async def _complete_turn(self, turn: dict[str, Any]) -> None:
        """Project the completed turn's items and require a clean terminal."""
        for item in turn.get("items", []):
            await self.stream.item(item, completed=True)
        self.status = turn.get("status")
        self.terminal.set()
        if self.status not in {"completed", "interrupted"}:
            raise CodexRecoveryError("Codex turn failed; " + _NOT_CHECKPOINTED)
