"""Project a run's stream events onto the persisted chat timeline.

``RunTimeline`` turns runner stream events into ``HarnessPart`` rows and the
matching bounded live deltas (``harness.part_updated``, subtask and todo
events), and settles parts a run left open. It owns the cursors ``step_parts``
and ``subtask_parts`` of the run context and the run's :class:`StreamBuffer`,
whose text :class:`StreamParts` stores; tool calls are matched to their part by
:class:`ToolCallParts`. Run admission, abort, user gates and finalization stay
with ``HarnessService``.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

import anyio
import structlog
from asgiref.sync import sync_to_async
from django.db import DatabaseError

from apps.harness.media.tool_media import ToolMediaStore
from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.providers.base import Usage
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.todos.domain import TodoItem, TodoList
from apps.harness.todos.service import TodoService
from common.database_outages import outlast_outage_sync
from common.generated import realtime_frontend as frontend_events

from .stream_buffer import StreamBuffer, StreamChunk, StreamKind
from .stream_parts import StreamParts
from .tool_call_parts import ToolCallParts

log = structlog.get_logger(__name__)

FRONTEND_EVENT_PART = frontend_events.HARNESS_PART_UPDATED
FRONTEND_EVENT_TODO = frontend_events.HARNESS_TODO_UPDATED
FRONTEND_EVENT_SUBTASK_STARTED = frontend_events.HARNESS_SUBTASK_STARTED
FRONTEND_EVENT_SUBTASK_FINISHED = frontend_events.HARNESS_SUBTASK_FINISHED

#: Persists and publishes one runner event of a run's assistant turn.
_EventHandler = Callable[
    [HarnessSession, HarnessMessage, dict[str, Any]], Awaitable[None]
]

#: Frontend fan-out: ``(event, data, workspace_id)``.
FrontendEmit = Callable[
    [frontend_events.ServerEvent[Any], dict[str, Any], str], Awaitable[None]
]


def streamed_text(event: dict[str, Any]) -> tuple[StreamKind, str] | None:
    """Return the text *event* streams with its kind, if it is a text delta."""
    delta: dict[str, Any] = event.get("delta") or {}
    if event.get("type") != "part_updated" or len(delta) != 1:
        return None
    if "text" in delta:
        return "text", str(delta["text"] or "")
    if "reasoning" in delta:
        return "reasoning", str(delta["reasoning"] or "")
    return None


def _socket_text(value: object, *, limit: int) -> str:
    """Bound runner-controlled text included in a live socket projection."""
    return str(value or "")[:limit]


def _tool_socket_identity(
    event: dict[str, Any], part: HarnessPart, *, state: str
) -> dict[str, str]:
    """Project a tool event to identifiers and a small display title only."""
    return {
        "tool": _socket_text(
            event.get("tool") or (part.input or {}).get("tool", ""), limit=100
        ),
        "title": _socket_text(event.get("title") or part.title, limit=240),
        "call_id": _socket_text(event.get("call_id") or part.call_id, limit=255),
        "state": state,
    }


def _part_display(part: HarnessPart | None) -> dict[str, Any]:
    """Return the part's bounded display preview for a live delta, if any."""
    return {"display": dict(part.display or {})} if part is not None else {}


def tail_remainder(existing: str, tail: str) -> str:
    """Return the genuinely-new suffix of a runner final ``output``.

    Streaming already appended every text delta to the message, so the
    final ``output`` is the full assembled answer: appending it blindly
    duplicates content (content-only drift). Exact suffix/prefix overlaps
    return ``""``; only a true remainder is returned for persistence.
    """
    existing = existing or ""
    tail = tail or ""
    if not tail:
        return ""
    if not existing:
        return tail
    if existing.endswith(tail):
        return ""
    if tail.startswith(existing):
        return tail[len(existing) :]
    if existing.startswith(tail):
        return ""
    # A divergent final string is not a suffix of the streamed response.
    # Appending it would duplicate or scramble the answer; the persisted
    # deltas remain authoritative instead.
    return ""


class RunTimeline:
    """Persist runner stream events as timeline parts and publish live deltas."""

    def __init__(
        self,
        *,
        messages: type[HarnessMessageRepository],
        parts: type[HarnessPartRepository],
        run_context: Callable[[str], dict[str, Any]],
        emit: FrontendEmit,
        media: ToolMediaStore,
    ) -> None:
        """Bind repositories, run-context lookup, media store and fan-out.

        ``run_context`` returns the mutable context of the session's live run,
        or a throwaway empty dict once the run is no longer tracked.
        """
        self.messages = messages
        self.parts = parts
        self._run_context = run_context
        self._emit = emit
        self.stream_parts = StreamParts(
            messages=messages, parts=parts, run_context=run_context
        )
        self.tool_calls = ToolCallParts(
            parts=parts, run_context=run_context, media=media
        )
        self._handlers: dict[str, _EventHandler] = {
            "part_updated": self._on_part_updated,
            "tool_queued": self._on_tool_announced,
            "tool_started": self._on_tool_announced,
            "step_start": self._on_step_start,
            "step_finish": self._record_step_finish,
            "tool_completed": self._on_tool_completed,
            "tool_error": self._on_tool_error,
            "retry_scheduled": self._on_retry,
            "retry_attempt": self._on_retry,
            "todo_updated": self._on_todos,
            "subtask_started": self._record_subtask_started,
            "subtask_finished": self._on_subtask_finished,
            "patch": self._on_patch,
            "compaction": self._on_compaction,
        }

    async def record(
        self,
        session: HarnessSession,
        assistant: HarnessMessage,
        event: dict[str, Any],
    ) -> None:
        """Persist a runner streaming event and forward it to frontend.

        Contract shared by the runner, persisted parts, and frontend:

        - every ``harness.part_updated`` payload carries ``message_id``
          (the current assistant shell) so live deltas route to the right
          turn; text/reasoning deltas additionally carry the persisted
          ``part_id`` of the running stream part.
        - ``harness.subtask_started/finished`` carry ``message_id`` too.
        - ``harness.session_status`` busy/idle carries ``message_id`` of the
          *current* assistant (see ``runs.events.session_status_payload``).
        - provider-position handling: the runner emits
          ``tool_queued`` ``{type, step, call_id, tool, title, arguments}``
          in observed order. We persist all tool details, but live
          ``delta.tool_started`` contains only bounded tool/title/call_id/state
          fields plus the ``part_id``. The later ``tool_started`` for the
          same call flips the same part to running and re-emits that small
          projection. ``tool_queued`` ``call_id`` may be provisional: when
          the real ``tool_started`` carries a *different* id, its ``queued_id``
          identifies the part to rebind instead of creating a second row.

        Text and reasoning deltas may be joined with the ones that follow them
        shortly (:class:`StreamBuffer`); every other event first stores and
        publishes the text that came before it.
        """
        stream = self._stream(session)
        if (streamed := streamed_text(event)) is not None:
            kind, text = streamed
            if text:
                await stream.add(
                    StreamChunk(session, assistant, kind, event.get("step"), text)
                )
            return
        await stream.flush()
        handler = self._handlers.get(str(event.get("type", "")))
        if handler is not None:
            await handler(session, assistant, event)

    def _stream(self, session: HarnessSession) -> StreamBuffer:
        """Return the run's text buffer; an untracked run gets a passing one."""
        run_ctx = self._run_context(str(session.id))
        stream = run_ctx.get("stream")
        if stream is None:
            stream = run_ctx["stream"] = StreamBuffer(
                self.stream_parts.store, self._publish_text
            )
        return stream

    async def settle_stream(self, session: HarnessSession) -> None:
        """Store the text still held back once a run's engine has stopped.

        Never raises: a run must reach its end whatever happens to its text.
        """
        stream: StreamBuffer | None = self._run_context(str(session.id)).get("stream")
        if stream is None:
            return
        with anyio.CancelScope(shield=True):
            try:
                await stream.flush()
            except Exception:
                log.warning(
                    "harness_stream_not_settled",
                    session_id=str(session.id),
                    exc_info=True,
                    secret_safe=True,
                )
            finally:
                stream.discard()

    async def _publish_text(self, chunk: StreamChunk, part_id: str) -> None:
        await self._publish(
            chunk.session,
            chunk.assistant,
            {
                "delta": {chunk.kind: chunk.text},
                "step": chunk.step,
                "part_id": part_id,
                "text_offset": chunk.offset,
            },
        )

    async def _on_part_updated(
        self, session: HarnessSession, assistant: HarnessMessage, event: dict[str, Any]
    ) -> None:
        """Store the live context occupancy on the running step and publish it."""
        delta: dict[str, Any] = event.get("delta") or {}
        step = event.get("step")
        run_ctx = self._run_context(str(session.id))
        part_id = run_ctx.get("step_parts", {}).get(str(step))
        part = (
            await sync_to_async(self.parts.get_by_id)(part_id)
            if part_id is not None and isinstance(delta.get("context"), dict)
            else None
        )
        touched: dict[str, str] = {}
        if (
            part is not None
            and part.message_id == assistant.id
            and part.type == "step-start"
            and part.state == "running"
        ):
            await sync_to_async(self.parts.mark_state)(
                part, "running", meta={"context": delta["context"]}
            )
            touched["part_id"] = str(part.id)
        await self._publish(
            session, assistant, {"delta": delta, "step": step, **touched}
        )

    async def _on_tool_announced(
        self, session: HarnessSession, assistant: HarnessMessage, event: dict[str, Any]
    ) -> None:
        await self.close_stream_parts(session)
        if event.get("type") == "tool_queued":
            part = await self.tool_calls.record_queued(session, assistant, event)
            state = "pending"
        else:
            started = await self.tool_calls.record_started(session, assistant, event)
            if started is None:
                return
            part, state = started, "running"
        identity = _tool_socket_identity(event, part, state=state)
        await self._publish(
            session,
            assistant,
            {
                "delta": {
                    "tool_started": identity["tool"],
                    "title": identity["title"],
                    "call_id": identity["call_id"],
                    "state": identity["state"],
                },
                "step": event.get("step"),
                "part_id": str(part.id),
            },
        )

    async def _on_step_start(
        self, session: HarnessSession, assistant: HarnessMessage, event: dict[str, Any]
    ) -> None:
        step = event.get("step")
        step_parts = self._run_context(str(session.id)).get("step_parts", {})
        part = await sync_to_async(self.parts.create)(
            message_id=assistant.id,
            type="step-start",
            # A step that another worker began and did not finish has its part.
            id=step_parts.get(str(step)) or event.get("record_id"),
            state="running",
            meta={"step": step},
        )
        step_parts[str(step)] = str(part.id)
        await self._publish(
            session,
            assistant,
            {"delta": {"step_start": step}, "step": step, "part_id": str(part.id)},
        )

    async def _on_tool_completed(
        self, session: HarnessSession, assistant: HarnessMessage, event: dict[str, Any]
    ) -> None:
        part = await self.tool_calls.record_finished(
            assistant,
            event,
            state="completed",
            workspace_id=str(session.workspace_id),
        )
        await self._publish(
            session,
            assistant,
            {
                "delta": {
                    "tool_completed": _socket_text(
                        event.get("tool")
                        or ((part.input or {}).get("tool", "") if part else ""),
                        limit=100,
                    ),
                    "title": _socket_text(
                        event.get("title") or (part.title if part else ""),
                        limit=240,
                    ),
                    "call_id": _socket_text(
                        event.get("call_id") or (part.call_id if part else ""),
                        limit=255,
                    ),
                    "state": "completed",
                    **_part_display(part),
                },
                "step": event.get("step"),
                "part_id": str(part.id) if part is not None else None,
            },
        )

    async def _on_tool_error(
        self, session: HarnessSession, assistant: HarnessMessage, event: dict[str, Any]
    ) -> None:
        part = await self.tool_calls.record_finished(
            assistant, event, state="error", workspace_id=str(session.workspace_id)
        )
        await self._publish(
            session,
            assistant,
            {
                "delta": {
                    "tool_error": "Tool failed",
                    "call_id": _socket_text(event.get("call_id", ""), limit=255),
                    "state": "error",
                    **_part_display(part),
                },
                "step": event.get("step"),
                "part_id": str(part.id) if part is not None else None,
            },
        )

    async def _on_retry(
        self, session: HarnessSession, assistant: HarnessMessage, event: dict[str, Any]
    ) -> None:
        # Frontend-only forward, like step_start/step_finish deltas.
        await self._publish(
            session,
            assistant,
            {
                "delta": {str(event.get("type")): event.get("attempt")},
                "step": event.get("step"),
            },
        )

    async def _on_todos(
        self, session: HarnessSession, assistant: HarnessMessage, event: dict[str, Any]
    ) -> None:
        """Publish the session's todo list.

        ``native`` marks a list an engine's own todo tool wrote, which nobody
        stored yet. Other lists are snapshots of the stored one, empty when it
        could not be read, and are never stored.
        """
        todos = event.get("todos", [])
        if event.get("native"):
            stored = await self._store_native_todos(str(session.id), todos)
            if stored is None:
                return
            todos = stored.payload()
        await self._publish(
            session,
            assistant,
            {"todos": todos, "step": event.get("step")},
            event_name=FRONTEND_EVENT_TODO,
        )

    @staticmethod
    async def _store_native_todos(
        session_id: str, todos: list[dict[str, Any]]
    ) -> TodoList | None:
        """Store an engine's own todo list; None if the previous one stays.

        Clients reload the stored list when the turn ends, so a list that could
        not be stored is not shown either. The run goes on without it.
        """
        entries = [
            TodoItem(
                content=str(todo.get("content") or ""),
                status=str(todo.get("status") or ""),
            )
            for todo in todos
        ]
        try:
            return await sync_to_async(TodoService().replace_native)(
                session_id, entries
            )
        except DatabaseError:
            log.warning(
                "native_todos_not_stored",
                session_id=session_id,
                exc_info=True,
                secret_safe=True,
            )
            return None

    async def _on_subtask_finished(
        self, session: HarnessSession, assistant: HarnessMessage, event: dict[str, Any]
    ) -> None:
        await self._finish_subtask_part(session, event)
        await self._publish(
            session,
            assistant,
            {
                "subtask_id": event.get("subtask_id", ""),
                "child_session_id": event.get("child_session_id", ""),
                "status": event.get("status", ""),
                "summary": event.get("summary", ""),
            },
            event_name=FRONTEND_EVENT_SUBTASK_FINISHED,
        )

    async def _on_patch(
        self, session: HarnessSession, assistant: HarnessMessage, event: dict[str, Any]
    ) -> None:
        await self.close_stream_parts(session)
        step = event.get("step")
        part = await sync_to_async(self.parts.create)(
            message_id=assistant.id,
            type="patch",
            id=event.get("record_id"),
            state="completed",
            call_id=str(event.get("call_id", "")),
            title=str(event.get("title", "")),
            output=str(event.get("unified_diff", "") or ""),
            meta={
                "path": event.get("path", ""),
                "step": step,
                "tool": event.get("tool", ""),
            },
        )
        # The bounded preview lets clients render the card without
        # refetching the whole timeline for every file edit.
        await self._publish(
            session,
            assistant,
            {
                "delta": {
                    "patch": event.get("path", ""),
                    "display": dict(part.display or {}),
                },
                "step": step,
                "part_id": str(part.id),
            },
        )

    async def _on_compaction(
        self, session: HarnessSession, assistant: HarnessMessage, event: dict[str, Any]
    ) -> None:
        await self.close_stream_parts(session)
        part = await sync_to_async(self.parts.create)(
            message_id=assistant.id,
            type="compaction",
            id=event.get("record_id"),
            state="completed",
            title="Session compacted",
            output=str(event.get("summary", "") or ""),
            meta={
                "auto": bool(event.get("auto", True)),
                "overflow": bool(event.get("overflow", False)),
                "tail_start_id": str(event.get("tail_start_id", "") or ""),
            },
        )
        await self._publish(
            session,
            assistant,
            {"delta": {"compaction": True}, "part_id": str(part.id)},
        )

    async def _publish(
        self,
        session: HarnessSession,
        assistant: HarnessMessage,
        payload: dict[str, Any],
        *,
        event_name: frontend_events.ServerEvent[Any] = FRONTEND_EVENT_PART,
    ) -> None:
        """Emit a live event addressed to the session's current assistant."""
        workspace_id = str(session.workspace_id)
        await self._emit(
            event_name,
            {
                "workspace_id": workspace_id,
                "session_id": str(session.id),
                "message_id": str(assistant.id),
                **payload,
            },
            workspace_id,
        )

    async def _record_step_finish(
        self, session: HarnessSession, assistant: HarnessMessage, event: dict[str, Any]
    ) -> None:
        """Account usage, close the step's parts and persist the step-finish part."""
        step = event.get("step")
        tokens: dict[str, Any] = event.get("tokens") or {}
        context = (
            {"context": event["context"]}
            if isinstance(event.get("context"), dict)
            else {}
        )
        usage = Usage(
            prompt_tokens=int(tokens.get("prompt_tokens", 0)),
            completion_tokens=int(tokens.get("completion_tokens", 0)),
            total_tokens=int(tokens.get("total_tokens", 0)),
            cost=float(event.get("cost", 0.0) or 0.0),
        )
        run_ctx = self._run_context(str(session.id))
        # Close the matching step-start part; a step without one is not an
        # error. Closing the step's reasoning and text parts (the frontend
        # closes them live) makes the next step start fresh parts, so the
        # final answer stays after tools in created_at order.
        open_parts: list[tuple[dict[str, Any], str]] = [
            (run_ctx.get("step_parts", {}), str(step)),
            (run_ctx, "reasoning_part_id"),
            (run_ctx, "text_part_id"),
        ]
        part = await sync_to_async(self.messages.finish_step)(
            assistant,
            usage=usage,
            open_part_ids=[slots[key] for slots, key in open_parts if slots.get(key)],
            meta={
                "step": step,
                "tokens": tokens,
                "cost": event.get("cost", 0.0),
                **context,
            },
            part_id=event.get("record_id"),
        )
        for slots, key in open_parts:
            slots.pop(key, None)
        await self._publish(
            session,
            assistant,
            {
                "delta": {
                    "step_finish": step,
                    "cost": event.get("cost", 0.0),
                    "tokens": tokens,
                    **context,
                },
                "step": step,
                "part_id": str(part.id),
            },
        )

    async def _record_subtask_started(
        self, session: HarnessSession, assistant: HarnessMessage, event: dict[str, Any]
    ) -> None:
        """Persist a running subtask part and announce the child session."""
        # A non-text part opens: close any running text/reasoning stream
        # first so nothing merges across the boundary (text/tool/text
        # stays three rows in observed order).
        await self.close_stream_parts(session)
        part = await sync_to_async(self.parts.create)(
            message_id=assistant.id,
            type="subtask",
            id=event.get("record_id"),
            state="running",
            title=str(event.get("description", "")),
            meta={
                "subtask_id": event.get("subtask_id", ""),
                "agent": event.get("agent", ""),
                "child_session_id": event.get("child_session_id", ""),
                "model": event.get("model", ""),
                "reasoning_effort": event.get("reasoning_effort", ""),
            },
        )
        self._run_context(str(session.id)).get("subtask_parts", {})[
            str(event.get("subtask_id", ""))
        ] = str(part.id)
        await self._publish(
            session,
            assistant,
            {
                "subtask_id": event.get("subtask_id", ""),
                "child_session_id": event.get("child_session_id", ""),
                "agent": event.get("agent", ""),
                "description": event.get("description", ""),
                "part_id": str(part.id),
                "model": event.get("model", ""),
                "reasoning_effort": event.get("reasoning_effort", ""),
            },
            event_name=FRONTEND_EVENT_SUBTASK_STARTED,
        )

    async def close_stream_parts(self, session: HarnessSession) -> None:
        """Close open text/reasoning streams before a non-text part boundary."""
        await self._stream(session).flush()
        await self.stream_parts.close(str(session.id))

    async def _finish_subtask_part(
        self, session: HarnessSession, event: dict[str, Any]
    ) -> None:
        """Transition the matching subtask part to completed/error."""
        subtask_id = str(event.get("subtask_id", ""))
        status = str(event.get("status", ""))
        part_id = (
            self._run_context(str(session.id)).get("subtask_parts", {}).get(subtask_id)
        )
        if part_id is None:
            return
        part = await sync_to_async(self.parts.get_by_id)(part_id)
        if part is None:
            return
        state = "completed" if status == "completed" else "error"
        await sync_to_async(self.parts.mark_state)(
            part,
            state,
            meta={
                "subtask_id": subtask_id,
                "agent": event.get("agent", ""),
                "status": status,
                "child_session_id": event.get("child_session_id", ""),
            },
        )

    async def settle_open_stream_parts(self, assistant: HarnessMessage) -> None:
        """Mark leftover running text/reasoning parts completed.

        The runner closes these in-memory on ``step_finish``, but the DB
        rows stay ``running`` unless we persist the completed state.
        """
        open_parts = await sync_to_async(
            lambda: self.parts.list_open_for_message(
                assistant.id, types=("text", "reasoning")
            )
        )()
        for part in open_parts:
            await sync_to_async(self.parts.mark_state)(part, "completed")

    async def fail_open_parts(
        self,
        assistant: HarnessMessage,
        *,
        state: str,
        output: str,
        session: HarnessSession | None = None,
    ) -> None:
        """Mark pending/running parts of *assistant* as failed/aborted.

        Text and reasoning keep their streamed content and are marked
        completed — aborting a run does not abort a thought that already
        happened. Tool/subtask parts become *state* and keep any partial
        output already written. When *session* is set, open tool and
        subtask parts are also published so the timeline leaves ``running``
        without waiting for a later refetch.
        """
        open_parts = await sync_to_async(self.parts.list_open_for_message)(assistant.id)
        for part in open_parts:
            if part.type in ("text", "reasoning"):
                await sync_to_async(self.parts.mark_state)(part, "completed")
                continue
            stored = part.output or output
            await sync_to_async(self.parts.mark_state)(part, state, output=stored)
            if session is not None and part.type in ("tool", "subtask"):
                await self._emit_failed_open_part(
                    session, assistant, part, output=stored
                )

    async def _emit_failed_open_part(
        self,
        session: HarnessSession,
        assistant: HarnessMessage,
        part: HarnessPart,
        *,
        output: str,
    ) -> None:
        """Publish a terminal tool or subtask part after a user abort."""
        if part.type == "subtask":
            meta = part.meta or {}
            await self._publish(
                session,
                assistant,
                {
                    "subtask_id": str(meta.get("subtask_id", "")),
                    "child_session_id": str(meta.get("child_session_id", "")),
                    "agent": str(meta.get("agent", "")),
                    "status": "aborted",
                    "summary": _socket_text(output, limit=240),
                },
                event_name=FRONTEND_EVENT_SUBTASK_FINISHED,
            )
            return
        await self._publish(
            session,
            assistant,
            {
                "delta": {
                    "tool_error": _socket_text(output, limit=240) or "Tool failed",
                    "title": _socket_text(part.title or "", limit=240),
                    "call_id": _socket_text(part.call_id or "", limit=255),
                    "state": "error",
                },
                "part_id": str(part.id),
            },
        )

    async def append_tail_text(
        self, session: HarnessSession, assistant: HarnessMessage, remainder: str
    ) -> None:
        """Persist the non-streamed tail remainder as its own text part."""
        run_ctx = self._run_context(str(session.id))
        part_id = run_ctx["text_part_id"] = run_ctx.get("text_part_id") or str(
            uuid.uuid4()
        )
        part = await outlast_outage_sync(
            partial(
                self.parts.create,
                message_id=assistant.id,
                id=part_id,
                type="text",
                state="running",
                meta={"step": None, "tail": True},
            )
        )
        await outlast_outage_sync(self.parts.append_output, part, remainder)
