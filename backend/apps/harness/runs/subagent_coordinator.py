"""Subagent admission, delegation and result coordination."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, NotRequired, TypedDict, Unpack

import anyio
import structlog
from asgiref.sync import sync_to_async

from apps.harness.agents.effort_strategy import resolve_strategy_effort
from apps.harness.contracts.runs import NewSession, StartRunOptions
from apps.harness.engines.service import EngineCatalogService
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.providers.models_catalog import normalize_reasoning_effort
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.sessions.settings import SessionSettingsService
from apps.harness.tools.base import SubtaskLink, ToolContext, ToolError, ToolResult
from apps.harness.tools.subagents import (
    TASK_OUTPUT_MAX_CHARS,
    TaskArgs,
    build_task_result,
    validate_subagent_delegation,
)
from common.database_outages import outlast_outage_sync
from common.exceptions import AuthenticationError, NotFoundError
from common.task_stops import cancel_once

from .state import RunRegistry

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class SubagentCoordinatorPorts:
    """Explicit domain collaborators; no facade or sibling private state."""

    agent_configs_map: Callable[..., Any]
    catalog_efforts_for_model: Callable[..., Any]
    on_runner_event: Callable[..., Any]
    parent_stop_in_progress: Callable[..., Any]
    provider_turn_context: Callable[..., Any]
    create_session: Callable[..., Any]
    is_running: Callable[..., Any]
    messages: type[HarnessMessageRepository]
    run_registry: RunRegistry
    session_settings: SessionSettingsService
    sessions: type[HarnessSessionRepository]
    start_run: Callable[..., Any]


class SubagentScope(TypedDict):
    """The organization a child runs in and its agent configs, if preloaded."""

    #: Organization the child runs in (required).
    organization_id: uuid.UUID
    #: Preloaded agent configurations; absent or None: read on demand.
    agent_configs: NotRequired[dict[str, dict[str, Any]] | None]


@dataclass
class _Route:
    """Which agent, model and effort strategy a child runs with."""

    agent: str
    model: str
    override: str
    inherit: bool
    strategy: str
    fixed_effort: str
    codex_parent: bool

    @classmethod
    def from_config(
        cls,
        parent: HarnessSession,
        args: TaskArgs,
        ctx: ToolContext,
        configs: dict[str, dict[str, Any]],
    ) -> _Route:
        agent = (args.agent or args.subagent_type or "general").strip().lower()
        row = configs.get(agent, {})
        inherit = bool(row.get("inherit_model", True))
        override = (args.model_override or "").strip()
        fixed_model = "" if inherit else str(row.get("model") or "").strip()
        model = (override or fixed_model or ctx.model or parent.model or "").strip()
        if not model:
            raise ToolError("No model available for subagent run", tool="task")
        route = cls(
            agent=agent,
            model=model,
            override=override,
            inherit=inherit,
            strategy=str(row.get("effort_strategy") or "inherit").strip() or "inherit",
            fixed_effort="",
            codex_parent=getattr(parent, "harness_id", "native") == "codex",
        )
        route.fixed_effort = route.normalize_effort(str(row.get("effort") or ""))
        return route

    def normalize_effort(self, value: str) -> str:
        """Codex keeps its own effort names; native efforts are normalized."""
        if self.codex_parent:
            return (value or "").strip().lower()
        return normalize_reasoning_effort(value)


@dataclass(frozen=True)
class _Subtask:
    """The parent turn a child reports its subtask events to."""

    parent: HarnessSession
    parent_assistant: HarnessMessage
    subtask_id: str
    agent: str
    #: The call continues an earlier child.
    resumed: bool


class SubagentCoordinator:
    """Admit, run and report subagent children of a parent run."""

    def __init__(self, ports: SubagentCoordinatorPorts) -> None:
        self.ports = ports

    async def run_tool(
        self,
        *,
        parent: HarnessSession,
        args: TaskArgs,
        ctx: ToolContext,
        subtask_id: str,
        **scope: Unpack[SubagentScope],
    ) -> ToolResult:
        """Create a child session, run it to completion, return tool output.

        Model/effort routing comes from AgentConfig: custom mode uses the
        fixed config model/effort; inherit mode reuses the parent run model
        (``args.model_override`` always wins). Effort strategies
        lowest/medium/highest resolve against the catalog efforts of the
        inherited model; ``inherit`` reuses the parent reasoning effort.

        ``args.task_id`` resumes a previous child of the same parent
        (OpenCode parity): the follow-up prompt runs on the same child
        session with its persisted history instead of creating a fresh
        one. Unknown/missing ``task_id`` values fall back to a fresh
        child; foreign or busy children are rejected with ``ToolError``.
        A ``subagent_type`` mismatch on resume is ignored — the stored
        child agent keeps running.

        A call that already waited for its child in the worker its run came
        from goes on waiting for the same one.
        """
        link = ctx.subtask or SubtaskLink()
        if link.child_session_id:
            return await self._wait_again(parent, link, ctx)
        if ctx.depth >= ctx.max_depth:
            raise ToolError(
                f"Subagent depth limit reached (depth={ctx.depth}, "
                f"max_depth={ctx.max_depth}); nested task calls are not allowed.",
                tool="task",
            )
        organization_id = scope["organization_id"]
        configs = dict(
            scope.get("agent_configs") or {}
        ) or self.ports.agent_configs_map(organization_id)
        route = _Route.from_config(parent, args, ctx, configs)
        if route.codex_parent:
            route.model = await self._validated_codex_model(parent, route.model)
        parent_assistant = await self._parent_assistant(parent)
        child = await self._resolve_resume_child(parent, args.task_id)
        if child is not None:
            route.agent = (child.agent_name or route.agent).strip().lower() or "general"
        validate_subagent_delegation(parent.agent_name, route.agent)
        effort = await self._child_effort(parent, route, organization_id)
        subtask = _Subtask(
            parent, parent_assistant, subtask_id, route.agent, resumed=child is not None
        )
        if child is None:
            child = await sync_to_async(self.ports.create_session)(
                NewSession(
                    workspace_id=parent.workspace_id,
                    organization_id=parent.organization_id,
                    prompt=args.prompt,
                    agent_name=route.agent,
                    mode=parent.mode,
                    model=route.model,
                    reasoning_effort=effort,
                    title=args.description[:255],
                    parent_id=parent.id,
                    user_id=getattr(parent, "created_by_id", None),
                ),
            )
        else:
            child = await self._resume(parent, child, route)
        link.subtask_id, link.agent = subtask_id, route.agent
        link.resumed = subtask.resumed
        link.child_session_id = str(child.id)
        await self._announce_started(subtask, child, args.description)

        async def admit() -> HarnessMessage:
            answer: HarnessMessage = await self.ports.start_run(
                child,
                args.prompt,
                StartRunOptions(
                    organization_id=organization_id,
                    workspace_id=str(parent.workspace_id),
                    max_depth=ctx.max_depth,
                    user_id=self._run_user(parent),
                ),
            )
            link.message_id = str(answer.id)
            return answer

        return await self._finish_child(subtask, child, admit, ctx)

    async def _wait_again(
        self, parent: HarnessSession, link: SubtaskLink, ctx: ToolContext
    ) -> ToolResult:
        """Go on with a call whose child began in another worker."""
        parent_assistant = await self._parent_assistant(parent)
        child = await outlast_outage_sync(
            self.ports.sessions.get_by_id, uuid.UUID(link.child_session_id)
        )
        if child is None:
            raise ToolError("The subagent's chat was deleted", tool="task")
        return await self._finish_child(
            _Subtask(
                parent, parent_assistant, link.subtask_id, link.agent, link.resumed
            ),
            child,
            lambda: outlast_outage_sync(
                self.ports.messages.get_required, uuid.UUID(link.message_id)
            ),
            ctx,
        )

    async def _finish_child(
        self,
        subtask: _Subtask,
        child: HarnessSession,
        admit: Callable[[], Awaitable[HarnessMessage]],
        ctx: ToolContext,
    ) -> ToolResult:
        """Wait for the child's answer, report it and shape the call's result."""
        output = await self._run_child(subtask, child, admit)
        await self._announce_finished(subtask, child, "completed", output)
        return await build_task_result(
            str(child.id),
            output,
            ctx,
            agent=subtask.agent,
            metadata={
                "subtask_id": subtask.subtask_id,
                "child_session_id": str(child.id),
                "task_id": str(child.id),
                "agent": subtask.agent,
                "status": "completed",
                "resumed": subtask.resumed,
            },
        )

    def _run_user(self, parent: HarnessSession) -> int | None:
        """Return who started the parent's run: in a shared chat, any member."""
        user_id: int | None = self.ports.run_registry.get_context(str(parent.id)).get(
            "initiated_by_id"
        )
        return user_id

    async def _validated_codex_model(self, parent: HarnessSession, model: str) -> str:
        """Bind a Codex child to its parent's provider; tool errors on refusal."""
        try:
            validated, _ = await sync_to_async(
                self.ports.session_settings.validate_codex_config
            )(
                parent,
                model,
                "",
                account_ids=self.ports.provider_turn_context(parent).get("account_ids"),
            )
        except (ValueError, AuthenticationError, NotFoundError) as exc:
            raise ToolError(str(exc), tool="task") from exc
        return validated

    async def _parent_assistant(self, parent: HarnessSession) -> HarnessMessage:
        message_id = self.ports.run_registry.get_context(str(parent.id)).get(
            "message_id"
        )
        if not message_id:
            raise ToolError(
                "Parent assistant message missing for subagent run", tool="task"
            )
        return await outlast_outage_sync(self.ports.messages.get_required, message_id)

    async def _child_effort(
        self, parent: HarnessSession, route: _Route, organization_id: uuid.UUID
    ) -> str:
        """Resolve a fresh child's effort from its agent's effort strategy."""
        if not route.inherit:
            return route.fixed_effort
        if route.strategy not in ("lowest", "medium", "highest"):
            return route.normalize_effort(parent.reasoning_effort or "")
        context = self.ports.provider_turn_context(parent)
        if route.codex_parent:
            if parent.created_by_id is None:
                raise AuthenticationError("A user is required for Codex authorization")
            models = await sync_to_async(EngineCatalogService().list_models)(
                "codex",
                organization_id,
                parent.created_by_id,
                account_ids=context.get("account_ids"),
            )
            no_efforts: list[str] = []
            efforts = next(
                (list(m.reasoning_efforts) for m in models if m.id == route.model),
                no_efforts,
            )
        else:
            efforts = self.ports.catalog_efforts_for_model(
                organization_id,
                route.model,
                context.get("initiated_by_id"),
                dict(context.get("account_ids") or {}),
            )
        return resolve_strategy_effort(efforts, route.strategy)

    async def _resume(
        self, parent: HarnessSession, child: HarnessSession, route: _Route
    ) -> HarnessSession:
        """Keep the stored child routing; only ``model_override`` still wins."""
        if not route.override:
            if not (child.model or route.model or "").strip():
                raise ToolError("No model available for subagent run", tool="task")
            return child
        if route.codex_parent:
            await sync_to_async(self.ports.session_settings.validate_codex_config)(
                child,
                route.override,
                child.reasoning_effort,
                account_ids=self.ports.provider_turn_context(parent).get("account_ids"),
            )
        return await outlast_outage_sync(
            self.ports.sessions.set_model, child, route.override
        )

    async def _announce_started(
        self, subtask: _Subtask, child: HarnessSession, description: str
    ) -> None:
        await self.ports.on_runner_event(
            subtask.parent,
            subtask.parent_assistant,
            {
                "type": "subtask_started",
                "subtask_id": subtask.subtask_id,
                "child_session_id": str(child.id),
                "agent": subtask.agent,
                "description": description,
                "model": child.model or "",
                "reasoning_effort": child.reasoning_effort or "",
            },
        )

    async def _announce_finished(
        self, subtask: _Subtask, child: HarnessSession, status: str, summary: str
    ) -> None:
        await self.ports.on_runner_event(
            subtask.parent,
            subtask.parent_assistant,
            {
                "type": "subtask_finished",
                "subtask_id": subtask.subtask_id,
                "child_session_id": str(child.id),
                "agent": subtask.agent,
                "status": status,
                "summary": summary[:500],
            },
        )

    async def _run_child(
        self,
        subtask: _Subtask,
        child: HarnessSession,
        admit: Callable[[], Awaitable[HarnessMessage]],
    ) -> str:
        """Wait for the child's end and return its answer; failures become tool errors.

        *admit* starts the child or returns the answer it is working on.
        """
        assistant: HarnessMessage | None = None
        child_task: asyncio.Task[object] | None = None
        try:
            started = await admit()
            assistant = started
            child_task = self.ports.run_registry.get_task(str(child.id))
            if child_task is not None:
                await self._join_child(subtask.parent, child, child_task)
            # A stopped parent must not treat the child outcome as a tool
            # error the model can recover from by launching another subagent.
            if self.ports.parent_stop_in_progress(subtask.parent):
                raise asyncio.CancelledError()
            return await self._child_answer(started)
        except asyncio.CancelledError:
            error = await self._settle_cancelled_child(
                subtask, child, child_task, assistant
            )
            await self._announce_finished(subtask, child, "aborted", error)
            raise ToolError(
                f"Subagent '{subtask.agent}' failed (task_id: {child.id}): {error}",
                tool="task",
            ) from None
        except Exception as exc:
            # Tool boundary: every child failure becomes this tool's error.
            await self._announce_finished(subtask, child, "error", str(exc))
            raise ToolError(
                f"Subagent '{subtask.agent}' failed (task_id: {child.id}): {exc}",
                tool="task",
            ) from exc

    async def _join_child(
        self,
        parent: HarnessSession,
        child: HarnessSession,
        child_task: asyncio.Task[object],
    ) -> None:
        """Wait for the child's owner; both runs may leave this worker meanwhile."""
        registry = self.ports.run_registry
        # Cancel execution explicitly later, not an already-settling owner.
        settled = asyncio.shield(child_task)
        tree = registry.get_tree(str(parent.id))
        if tree is not None and registry.get_tree(str(child.id)) is tree:
            await tree.gate.rest(settled)
        else:
            await settled

    async def _child_answer(self, assistant: HarnessMessage) -> str:
        assistant = await outlast_outage_sync(
            self.ports.messages.get_required, assistant.id
        )
        output = assistant.content or ""
        if assistant.finish in ("error", "aborted"):
            error = assistant.error or "Subagent run interrupted"
            if output:
                error += "\n\nPartial output:\n" + output[:TASK_OUTPUT_MAX_CHARS]
            raise ToolError(error, tool="task")
        return output

    async def _settle_cancelled_child(
        self,
        subtask: _Subtask,
        child: HarnessSession,
        child_task: asyncio.Task[object] | None,
        assistant: HarnessMessage | None,
    ) -> str:
        """Join the cancelled child's owners; return why it ended.

        Re-raises the cancellation when it belongs to this tool task or the
        parent run: awaiting a cancelled child does not cancel this tool task,
        only cancellation of the waiting task or parent stops the whole run.
        """
        key = str(child.id)
        tracked = child_task or self.ports.run_registry.get_task(key)
        if tracked is not None and not tracked.done():
            if not self.ports.run_registry.finalizing(key):
                cancel_once(tracked)
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({tracked})
        # A task cancelled before entry installs a replacement finalizer.
        # Await that owner without cancelling it before reading its outcome.
        finalizer = self.ports.run_registry.get_task(key)
        if finalizer is not None and finalizer is not tracked:
            with anyio.CancelScope(shield=True):
                while not finalizer.done():
                    # A parent stop can arrive while this child is already
                    # settling. Finish the join before propagating it below.
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.shield(finalizer)
        if self._stop_owns_cancellation(subtask.parent):
            raise asyncio.CancelledError
        log.warning(
            "harness_subagent_interrupted",
            session_id=str(subtask.parent.id),
            child_session_id=key,
            subtask_id=subtask.subtask_id,
            agent=subtask.agent,
            phase="startup" if assistant is None else "run",
        )
        if assistant is None:
            return "Subagent run aborted"
        await outlast_outage_sync(self.ports.messages.refresh, assistant)
        error = assistant.error or "Subagent run aborted"
        if assistant.content:
            error += "\n\nPartial output:\n" + assistant.content[:TASK_OUTPUT_MAX_CHARS]
        return error

    def _stop_owns_cancellation(self, parent: HarnessSession) -> bool:
        current = asyncio.current_task()
        parent_task = self.ports.run_registry.get_task(str(parent.id))
        return (
            (current is not None and bool(current.cancelling()))
            or self.ports.run_registry.is_aborted(str(parent.id))
            or (parent_task is not None and bool(parent_task.cancelling()))
        )

    async def _resolve_resume_child(
        self, parent: HarnessSession, task_id: str | None
    ) -> HarnessSession | None:
        """Return the resumable child for *task_id* or ``None`` for fresh.

        A child resumes only when it exists and belongs to the same
        parent, workspace, and organization. Foreign or busy children
        are rejected so one parent can neither hijack nor queue onto
        another parent's subagent (sequential resume only, no
        update-while-running).
        """
        raw = (task_id or "").strip()
        if not raw:
            return None
        try:
            child_id = uuid.UUID(raw)
        except (ValueError, TypeError, AttributeError):
            return None
        child = await outlast_outage_sync(self.ports.sessions.get_by_id, child_id)
        if child is None:
            # OpenCode parity: an unknown task_id starts a fresh child.
            return None
        if (
            child.parent_id != parent.id
            or child.workspace_id != parent.workspace_id
            or child.organization_id != parent.organization_id
        ):
            raise ToolError(
                f"task_id '{raw}' does not belong to this session",
                tool="task",
            )
        if self.ports.is_running(child.id):
            raise ToolError(
                f"Subagent '{raw}' is still running; wait for it to finish "
                "before resuming it",
                tool="task",
            )
        return child
