"""Project subagents of external engines (Claude, Codex) into child sessions.

External CLIs run their subagents inside the root process. Their task
notifications become persisted OpenCuria child sessions so the subagent
transcript is visible and settles together with the root run.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import structlog
from asgiref.sync import sync_to_async

from apps.harness.models.sessions import (
    HarnessMessage,
    HarnessSession,
    HarnessSessionStatus,
)
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.state import RunRegistry
from apps.harness.runs.timeline import RunTimeline

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class ExternalChildProjectionPorts:
    """Run ownership, persistence and event recording collaborators."""

    drop_run_tracking: Callable[[str], None]
    messages: type[HarnessMessageRepository]
    on_runner_event: Callable[..., Awaitable[None]]
    run_registry: RunRegistry
    sessions: type[HarnessSessionRepository]
    timeline: RunTimeline
    user_abort_requested: Callable[[HarnessSession], bool]


class ExternalChildProjection:
    """Persist subagents an external engine runs internally as child sessions."""

    def __init__(self, ports: ExternalChildProjectionPorts) -> None:
        self.ports = ports

    async def on_root_event(
        self, session: HarnessSession, assistant: HarnessMessage, event: dict[str, Any]
    ) -> None:
        """Project native task notifications to persisted OpenCuria child sessions."""
        if event.get("type") == "subtask_started":
            content = str(event.get("description") or "")
            engine_meta: dict[str, Any] = {}
            # Without a prompt the description is the task; an explicit null
            # means upstream did not expose the delegated instructions.
            if "prompt" in event:
                prompt = event["prompt"]
                available = isinstance(prompt, str) and bool(prompt.strip())
                content = (
                    prompt
                    if available
                    else "The agent did not provide readable task instructions "
                    "for this subagent."
                )
                engine_meta["delegation"] = {
                    "prompt_available": available,
                    "agent_path": str(event.get("agent_path") or ""),
                }
            raw_agent = str(event.get("agent") or "general").strip().lower()
            agent = "explore" if raw_agent in {"explore", "explorer"} else "general"
            child = await sync_to_async(
                self.ports.sessions.create, thread_sensitive=True
            )(
                workspace_id=session.workspace_id,
                organization_id=session.organization_id,
                title=str(event.get("description") or agent)[:255],
                mode=session.mode,
                agent_name=agent,
                model=str(event.get("model") or session.model or "sonnet"),
                reasoning_effort=str(
                    event.get("reasoning_effort") or session.reasoning_effort or "high"
                ),
                parent_id=session.id,
                harness_id=session.harness_id,
                created_by_id=getattr(session, "created_by_id", None),
            )
            child_user = await sync_to_async(
                self.ports.messages.create, thread_sensitive=True
            )(
                session_id=child.id,
                role="user",
                content=content,
                engine_meta=engine_meta,
                harness_id=session.harness_id,
            )
            child_assistant = await sync_to_async(
                self.ports.messages.create, thread_sensitive=True
            )(
                session_id=child.id,
                role="assistant",
                content="",
                model=child.model,
                reasoning_effort=child.reasoning_effort or "high",
                provider=session.harness_id,
                harness_id=session.harness_id,
            )
            child_key = str(child.id)
            self.ports.run_registry.attach_context(
                child_key,
                {
                    "session_id": child_key,
                    "message_id": str(child_assistant.id),
                    "user_message_id": str(child_user.id),
                    "text_part_id": None,
                    "reasoning_part_id": None,
                    "tool_parts": {},
                    "step_parts": {},
                    "subtask_parts": {},
                    "external_projection": True,
                    "external_parent_session_id": str(session.id),
                    "external_parent_message_id": str(assistant.id),
                },
            )
            await sync_to_async(self.ports.sessions.mark_status)(
                child, HarnessSessionStatus.BUSY
            )
            root_context = self.ports.run_registry.get_context(str(session.id))
            root_context.setdefault("external_children", {})[
                str(event.get("subtask_id", ""))
            ] = {
                "parent_call_id": str(event.get("parent_tool_use_id", "")),
                "session": child,
                "assistant": child_assistant,
                "agent": agent,
                "subtask_id": str(event.get("subtask_id", "")),
            }
            event = {**event, "agent": agent, "child_session_id": child_key}
        elif event.get("type") == "subtask_finished":
            child_ctx = self._child_for_event(session, event)
            if child_ctx is not None:
                await self._finish_child(child_ctx, event)
                event = {**event, "child_session_id": str(child_ctx["session"].id)}
        await self.ports.on_runner_event(session, assistant, event)

    def _child_for_event(
        self, session: HarnessSession, event: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Find a projected child by task id or parent tool-use id."""
        children = self.ports.run_registry.get_context(str(session.id)).get(
            "external_children", {}
        )
        task_id = str(event.get("subtask_id", ""))
        if task_id in children:
            return children[task_id]
        call_id = str(event.get("parent_tool_use_id", ""))
        return next(
            (
                item
                for item in children.values()
                if item.get("parent_call_id") == call_id
            ),
            None,
        )

    async def on_child_event(
        self, root_key: str, parent_call_id: str, event: dict[str, Any]
    ) -> None:
        """Persist native-forwarded child events into their own message timeline."""
        root_context = self.ports.run_registry.get_context(root_key)
        children = root_context.get("external_children", {})
        child_ctx = next(
            (
                item
                for item in children.values()
                if item.get("parent_call_id") == parent_call_id
            ),
            None,
        )
        if child_ctx is None:
            return
        await self.ports.on_runner_event(
            child_ctx["session"], child_ctx["assistant"], event
        )

    async def _finish_child(
        self, child_ctx: dict[str, Any], event: dict[str, Any]
    ) -> None:
        """Settle a native subagent transcript without duplicating root text."""
        session = child_ctx["session"]
        assistant = child_ctx["assistant"]
        status = str(event.get("status") or "completed")
        await self.ports.timeline.settle_stream(session)
        await sync_to_async(self.ports.messages.refresh, thread_sensitive=True)(
            assistant
        )
        if not assistant.content and event.get("summary"):
            text = str(event["summary"])
            await sync_to_async(self.ports.messages.append_content)(assistant, text)
            await self.ports.timeline.append_tail_text(session, assistant, text)
        await sync_to_async(self.ports.messages.complete)(
            assistant,
            finish=(
                "stop"
                if status == "completed"
                else "aborted"
                if status == "aborted"
                else "error"
            ),
            error=""
            if status == "completed"
            else str(event.get("summary") or "Subagent ended"),
        )
        if status != "completed":
            await self.ports.timeline.fail_open_parts(
                assistant,
                state="error",
                output=str(event.get("summary") or "Subagent ended"),
                session=session,
            )
        else:
            await self.ports.timeline.settle_open_stream_parts(assistant)
        await sync_to_async(self.ports.sessions.mark_status)(
            session, HarnessSessionStatus.IDLE
        )
        child_ctx["finished"] = True
        self.ports.drop_run_tracking(str(session.id))

    def forget_children(self, root_key: str) -> None:
        """Drop the children of a run another worker took over, as they are."""
        children = self.ports.run_registry.get_context(root_key).get(
            "external_children", {}
        )
        for child_ctx in children.values():
            self.ports.drop_run_tracking(str(child_ctx["session"].id))

    async def finalize_children(self, session: HarnessSession) -> None:
        """Close any child projections left open by a cancelled native stream."""
        children = self.ports.run_registry.get_context(str(session.id)).get(
            "external_children", {}
        )
        for child_ctx in children.values():
            if child_ctx.get("finished"):
                continue
            try:
                await self._finish_child(
                    child_ctx,
                    {
                        "status": "aborted"
                        if self.ports.user_abort_requested(session)
                        else "error",
                        "summary": "Parent external run ended",
                    },
                )
            except Exception:
                # Boundary: one broken child must not keep the others open.
                log.warning(
                    "external_child_projection_finalize_failed",
                    child_session_id=str(child_ctx["session"].id),
                    exc_info=True,
                    secret_safe=True,
                )
