"""Chat transcripts for MCP callers: state, pending input, messages and steps."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any

from asgiref.sync import sync_to_async

from apps.harness.execution.service import get_harness_service
from apps.harness.presenters import TimelineSources, part_to_out, timeline_to_out
from apps.harness.sessions.conversations import ConversationService
from apps.mcp_app import resolve
from apps.mcp_app.context import ToolContext
from apps.mcp_app.errors import ToolError
from apps.mcp_app.results import clip, compact, preview, timestamp
from common.exceptions import NotFoundError

_POLL_SECONDS = 1.0
_TEXT_LIMIT = {"concise": 6_000, "full": 30_000}
_ACTIVITY_LIMIT = 15
_PART_OUTPUT_LIMIT = 20_000
#: Finish reasons of a turn that ended normally (others are reported).
_NORMAL_FINISH = frozenset(
    {"", "stop", "end_turn", "done", "completed", "tool_calls", "tool-calls"}
)


def is_running(session: Any) -> bool:
    return get_harness_service().is_running(session.id) or session.status == "busy"


def pending_inputs(session: Any) -> list[dict[str, Any]]:
    """Questions and permission requests the agent (or a subagent) waits on."""
    service = get_harness_service()
    interactions = service.interactions.list_pending_interactions(
        session.id, include_descendants=True
    )
    pending: list[dict[str, Any]] = []
    for request in interactions.permissions:
        pending.append(
            compact(
                {
                    "type": "permission",
                    "request_id": request["request_id"],
                    "tool": request["tool"],
                    "action": request["pattern"],
                    "title": request["title"],
                    "agent": request["agent_name"],
                    "subagent_chat_id": request["session_id"]
                    if request["session_id"] != str(session.id)
                    else None,
                    "answer_with": "the user, in OpenCuria (agents cannot)",
                }
            )
        )
    for request in interactions.questions:
        pending.append(
            compact(
                {
                    "type": "question",
                    "request_id": request["request_id"],
                    "agent": request["agent_name"],
                    "questions": [
                        compact(
                            {
                                "header": question.get("header"),
                                "question": question.get("question"),
                                "options": [
                                    option.get("label")
                                    if isinstance(option, dict)
                                    else option
                                    for option in question.get("options") or []
                                ],
                                "multiple": bool(question.get("multiple")) or None,
                            }
                        )
                        for question in request["questions"]
                        if isinstance(question, dict)
                    ],
                    "subagent_chat_id": request["session_id"]
                    if request["session_id"] != str(session.id)
                    else None,
                    "answer_with": "chat_respond with answers (one per question)",
                }
            )
        )
    return pending


def chat_state(session: Any, pending: list[dict[str, Any]]) -> str:
    if pending:
        return "waiting_for_input"
    return "running" if is_running(session) else "idle"


def chat_header(ctx: ToolContext, session: Any, workspace: Any) -> dict[str, Any]:
    return compact(
        {
            "chat_id": session.id,
            "title": session.title,
            "workspace": {"workspace_id": workspace.id, "name": workspace.name},
            "engine": getattr(session, "harness_id", "native") or "native",
            "model": session.model or "default",
            "reasoning_effort": session.reasoning_effort,
            "mode": session.mode,
            "skills": resolve.skill_names(ctx, session.skill_ids),
            "parent_chat_id": session.parent_id,
            "cost_usd": round(float(session.cost or 0.0), 4) or None,
            "created_at": session.created_at,
            "updated_at": session.updated_at,
        }
    )


def _tool_label(name: str, title: str) -> str:
    """Name a tool step once: 'bash: Run tests', 'Playwright / browser_click'."""
    segments: list[str] = []
    for segment in (s.strip() for s in title.split(" / ")):
        if segment and (not segments or segments[-1] != segment):
            segments.append(segment)
    cleaned = " / ".join(segments)
    if not cleaned:
        return name
    if segments[-1].casefold() in name.casefold():
        return cleaned  # the title already names the (MCP) tool
    return f"{name}: {cleaned}"


def _collapse_repeats(entries: list[Any]) -> list[Any]:
    """Fold consecutive identical one-line steps into 'step (×n)'."""
    folded: list[Any] = []
    counts: list[int] = []
    for entry in entries:
        if folded and isinstance(entry, str) and entry == folded[-1]:
            counts[-1] += 1
            continue
        folded.append(entry)
        counts.append(1)
    return [
        f"{entry} (×{count})" if count > 1 else entry
        for entry, count in zip(folded, counts, strict=True)
    ]


def _activity_entry(part: dict[str, Any], detail: str) -> Any:
    """One tool/patch/subagent step of an assistant turn."""
    kind = part["type"]
    display = part.get("display") or {}
    state = part.get("state") or ""
    if kind == "tool":
        label = _tool_label(
            display.get("tool") or part.get("tool") or "tool",
            part.get("title") or display.get("summary") or "",
        )
    elif kind == "patch":
        label = (
            f"edited {display.get('path') or 'file'} "
            f"(+{display.get('additions', 0)} -{display.get('deletions', 0)})"
        )
    elif kind == "subtask":
        label = f"subagent {display.get('agent') or ''}: {display.get('summary') or ''}"
        state = display.get("status") or state
    elif kind == "compaction":
        label = "conversation context was compacted"
    elif kind == "reasoning":
        if detail != "full":
            return None
        label = f"thinking: {display.get('summary') or ''}"
    else:
        return None
    label = preview(label, 200)
    if detail != "full":
        return label if state in ("", "completed") else f"{label} [{state}]"
    return compact(
        {
            "part_id": part["id"],
            "kind": kind,
            "summary": label,
            "state": state,
            "subagent_chat_id": display.get("child_session_id") or None,
        }
    )


def _message(index: int, message: dict[str, Any], detail: str) -> dict[str, Any]:
    parts = message.get("parts") or []
    texts = [p.get("output") or "" for p in parts if p["type"] == "text"]
    text = "\n\n".join(t for t in texts if t.strip()) or message.get("content") or ""
    steered = [
        p.get("output") or "" for p in parts if p["type"] == "steer" and p.get("output")
    ]
    activity = _collapse_repeats(
        [
            entry
            for entry in (_activity_entry(part, detail) for part in parts)
            if entry is not None
        ]
    )
    omitted = 0
    if detail != "full" and len(activity) > _ACTIVITY_LIMIT:
        omitted = len(activity) - _ACTIVITY_LIMIT
        activity = activity[-_ACTIVITY_LIMIT:]
    finish = message.get("finish") or ""
    return compact(
        {
            "index": index,
            "role": message["role"],
            "text": clip(text, _TEXT_LIMIT[detail]),
            "messages_sent_during_turn": steered,
            "activity": activity,
            "earlier_steps_omitted": omitted or None,
            "finish": None if finish in _NORMAL_FINISH else finish,
            "error": message.get("error") or None,
            "model": message.get("model") if detail == "full" else None,
            "created_at": timestamp(message.get("created_at")),
        }
    )


def _timeline(session: Any) -> dict[str, Any]:
    service = get_harness_service()
    return timeline_to_out(
        ConversationService(),
        session,
        TimelineSources(
            interactions=service.interactions,
            pending_steers=service.list_pending_steers,
        ),
    )


def transcript(
    ctx: ToolContext,
    session: Any,
    workspace: Any,
    *,
    limit: int,
    before: int | None,
    detail: str,
) -> dict[str, Any]:
    timeline = _timeline(session)
    messages = timeline["messages"]
    end = len(messages) if before is None else max(0, min(before, len(messages)))
    start = max(0, end - limit)
    pending = pending_inputs(session)
    data: dict[str, Any] = {
        "chat": chat_header(ctx, session, workspace),
        "state": chat_state(session, pending),
    }
    if pending:
        data["waiting_for_input"] = pending
    queued = [steer.get("content") for steer in timeline.get("steers") or []]
    if queued:
        data["queued_messages"] = queued
    data["messages"] = [
        _message(index, messages[index], detail) for index in range(start, end)
    ]
    data["total_messages"] = len(messages)
    if start > 0:
        data["older_messages"] = start
        data["next_before"] = start
    return data


def reply_since(
    ctx: ToolContext, session_id: uuid.UUID, first_index: int
) -> dict[str, Any]:
    """Current state plus assistant messages created at or after *first_index*."""
    session = ConversationService().get_session(session_id)
    messages = _timeline(session)["messages"]
    pending = pending_inputs(session)
    replies = [
        _message(index, messages[index], "concise")
        for index in range(len(messages))
        if index >= first_index and messages[index]["role"] == "assistant"
    ]
    if not replies:
        last = next(
            (
                index
                for index in range(len(messages) - 1, -1, -1)
                if messages[index]["role"] == "assistant"
            ),
            None,
        )
        if last is not None:
            replies = [_message(last, messages[last], "concise")]
    state = chat_state(session, pending)
    data: dict[str, Any] = {"state": state, "reply": replies}
    if pending:
        data["waiting_for_input"] = pending
    if state == "running":
        data["next_step"] = (
            "The agent is still working. Call chat_read with wait_seconds to get "
            "the result later."
        )
    elif state == "waiting_for_input":
        data["next_step"] = "Answer the request(s) with chat_respond."
    return data


async def wait_for_chat(ctx: ToolContext, session_id: uuid.UUID, seconds: int) -> None:
    """Block until the chat is idle or waiting for input, or *seconds* pass."""
    if seconds <= 0:
        return

    def busy() -> bool:
        session = ConversationService().get_session(session_id)
        return chat_state(session, pending_inputs(session)) == "running"

    deadline = time.monotonic() + seconds
    while await sync_to_async(busy)():
        if time.monotonic() >= deadline:
            return
        await asyncio.sleep(_POLL_SECONDS)


def part_detail(session: Any, part_id: str) -> dict[str, Any]:
    wanted = resolve.parse_uuid(part_id)
    if wanted is None:
        raise ToolError("part_id must be a UUID from chat_read with detail='full'.")
    try:
        part = part_to_out(ConversationService().get_part(session.id, wanted))
    except NotFoundError:
        raise ToolError(
            f"Step {wanted} does not belong to chat {session.id}. Use the part_id "
            "values from chat_read with detail='full'."
        ) from None
    tool_input = part.get("input") or {}
    return {
        "part": compact(
            {
                "part_id": part["id"],
                "kind": part["type"],
                "tool": (part.get("display") or {}).get("tool"),
                "title": part.get("title"),
                "state": part.get("state"),
                "input": clip(json.dumps(tool_input, ensure_ascii=False), 4_000)
                if tool_input
                else None,
                "output": clip(part.get("output"), _PART_OUTPUT_LIMIT),
            }
        )
    }
