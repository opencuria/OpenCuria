"""Provider-independent permission gating and execution for registered tools."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

import structlog
from asgiref.sync import sync_to_async
from django.db import DatabaseError

from apps.harness.access.base import HARNESS_WORKSPACE_ROOT, WorkspaceAccessor
from apps.harness.access.guest import LINUX_GUEST, GuestPlatform, guest_of
from apps.harness.agents.definitions import AgentDefinition
from apps.harness.constants import DEFAULT_MAX_DEPTH
from apps.harness.media.attachments import build_tool_message_content
from apps.harness.permissions.evaluator import (
    ASK,
    DEFAULT_GLOBAL_RULES,
    DENY,
    PermissionEvaluator,
    combine_decisions,
)
from apps.harness.permissions.scopes import permission_display_action
from apps.harness.permissions.vocabulary import APPROVAL_ANSWERS
from apps.harness.providers.base import LLMMessage, ToolSchema
from apps.harness.todos.service import TodoService

from .base import (
    SubtaskLink,
    Tool,
    ToolContext,
    ToolError,
    ToolRegistry,
    ToolResult,
)
from .shell import detect_external_directory, shell_permission_action

if TYPE_CHECKING:
    from apps.harness.contracts.engine import RunOptions

log = structlog.get_logger(__name__)
EXTERNAL_PATH_TOOLS = frozenset({"bash", "process_start"})
TOOL_ERROR_ARGS_SNIPPET = 500

#: Tools whose permission action is one argument, and that argument.
_ACTION_ARGUMENTS = {
    "read": "path",
    "edit": "path",
    "write": "path",
    "list": "path",
    "webfetch": "url",
    "task": "description",
}

#: Reserved permission rules that replace a tool's own rules for one call.
ReservedRule = Literal["doom_loop", "external_directory"]


@dataclass
class PendingToolCall:
    """One accumulated tool call for the current step and how far it got.

    A call that its run takes along to another worker goes on where it was: an
    approved one is not asked for again, a started one is not announced again.
    """

    call_id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str = ""
    queued_id: str = ""
    #: The call repeats itself; only the user can let it pass.
    doom_loop: bool = False
    title: str = ""
    #: The user was asked for this call.
    asked: bool = False
    approved: bool = False
    #: The call was announced as running; only waiting tools leave in this state.
    started: bool = False
    subtask: SubtaskLink = field(default_factory=SubtaskLink)


@dataclass
class ToolCallOutcome:
    """Result of dispatching one tool call in a step."""

    message: LLMMessage
    result: ToolResult | None = None


@dataclass(frozen=True)
class PermissionAsk:
    """An ``ask`` gate for one tool action, resolved by the user or the run."""

    tool_name: str
    action: str
    title: str
    call_id: str
    doom_loop: bool = False
    #: The worker the run came from asked already; its request counts.
    repeated: bool = False


@dataclass(frozen=True)
class DispatchScope:
    """The run a tool call executes in: context, role, mode and depth."""

    ctx: ToolContext
    agent: AgentDefinition
    mode: str
    opts: RunOptions
    depth: int = 0
    max_depth: int = DEFAULT_MAX_DEPTH


def _action_for_tool(
    tool_name: str,
    args: dict[str, Any],
    *,
    cwd: str = HARNESS_WORKSPACE_ROOT,
    guest: GuestPlatform = LINUX_GUEST,
) -> str:
    """Derive the permission action string for a tool invocation.

    Shell actions include a non-default working directory and environment
    (see :func:`~.shell.shell_permission_action`). MCP tools never derive
    the action from args: raw call values may carry user secrets and must
    never reach the permission UI/DB (the dispatcher substitutes the tool's
    ``original_name``).
    """
    key = (tool_name or "").strip().lower()
    if key in EXTERNAL_PATH_TOOLS:
        return shell_permission_action(args, cwd=cwd, guest=guest)
    if key in ("glob", "grep"):
        path = str(args.get("path", "") or "")
        pattern = str(args.get("pattern", "") or "")
        return path or pattern
    argument = _ACTION_ARGUMENTS.get(key)
    return str(args.get(argument, "")) if argument else ""


def _action_for_registered_tool(tool: Tool[Any], tool_name: str) -> str:
    """Return the permission action for an already-registered tool.

    MCP tools report their original MCP tool name; everything else
    reports no action (never raw args).
    """
    original = str(getattr(tool, "original_name", "") or "").strip()
    if original and str(tool_name or "").strip().lower().startswith("mcp_"):
        return original
    return ""


def approval_action(action: str, reason: str) -> str:
    """Permission action of a call its tool wants approved: action and reason.

    The reason names what the call does, so a remembered approval only
    covers calls that do the same thing.
    """
    return f"{action}: {reason}" if action else reason


def approval_title(title: str, reason: str) -> str:
    """Permission title of a call its tool wants approved."""
    return f"{title}: {reason}"[:240]


def _detect_external_directory(
    tool_name: str, action: str, guest: GuestPlatform = LINUX_GUEST
) -> bool:
    """Return True when a shell action (directory included) leaves /workspace."""
    key = (tool_name or "").strip().lower()
    if key not in EXTERNAL_PATH_TOOLS:
        return False
    return detect_external_directory(action, guest)


def _with_args(message: str, call: PendingToolCall) -> str:
    """Append the raw tool arguments (truncated) to an error message."""
    raw = (call.raw_arguments or "").strip()
    if not raw:
        return message
    return f"{message} (args: {raw[:TOOL_ERROR_ARGS_SNIPPET]})"


async def _todos_payload(ctx: ToolContext) -> list[dict[str, Any]]:
    """Best-effort todo list for the ``todo_updated`` event."""
    try:
        stored = await sync_to_async(TodoService().list)(ctx.session_id)
    except (DatabaseError, ValueError):
        log.warning(
            "todo_event_unavailable",
            session_id=ctx.session_id,
            exc_info=True,
            secret_safe=True,
        )
        return []
    return stored.payload()


class AuthorizedToolDispatcher:
    """Execute tools under current role, depth and global permission policy.

    Provider engines supply the registry, workspace and event sink; no model
    adapter or native inference loop is required to authorize an invocation.
    """

    def __init__(
        self,
        *,
        tools: ToolRegistry,
        accessor: WorkspaceAccessor | None,
        emit: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        evaluator: PermissionEvaluator | None = None,
    ) -> None:
        """Configure provider-independent tool execution dependencies."""
        self._log = log
        self.tools = tools
        self.accessor = accessor
        self.evaluator = evaluator or PermissionEvaluator(
            global_rules=dict(DEFAULT_GLOBAL_RULES)
        )
        self._emit = emit or self._noop_emit

    @staticmethod
    async def _noop_emit(event: dict[str, Any]) -> None:
        """Drop events when no sink was provided."""

    async def _send(self, event: dict[str, Any]) -> None:
        """Send an execution event to the engine-owned sink."""
        await self._emit(event)

    def _permission_log_action(self, action: str) -> str:
        """Project actions for diagnostic logs, never with a scope fingerprint.

        Engines may additionally redact secrets.
        """
        return permission_display_action(action)

    def _filtered_schemas(
        self, agent: AgentDefinition, mode: str, *, depth: int, max_depth: int
    ) -> list[ToolSchema]:
        """Return tool schemas excluding permission-denied tools.

        Depth filtering: ``task`` is withheld when
        ``depth >= max_depth`` and ``todowrite`` is withheld from any
        child run (``depth > 0``), mirroring OpenCode where subagents
        get no todowrite. Filtering happens before permission checks
        so nested tools never reach the provider.
        """
        policy = self.evaluator.for_agent(agent.permissions)
        schemas: list[ToolSchema] = []
        for tool in self.tools.list():
            key = tool.permission_key or tool.name
            tool_key = (tool.name or "").strip().lower()
            if tool_key == "task" and depth >= max_depth:
                continue
            if tool_key == "todowrite" and depth > 0:
                continue
            if policy.evaluate(key, "", mode=mode) == DENY:
                continue
            schemas.append(
                ToolSchema(
                    name=tool.name,
                    description=tool.description,
                    parameters=tool.parameters_schema(),
                )
            )
        return schemas

    def _decide(
        self,
        agent: AgentDefinition,
        tool_name: str,
        action: str,
        mode: str,
        *,
        reserved: ReservedRule | None = None,
    ) -> str:
        """Combine base and agent permission layers (deny wins).

        The permission *key* (not the tool name) is evaluated: ``write`` and
        ``list`` share keys with ``edit``/``read`` (see tools), so key-level
        rules apply to them as well. A *reserved* ``doom_loop`` rule replaces
        the tool's rules; ``external_directory`` only overrides when an
        explicit reserved-key rule exists, otherwise normal tool rules apply
        (paths outside /workspace are allowed by default).
        """
        key = self._permission_key(tool_name)
        policy = self.evaluator.for_agent(agent.permissions)
        if reserved == "doom_loop":
            return policy.evaluate(key, action, mode=mode, doom_loop=True)
        if reserved == "external_directory":
            return policy.evaluate(key, action, mode=mode, external_directory=True)
        decision = policy.evaluate(key, action, mode=mode)
        try:
            execution_tool = getattr(self.tools.get(tool_name), "execution_tool", False)
        except KeyError:
            execution_tool = False
        if mode == "plan" and execution_tool:
            decision = combine_decisions(decision, ASK)
        return decision

    def _permission_key(self, tool_name: str) -> str:
        """Return the permission key for *tool_name* (falls back to name)."""
        try:
            return self.tools.get(tool_name).permission_key or tool_name
        except KeyError:
            return tool_name

    async def _resolve_ask(self, ask: PermissionAsk, opts: RunOptions) -> bool:
        """Resolve an ``ask`` gate via ``on_permission`` (True = approved).

        Once-approved ``(tool, action)`` pairs cached on
        ``opts.once_approved`` return True without a callback. A fresh
        ``once``/``allow``/``yes`` response is cached; ``always`` flows
        through the allowlist/service untouched. Auto-denies when no
        callback is configured (unless ``auto_approve``). An optional
        positive ``permission_timeout`` still auto-denies; otherwise
        the loop waits until resolve or abort. A *repeated* ask goes on with
        its own request, which would stay open otherwise.
        """
        tool_name, action = ask.tool_name, ask.action
        if (tool_name, action) in opts.once_approved and not ask.repeated:
            self._log.info(
                "permission_once_cached",
                tool=tool_name,
                action=self._permission_log_action(action),
            )
            return True
        if opts.auto_approve:
            self._log.info(
                "permission_auto_approved",
                tool=tool_name,
                action=self._permission_log_action(action),
            )
            return True
        callback = opts.on_permission
        if callback is None:
            self._log.info("permission_auto_denied_no_callback", tool=tool_name)
            return False
        self._log.info(
            "permission_ask_pending",
            tool=tool_name,
            action=self._permission_log_action(action),
            session_id=opts.session_id,
        )
        pending = callback(
            tool=tool_name,
            action=action,
            title=ask.title,
            call_id=ask.call_id,
            key="doom_loop" if ask.doom_loop else "permission",
            repeated=ask.repeated,
        )
        timeout = opts.permission_timeout
        try:
            if timeout is not None and timeout > 0:
                response = await asyncio.wait_for(pending, timeout=timeout)
            else:
                response = await pending
        except TimeoutError:
            self._log.warning("permission_timeout_auto_deny", tool=tool_name)
            return False
        normalized = str(response or "").strip().lower()
        approved = normalized in APPROVAL_ANSWERS
        if approved and normalized != "always":
            opts.once_approved.add((tool_name, action))
        return approved

    def _tool_error_outcome(
        self, call: PendingToolCall, content: str | list[dict[str, Any]]
    ) -> ToolCallOutcome:
        """Build a tool-role message for a rejected or failed call."""
        return ToolCallOutcome(
            message=LLMMessage(
                role="tool",
                content=content,
                tool_call_id=call.call_id,
            )
        )

    async def _send_tool_error(
        self, call: PendingToolCall, step: int, error: str
    ) -> None:
        """Tell the timeline that *call* failed with *error*."""
        await self._send(
            {
                "type": "tool_error",
                "step": step,
                "call_id": call.call_id,
                "queued_id": call.queued_id,
                "tool": call.name,
                "error": error,
            }
        )

    def _registered(self, name: str) -> Tool[Any] | None:
        """Return the tool registered as *name*, if any."""
        try:
            return self.tools.get(name)
        except KeyError:
            return None

    @staticmethod
    def _depth_refusal(
        call: PendingToolCall, scope: DispatchScope
    ) -> tuple[str, str] | None:
        """Return (event error, model content) when depth forbids *call*."""
        tool_key = (call.name or "").strip().lower()
        if tool_key == "task" and scope.depth >= scope.max_depth:
            limit = (
                f"Subagent depth limit reached (depth={scope.depth}, "
                f"max_depth={scope.max_depth})"
            )
            return (
                limit,
                "Subagent depth limit reached; nested task calls are not allowed.",
            )
        if tool_key == "todowrite" and scope.depth > 0:
            refusal = "todowrite is not available to subagents."
            return refusal, refusal
        return None

    async def _authorize(
        self,
        call: PendingToolCall,
        scope: DispatchScope,
        registered: Tool[Any] | None,
    ) -> tuple[bool, str]:
        """Gate *call* through permissions; return (approved, title)."""
        guest = guest_of(scope.ctx.accessor)
        action = _action_for_tool(
            call.name, call.arguments, cwd=scope.ctx.directory, guest=guest
        )
        if registered is not None:
            action = _action_for_registered_tool(registered, call.name) or action
        title = self._tool_title(call.name, call.arguments)
        reserved: ReservedRule | None = None
        if call.doom_loop:
            reserved = "doom_loop"
        elif _detect_external_directory(call.name, action, guest):
            reserved = "external_directory"
        decision = self._decide(
            scope.agent, call.name, action, scope.mode, reserved=reserved
        )
        if decision != DENY and registered is not None:
            reason = await registered.approval_reason(dict(call.arguments))
            if reason:
                decision = ASK
                action = approval_action(action, reason)
                title = approval_title(title, reason)
        self._log.debug(
            "permission_decision",
            tool=call.name,
            action=self._permission_log_action(action),
            decision=decision,
            agent=scope.agent.name,
            session_id=scope.opts.session_id,
        )
        # Who was asked before is waiting for that answer, whatever changed since.
        if not call.asked:
            if decision == DENY:
                return False, title
            if decision != ASK and not call.doom_loop:
                return True, title
        ask = PermissionAsk(
            call.name,
            action,
            title,
            call.call_id,
            doom_loop=call.doom_loop,
            repeated=call.asked,
        )
        call.asked = True
        approved = await self._resolve_ask(ask, scope.opts)
        return approved and decision != DENY, title

    async def _refused(
        self, call: PendingToolCall, scope: DispatchScope, step: int
    ) -> ToolCallOutcome | None:
        """Let *call* pass the depth limit and the permissions, or refuse it."""
        refusal = self._depth_refusal(call, scope)
        if refusal is not None:
            await self._send_tool_error(call, step, refusal[0])
            return self._tool_error_outcome(call, refusal[1])
        call.approved, call.title = await self._authorize(
            call, scope, self._registered(call.name)
        )
        if call.approved:
            return None
        reason = "doom-loop guard denied" if call.doom_loop else "denied by permissions"
        error = f"Permission {reason}: {call.title}"
        await self._send_tool_error(call, step, error)
        return self._tool_error_outcome(call, error)

    async def _dispatch_tool_call(
        self, call: PendingToolCall, scope: DispatchScope, *, step: int
    ) -> ToolCallOutcome:
        """Permission-gate and execute one tool call (safe to run concurrently).

        The run may leave this worker while the user is asked, right before the
        tool starts and while the tool itself only waits.
        """
        if not call.approved:
            refused = await self._refused(call, scope, step)
            if refused is not None:
                return refused
        await scope.opts.pause.clearance()
        repeated, call.started = call.started, True
        if not repeated:
            await self._send(
                {
                    "type": "tool_started",
                    "step": step,
                    "call_id": call.call_id,
                    "queued_id": call.queued_id,
                    "tool": call.name,
                    "title": call.title,
                    "arguments": call.raw_arguments,
                }
            )
        call_ctx = replace(
            scope.ctx, call_id=call.call_id, repeated=repeated, subtask=call.subtask
        )
        try:
            result = await self.tools.execute(call.name, call.arguments, call_ctx)
        except KeyError as exc:
            error = _with_args(f"Unknown tool '{call.name}': {exc}", call)
            await self._send_tool_error(call, step, error)
            return self._tool_error_outcome(call, error)
        except Exception as exc:
            # Tool boundary: any failure becomes a tool result the model sees.
            # A ToolError is the model-visible channel (routine, not logged);
            # anything else is logged without its text, which may quote
            # workspace output or file content.
            if not isinstance(exc, ToolError):
                log.warning(
                    "tool_execution_failed",
                    tool=call.name,
                    call_id=call.call_id,
                    exc_info=True,
                    secret_safe=True,
                )
            error = _with_args(f"Tool '{call.name}' failed: {exc}", call)
            await self._send_tool_error(call, step, error)
            return self._tool_error_outcome(
                call,
                exc.content
                if isinstance(exc, ToolError) and exc.content is not None
                else error,
            )
        await self._report_result(call, step, result, call_ctx)
        return ToolCallOutcome(
            # Images and PDFs become multimodal parts (see
            # build_tool_message_content): images as image_url, PDFs as
            # canonical file parts lowered per provider. The bytes also
            # travel via the tool_completed event into HarnessPart.meta.
            message=LLMMessage(
                role="tool",
                content=(
                    result.content
                    if result.content is not None and not result.truncated
                    else build_tool_message_content(result.output, result.attachments)
                ),
                tool_call_id=call.call_id,
            ),
            result=result,
        )

    async def _report_result(
        self,
        call: PendingToolCall,
        step: int,
        result: ToolResult,
        call_ctx: ToolContext,
    ) -> None:
        """Send the completion, patch and todo events of a finished call."""
        identity = {
            "step": step,
            "call_id": call.call_id,
            "queued_id": call.queued_id,
        }
        await self._send(
            {
                "type": "tool_completed",
                **identity,
                "tool": call.name,
                "output": result.output,
                "attachments": list(result.attachments or []),
            }
        )
        if result.metadata.get("unified_diff"):
            await self._send(
                {
                    "type": "patch",
                    **identity,
                    "tool": call.name,
                    "title": f"Patch {result.metadata.get('path', call.name)}",
                    "path": result.metadata.get("path", ""),
                    "unified_diff": result.metadata.get("unified_diff", ""),
                }
            )
        if (call.name or "").strip().lower() == "todowrite":
            await self._send(
                {
                    "type": "todo_updated",
                    **identity,
                    "todos": await _todos_payload(call_ctx),
                }
            )

    def _tool_title(self, tool_name: str, args: dict[str, Any]) -> str:
        """Best-effort human title for a tool invocation.

        Arguments the tool's schema rejects fall back to the tool name; the
        call itself reports the validation error when it runs.
        """
        tool = self._registered(tool_name)
        if tool is None:
            return tool_name
        try:
            return tool.title(tool.coerce_args(args))
        except (ValueError, ToolError):
            return tool_name
