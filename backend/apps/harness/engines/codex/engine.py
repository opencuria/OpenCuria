"""Pinned official Codex app-server engine, scoped to one fenced workspace lease."""

from __future__ import annotations

import asyncio
import base64
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import replace
from functools import partial
from typing import Any, TypeVar

import structlog

from apps.harness.access.base import WorkspaceAccessor, sanitize_exec_workdir
from apps.harness.access.guest import guest_of
from apps.harness.agents.definitions import get_agent
from apps.harness.computer_use.desktop_leases import DesktopLease
from apps.harness.contracts.engine import RunOptions, RunResult
from apps.harness.mcp_client.scopes import close_desktop_agent_scope
from apps.harness.media.context import mcp_content_blocks
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.prompts.opencuria import opencuria_context
from apps.harness.providers.base import LLMMessage
from apps.harness.redaction import redact_text, redact_value
from apps.harness.tools.base import ToolRegistry

from .app_server import CodexAppServer
from .auth import CodexAuthConfiguration, refresh_codex_auth
from .catalog import CODEX_VERSION, codex_provider
from .configuration import _toml, runtime_argv, runtime_settings
from .errors import CodexRecoveryError
from .events import CodexEventProjector
from .mcp_bridge import ManagedMcpCalls
from .media import image_attachments, user_input
from .protocol import (
    CodexEventBufferError,
    CodexProtocol,
    CodexProtocolError,
    CodexRPCError,
)
from .session_store import (
    CodexSessionStore,
    capture,
    home_for,
    prepare_home,
    state_action,
)
from .tools import ManagedToolInvoker, plan_tools
from .turn_stream import CodexTurnStream

log = structlog.get_logger(__name__)

_T = TypeVar("_T")


async def _finish_cleanup(
    awaitable: Awaitable[_T], *, propagate_cancel: bool = False
) -> _T:
    """Join one bounded cleanup task despite repeated outer cancellation."""
    task = asyncio.create_task(awaitable)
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


class CodexEngine:
    """Drive one official app-server turn under a durable workspace owner fence."""

    def __init__(
        self,
        *,
        tools: ToolRegistry,
        accessor: WorkspaceAccessor,
        emit: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        auth: CodexAuthConfiguration,
        external_session_id: str = "",
        engine_state: dict[str, Any] | None = None,
        session_store: CodexSessionStore | None = None,
        on_binding: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None,
        on_child_event: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None,
        on_owner: Callable[[dict[str, Any], str], Awaitable[None]] | None = None,
        evaluator: PermissionEvaluator | None = None,
        effort: str = "low",
        refresh_auth: Callable[[], Awaitable[CodexAuthConfiguration]] | None = None,
    ) -> None:
        """Configure authorized tools, checkpoint storage and ownership callbacks."""
        if auth is None:
            raise ValueError("Codex requires resolved server-side authorization")
        self.tools, self.accessor, self.emit = tools, accessor, emit
        self.auth, self.refresh_auth = auth, refresh_auth
        self.external_session_id = str(external_session_id or "")
        if self.external_session_id:
            uuid.UUID(self.external_session_id)
        self.engine_state = dict(engine_state or {})
        self.session_store = session_store
        self.on_binding, self.on_owner = on_binding, on_owner
        self.on_child_event = on_child_event
        self.projector = self._create_projector()
        self._child_scope: ContextVar[str | None] = ContextVar(
            "codex_child", default=None
        )
        self.evaluator, self.effort = evaluator, effort
        self._owner_released = False
        self._running = False
        self._stopping = False
        self.turn_id = ""
        self.status: str | None = None
        self.thread_id = self.external_session_id
        self._image_history: list[LLMMessage] = []
        self.terminal = asyncio.Event()
        self.turn_ready = asyncio.Event()
        self.allowed = set()
        self.native_managed_tools: set[str] = set()
        self.secret_values = [
            str(x) for x in auth.credentials.values() if isinstance(x, str)
        ]
        self.invoker = ManagedToolInvoker(
            tools, accessor, self._send, evaluator, secrets=lambda: self.secret_values
        )
        self.mcp_calls = ManagedMcpCalls()
        self.stream = self._create_stream()

    async def _invoke_managed_mcp(self, params: dict[str, Any]) -> dict[str, Any]:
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
        child = parent or self._child_scope.get()
        try:
            if child and self.on_child_event:
                await self.on_child_event(child, safe)
            elif not parent and self.emit:
                # Only an implicit managed scope may fall back to the root sink.
                await self.emit(safe)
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

    async def _bind(self, **state: Any) -> None:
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

    async def _server_request(
        self, method: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        """Handle only current-turn tools and exact-account credential refresh."""
        if method == "account/chatgptAuthTokens/refresh":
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
        if method == "item/tool/call" and not self.turn_ready.is_set():
            await asyncio.wait_for(self.turn_ready.wait(), 5)
        child = self.projector.children.get(params.get("threadId"))
        if (
            (params.get("threadId") != self.thread_id and child is None)
            or not self.turn_id
            or self._stopping
            or self.terminal.is_set()
            or (child is None and params.get("turnId") != self.turn_id)
            or (
                child
                and (
                    child["finished"]
                    or not params.get("turnId")
                    or child.get("turn_id") not in {None, params.get("turnId")}
                )
            )
        ):
            raise RuntimeError("Stale Codex server request rejected")
        if method == "item/tool/call":
            token = self._child_scope.set(
                child["parent_tool_use_id"] if child else None
            )
            try:
                return await self.invoker.invoke(
                    {
                        **params,
                        "agentScope": (
                            f"codex:{params['threadId']}:{params['turnId']}"
                            if child
                            else ""
                        ),
                    },
                    agent=get_agent("general") if child else self.agent,
                    mode=self.mode,
                    opts=replace(self.opts, depth=self.opts.depth + 1)
                    if child
                    else self.opts,
                    model=self.model,
                    allowed=self.allowed,
                )
            finally:
                self._child_scope.reset(token)
        if method == "mcpServer/elicitation/request":
            return {"action": "decline"}  # No automatic consent to native MCP prompts.
        if method.endswith("/requestApproval"):
            return {"decision": "decline"}
        # Built-in user questions cannot represent OpenCuria's persistent gates.
        # Only the managed question tool is advertised/accepted.
        raise RuntimeError("Use an authorized OpenCuria managed tool instead")

    async def _authorize_read(self, path: str) -> bool:
        """Apply current tool read policy before hydrating user media."""
        decision = self.invoker._decide(self.agent, "read", path, self.mode)
        if decision == "allow":
            return True
        if decision == "deny":
            return False
        return await self.invoker._resolve_ask(
            tool_name="read",
            action=path,
            title=f"Read {path}",
            call_id=f"media-{uuid.uuid4()}",
            step=1,
            doom_loop=False,
            opts=self.opts,
        )

    async def _steer(self, rpc: CodexProtocol) -> None:
        """Deliver reserved steering messages only after upstream acceptance."""
        channel = self.opts.steering
        if channel is None:
            return
        while not self.terminal.is_set():
            # Do not call next()/take(): those mark delivery BEFORE acceptance.
            # Peek public pending(), then withdraw and deliver only on RPC ACK.
            pending = channel.pending()
            if not pending:
                await asyncio.sleep(0.05)
                continue
            entry = channel.reserve(pending[0].id)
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
                    timeout=15,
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
        if mode not in {"plan", "build"} or not prompt.strip():
            raise ValueError("Codex requires a prompt and build|plan mode")
        self.opts, self.agent, self.model, self.mode = (
            opts,
            get_agent(agent_name),
            model,
            mode,
        )
        if self.agent.name == "computeruse" or self.agent.mode == "hidden":
            raise ValueError("Codex does not support computeruse or hidden agents")
        if opts.depth < 0 or opts.depth > opts.max_depth:
            raise ValueError("Codex subagent depth exceeded")
        provider = codex_provider(model, self.engine_state)
        if provider != self.auth.provider_id:
            raise ValueError("Codex account and model provider mismatch")
        if self.engine_state.get("codex_dirty"):
            raise CodexRecoveryError(
                "Codex previous execution was not checkpointed. "
                "Workspace effects may remain; fork or start a new conversation."
            )
        home = home_for(opts.session_id)
        cwd = sanitize_exec_workdir(opts.cwd)
        guest = guest_of(self.accessor)
        # JSON-RPC payloads reach native Codex unconverted: send its own cwd.
        native_cwd = guest.to_native_path(cwd)
        opts.once_approved = set()
        self.terminal = asyncio.Event()
        self.turn_ready = asyncio.Event()
        self.turn_id = ""
        self.status = None
        self._stopping = False
        self._owner_released = False
        self.invoker.seen.clear()
        schemas = self.invoker.schemas(self.agent, mode, opts)
        plan = plan_tools(
            self.tools,
            schemas,
            engine_state=self.engine_state,
            resumed=bool(self.external_session_id),
            session_id=opts.session_id,
        )
        self.allowed = plan.allowed
        self.native_managed_tools = plan.native_managed_tools
        self.mcp_calls.reset()
        # Native YOLO tools cannot consult arbitrary OpenCuria per-call rules.
        # With any explicit policy layer, disable native shell and keep native
        # edits read-only; managed tools retain the exact common evaluator.
        restricted = bool(
            self.evaluator
            and (
                self.evaluator._global or self.evaluator._agent or self.evaluator._modes
            )
        )
        readonly = (
            self.agent.name in {"plan", "explore"}
            or (self.agent.name == "build" and mode == "plan")
            or restricted
        )
        settings, provider_name, wire_model = runtime_settings(
            self.auth, model, readonly=readonly, native_shell=guest.native_shell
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
        binary = await self.accessor.ensure_runtime_artifact(
            "codex-agent", CODEX_VERSION
        )
        if isinstance(binary, dict):
            binary = binary.get("path")
        if (
            not isinstance(binary, str)
            or not binary.startswith("/")
            or not binary.endswith(guest.executable_suffix)
        ):
            raise ValueError("Codex provisioner returned an invalid binary path")
        lease = DesktopLease(
            self.accessor,
            kind="agent",
            owner_id=str(uuid.UUID(opts.session_id)),
            on_failure=asyncio.current_task().cancel,
        )
        server = CodexAppServer(self.accessor, lease, self._server_request)
        rpc = steer = None
        error = None
        result = None
        self.projector = self._create_projector()
        # Later snapshots are absolute thread totals: resumed history is the
        # turn's usage baseline.
        self.stream = self._create_stream(
            self.engine_state.get("codex_usage_total") or {}
        )
        try:
            await lease.reserve()
            await self._owner(lease, "reserved")
            await prepare_home(
                self.accessor,
                home,
                store=self.session_store,
                external_id=self.external_session_id,
                generation=self.engine_state.get("codex_generation"),
                skills=opts.skills,
            )
            await server.start_relays(plan, self._invoke_managed_mcp, cwd, settings)
            config = "\n".join(
                f"{key} = {_toml(value)}" for key, value in settings.items()
            )
            await state_action(
                self.accessor,
                "config",
                home,
                base64.b64encode(config.encode()).decode(),
            )
            # Empty external ID means a state-only owner-fenced update before
            # the first launch. Execution must not manufacture a thread binding.
            await self._bind(
                provider_id=provider,
                codex_dirty=True,
                codex_tools=plan.fingerprint,
                codex_dynamic_tools=plan.thread_dynamic,
            )
            rpc = await server.launch(
                runtime_argv(binary, settings),
                cwd,
                {"CODEX_HOME": home, **self.auth.secret_env},
                self.auth,
            )
            params = {
                "model": wire_model,
                "modelProvider": provider_name,
                "cwd": native_cwd,
                "approvalPolicy": "never",
                "sandbox": "read-only" if readonly else "danger-full-access",
                "config": settings,
                "developerInstructions": instructions,
                "runtimeWorkspaceRoots": [native_cwd],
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
                        "dynamicTools": plan.dynamic_schemas,
                        "historyMode": "paginated",
                    },
                )
            thread = response["thread"]
            self.thread_id = str(uuid.UUID(thread["id"]))
            await self._bind(
                provider_id=provider,
                codex_dirty=True,
                codex_tools=plan.fingerprint,
                codex_dynamic_tools=plan.thread_dynamic,
            )
            await self._send({"type": "step_start", "step": 1})
            response = await rpc.request(
                "turn/start",
                {
                    "threadId": self.thread_id,
                    "input": content,
                    "model": wire_model,
                    "effort": self.effort or None,
                    "approvalPolicy": "never",
                    "sandboxPolicy": {
                        "type": "readOnly" if readonly else "dangerFullAccess"
                    },
                    "cwd": native_cwd,
                },
            )
            self.turn_id = response["turn"]["id"]
            self.turn_ready.set()
            steer = asyncio.create_task(self._steer(rpc))
            while not self.terminal.is_set():
                await self._notification(await rpc.event())
                if steer.done():
                    steer.result()
            # Settle an in-flight steer ACK before ending the feed. Cancelling
            # it here could replay a message already accepted upstream.
            await asyncio.wait_for(asyncio.shield(steer), 16)
            if opts.steering:
                opts.steering.end_feed()
            result = RunResult(
                output=redact_text(self.stream.output(), self.secret_values),
                steps=1,
                usage=self.stream.usage,
                cost=0.0,
                finish_reason="aborted" if self.status == "interrupted" else "stop",
                metadata={
                    "harness_id": "codex",
                    "external_session_id": self.thread_id,
                    "cli_version": CODEX_VERSION,
                    "model": model,
                    "reasoning_effort": self.effort,
                    "context_sources": [],
                    "context_truncated": False,
                },
            )
        except BaseException as exc:
            error = exc
            self._stopping = isinstance(exc, asyncio.CancelledError)
            if (
                isinstance(exc, asyncio.CancelledError)
                and rpc
                and self.turn_id
                and not self.terminal.is_set()
            ):

                async def interrupt() -> None:
                    """Request interruption and briefly drain terminal notifications."""
                    try:
                        await rpc.request(
                            "turn/interrupt",
                            {"threadId": self.thread_id, "turnId": self.turn_id},
                            timeout=3,
                        )
                        async with asyncio.timeout(5):
                            while not self.terminal.is_set():
                                await self._notification(await rpc.event())
                    except Exception:
                        pass

                await _finish_cleanup(interrupt())
            if isinstance(exc, CodexProtocolError):
                detail = (
                    " (event buffer limit exceeded)"
                    if isinstance(exc, CodexEventBufferError)
                    else ""
                )
                raise CodexRecoveryError(
                    f"Codex protocol failed{detail}; execution was not checkpointed. "
                    "Workspace effects may remain; fork or start a new conversation."
                ) from None
            raise
        finally:

            async def cleanup() -> None:
                """Fence process death before taking and publishing a checkpoint."""
                if steer:
                    steer.cancel()
                    await asyncio.gather(steer, return_exceptions=True)
                # Capture protocol health before close deliberately marks it failed.
                # An uncertain RPC (including an in-flight steer) cannot certify a
                # fully observed turn, even if a terminal arrived earlier.
                interrupted_checkpoint = (
                    isinstance(error, asyncio.CancelledError)
                    and self.terminal.is_set()
                    and self.status in {"interrupted", "completed"}
                    and server.rpc is not None
                    and server.rpc.failure is None
                    and lease.healthy
                )
                callback_error = None
                try:
                    await asyncio.wait_for(self._owner(lease, "closing"), 5)
                except Exception as exc:
                    callback_error = exc
                transport_error = await server.close()
                # Runner release confirms all tree members dead even if EOF or
                # stream close itself failed. No snapshot precedes this fence.
                await asyncio.wait_for(lease.aclose(), 20)
                self._owner_released = True
                try:
                    await asyncio.wait_for(self._owner(lease, "released"), 5)
                except Exception as exc:
                    callback_error = callback_error or exc
                await asyncio.wait_for(self.invoker.finish_abandoned(), 3)
                await asyncio.wait_for(self.projector.finish(), 5)
                if callback_error and error is None:
                    raise callback_error
                if (error is None and result is not None) or (
                    interrupted_checkpoint
                    and callback_error is None
                    and transport_error is None
                ):
                    generation = str(uuid.uuid4())
                    if self.session_store is not None:
                        snapshot = await capture(self.accessor, home)
                        await self.session_store.save(
                            self.thread_id, generation, snapshot
                        )
                    await self._bind(
                        codex_dirty=False,
                        codex_generation=generation,
                        codex_usage_total=self.stream.usage_total,
                    )
                    self.external_session_id = self.thread_id
                    if error is not None:
                        return  # Preserve cancellation; do not invent a usage event.
                    await self._send(self.stream.step_finish_event())
                elif transport_error and error is None:
                    raise RuntimeError("Codex process cleanup unconfirmed")

            try:
                await _finish_cleanup(cleanup(), propagate_cancel=error is None)
            except BaseException:
                if error is None:
                    raise
        return result

    async def _notification(self, message: dict[str, Any]) -> None:
        """Map only current-turn notifications into canonical harness events."""
        method, params = message.get("method"), message.get("params", {})
        item = params.get("item") or {}
        if method == "item/started" and item.get("type") == "mcpToolCall":
            native = f"mcp__{item.get('server')}__{item.get('tool')}"
            if native in self.native_managed_tools:
                registered = next(
                    tool
                    for tool in self.tools.list()
                    if getattr(tool, "native_mcp_server", None) == item.get("server")
                    and getattr(tool, "original_name", None) == item.get("tool")
                )
                self.mcp_calls.observe(params, item["id"], registered.name)
        if params.get("threadId") != self.thread_id:
            await self.projector.child_notification(message)
            return
        turn = params.get("turn") or {}
        event_turn = params.get("turnId") or turn.get("id")
        if not self.turn_id or event_turn != self.turn_id or self.terminal.is_set():
            return
        if method == "turn/completed":
            for item in turn.get("items", []):
                await self.stream.item(item, completed=True)
            self.status = turn.get("status")
            self.terminal.set()
            if self.status not in {"completed", "interrupted"}:
                raise CodexRecoveryError(
                    "Codex turn failed; execution was not checkpointed. "
                    "Workspace effects may remain; fork or start a new conversation."
                )
        elif method == "turn/plan/updated":
            if self.opts.depth == 0:
                await self.stream.plan(params)
        else:
            await self.stream.notification(method, params)
