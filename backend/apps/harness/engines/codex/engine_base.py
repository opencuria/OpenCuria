"""What one Codex turn reports and asks for while its app-server runs."""

from __future__ import annotations

import asyncio
import uuid
from contextvars import ContextVar
from dataclasses import replace
from functools import partial
from typing import Any

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.access.guest import guest_of
from apps.harness.agents.definitions import get_agent
from apps.harness.computer_use.desktop_leases import DesktopLease
from apps.harness.contracts.engine import RunOptions, RunResult
from apps.harness.contracts.steering import SteerEntry
from apps.harness.engines.shared.observers import EngineObservers
from apps.harness.mcp_client.scopes import close_desktop_agent_scope
from apps.harness.media.context import mcp_content_blocks
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.providers.base import LLMMessage
from apps.harness.redaction import redact_text, redact_value
from apps.harness.tools.base import ToolRegistry

from .auth import refresh_codex_auth
from .carry import CodexState
from .catalog import CODEX_VERSION
from .errors import BROKEN_OFF, CodexRecoveryError
from .events import CodexEventProjector
from .mcp_bridge import ManagedMcpCalls
from .media import image_attachments, user_input
from .protocol import CodexRefusedRequestError, Message
from .session_store import capture
from .tools import ManagedToolInvoker, NativeRelayTool, ToolCallScope
from .turn import CodexSession
from .turn_stream import CodexTurnStream, token_usage

#: What is known of a thread that is not used again.
FORGOTTEN: dict[str, object] = {"codex_generation": "", "codex_usage_total": {}}


def _accepts(
    params: Message, child: dict[str, Any] | None, *, thread_id: str, turn_id: str
) -> bool:
    """Return whether a server request belongs to the live root or child turn."""
    if child is None:
        return params.get("threadId") == thread_id and params.get("turnId") == turn_id
    turn = params.get("turnId")
    return not child["finished"] and bool(turn) and child.get("turn_id") in {None, turn}


class CodexEngineBase:
    """The state of a Codex turn, its events and the calls it makes back."""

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
        #: Whether Codex may have carried out anything of this turn.
        self._begun = False
        self.turn_id = ""
        self.status: str | None = None
        self.thread_id = self.external_session_id
        self._image_history: list[LLMMessage] = []
        #: Where another worker left the turn, if this one goes on with it.
        self._resumed: CodexState | None = None
        #: What the model is told when the turn goes on in the next one.
        self._note = ""
        self.terminal = asyncio.Event()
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
            resumed=self._resumed,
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
        """Publish what is known of the thread through the execution owner fence."""
        await self._publish_binding(self.thread_id, state)

    async def _forget_thread(self, *, broke_off: bool = False) -> None:
        """Let the next message begin a new thread, unless a checkpoint binds this one.

        The conversation goes on from the chat then, whatever happened here. After a
        turn that *broke_off* the model is told so.
        """
        await self._publish_binding("", {**FORGOTTEN, "codex_dirty": broke_off})

    async def _publish_binding(self, thread: str, state: dict[str, object]) -> None:
        metadata = {**self.engine_state, **state}
        if self.on_binding is None:
            if self.session_store is not None:
                raise RuntimeError(
                    "Durable Codex requires an owner-fenced binding callback"
                )
        else:
            await self.on_binding(thread, metadata)
        self.engine_state = metadata

    async def _owner(self, lease: DesktopLease, phase: str) -> None:
        """Publish a workspace-owner lifecycle transition."""
        if self.on_owner:
            await self.on_owner({**lease.owner, "owner_id": lease.owner_id}, phase)

    async def _server_request(self, method: str, params: Message) -> Message:
        """Handle only current-turn tools and exact-account credential refresh."""
        if method == "account/chatgptAuthTokens/refresh":
            return await self._refreshed_tokens(params)
        child = self.projector.children.get(str(params.get("threadId") or ""))
        if (
            not self.turn_id
            or self._stopping
            or self.terminal.is_set()
            or not _accepts(
                params, child, thread_id=self.thread_id, turn_id=self.turn_id
            )
        ):
            raise CodexRefusedRequestError("Stale Codex server request rejected")
        if method == "item/tool/call":
            return await self._call_managed_tool(params, child)
        if method == "mcpServer/elicitation/request":
            return {"action": "decline"}  # No automatic consent to native MCP prompts.
        if method.endswith("/requestApproval"):
            return {"decision": "decline"}
        # Built-in user questions cannot represent OpenCuria's persistent gates.
        # Only the managed question tool is advertised/accepted.
        raise CodexRefusedRequestError(
            "Use an authorized OpenCuria managed tool instead"
        )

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

    async def _message_input(self, entry: SteerEntry) -> list[dict[str, Any]]:
        """Turn a message of the running turn into input, with the files it names."""
        opts = replace(
            self.opts, history=self._image_history, message_skills=entry.skills
        )
        content = await user_input(
            entry.content, accessor=self.accessor, opts=opts, include_history=False
        )
        self._image_history.append(LLMMessage(role="user", content=entry.content))
        return content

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
        if not self.turn_id or self.terminal.is_set():
            return
        if event_turn != self.turn_id:
            reported = params.get("tokenUsage")
            if isinstance(reported, dict) and token_usage(reported.get("total")):
                # The total Codex resumed the thread with. It lacks responses that
                # an interrupt kept it from reporting.
                self.stream.count_from(reported["total"])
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
            raise CodexRecoveryError("Codex turn failed; " + BROKEN_OFF)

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
