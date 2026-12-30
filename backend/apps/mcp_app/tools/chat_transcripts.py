"""Chat transcripts for MCP callers: state, pending input, messages and steps."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from asgiref.sync import sync_to_async

from apps.harness.execution.service import get_harness_service
from apps.harness.models.sessions import HarnessSession
from apps.harness.presenters import (
    TimelineBounds,
    TimelineSources,
    part_to_out,
    timeline_to_out,
)
from apps.harness.sessions.conversations import ConversationService
from apps.mcp_app import resolve
from apps.mcp_app.context import ToolContext
from apps.mcp_app.errors import ToolError
from apps.mcp_app.results import clip, compact, preview, timestamp
from common.exceptions import NotFoundError
from common.server_end import server_end

_POLL_SECONDS = 1.0
_TEXT_LIMIT = {"concise": 6_000, "full": 30_000}
_ACTIVITY_LIMIT = 15
_PART_OUTPUT_LIMIT = 20_000
#: Messages read at first when looking for the last answer.
_RECENT_MESSAGES = 10
#: Finish reasons of a turn that ended normally (others are reported).
#: The multiplication sign of a folded repeat count, as in "step (<sign>3)".
_TIMES = "\u00d7"
_NORMAL_FINISH = frozenset(
    {"", "stop", "end_turn", "done", "completed", "tool_calls", "tool-calls"}
)


def is_running(session: HarnessSession) -> bool:
    """Whether the chat's agent works now (live run or saved busy state)."""
    return get_harness_service().is_running(session.id) or session.status == "busy"


def _subagent_chat(session: HarnessSession, request: dict[str, Any]) -> str | None:
    """Return the subagent chat a request comes from; None for the chat itself."""
    return request["session_id"] if request["session_id"] != str(session.id) else None


def _permission_input(
    session: HarnessSession, request: dict[str, Any]
) -> dict[str, Any]:
    return compact(
        {
            "type": "permission",
            "request_id": request["request_id"],
            "tool": request["tool"],
            "action": request["pattern"],
            "title": request["title"],
            "agent": request["agent_name"],
            "subagent_chat_id": _subagent_chat(session, request),
            "answer_with": "the user, in OpenCuria (agents cannot)",
        }
    )


def _question(question: dict[str, Any]) -> dict[str, Any]:
    return compact(
        {
            "header": question.get("header"),
            "question": question.get("question"),
            "options": [
                option.get("label") if isinstance(option, dict) else option
                for option in question.get("options") or []
            ],
            "multiple": bool(question.get("multiple")) or None,
        }
    )


def _question_input(session: HarnessSession, request: dict[str, Any]) -> dict[str, Any]:
    return compact(
        {
            "type": "question",
            "request_id": request["request_id"],
            "agent": request["agent_name"],
            "questions": [
                _question(question)
                for question in request["questions"]
                if isinstance(question, dict)
            ],
            "subagent_chat_id": _subagent_chat(session, request),
            "answer_with": "chat_respond with answers (one per question)",
        }
    )


def pending_inputs(session: HarnessSession) -> list[dict[str, Any]]:
    """Return the questions and permission requests the agents wait on."""
    service = get_harness_service()
    interactions = service.interactions.list_pending_interactions(
        session.id, include_descendants=True
    )
    return [
        *(_permission_input(session, request) for request in interactions.permissions),
        *(_question_input(session, request) for request in interactions.questions),
    ]


ChatState = Literal["waiting_for_input", "running", "idle"]


def chat_state(session: HarnessSession, pending: list[dict[str, Any]]) -> ChatState:
    """Return the chat state MCP callers see."""
    if pending:
        return "waiting_for_input"
    return "running" if is_running(session) else "idle"


def chat_header(
    session: HarnessSession, workspace: resolve.WorkspaceLabel
) -> dict[str, Any]:
    """Return the chat's identity, workspace, engine settings and cost."""
    return compact(
        {
            "chat_id": session.id,
            "title": session.title,
            "workspace": {"workspace_id": workspace.id, "name": workspace.name},
            "engine": getattr(session, "harness_id", "native") or "native",
            "model": session.model or "default",
            "reasoning_effort": session.reasoning_effort,
            "mode": session.mode,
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


#: One step of an assistant turn: a line (concise) or a dict (full detail).
ActivityEntry = str | dict[str, Any]


def _collapse_repeats(entries: list[ActivityEntry]) -> list[ActivityEntry]:
    """Fold consecutive identical one-line steps into one with a repeat count."""
    folded: list[ActivityEntry] = []
    counts: list[int] = []
    for entry in entries:
        if folded and isinstance(entry, str) and entry == folded[-1]:
            counts[-1] += 1
            continue
        folded.append(entry)
        counts.append(1)
    return [
        f"{entry} ({_TIMES}{count})" if count > 1 else entry
        for entry, count in zip(folded, counts, strict=True)
    ]


def _activity_entry(part: dict[str, Any], detail: str) -> ActivityEntry | None:
    """Return one tool/patch/subagent step of an assistant turn."""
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


def _message(
    index: int, message: dict[str, Any], detail: str, skill_names: dict[str, str]
) -> dict[str, Any]:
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
            "skills": [
                skill_names[skill_id]
                for skill_id in message.get("skill_ids") or []
                if skill_id in skill_names
            ],
            "messages_sent_during_turn": steered,
            "activity": activity,
            "earlier_steps_omitted": omitted or None,
            "finish": None if finish in _NORMAL_FINISH else finish,
            "error": message.get("error") or None,
            "retry_at": timestamp(message.get("retry_at")),
            "model": message.get("model") if detail == "full" else None,
            "created_at": timestamp(message.get("created_at")),
        }
    )


def _timeline(session: HarnessSession, newest: int | None = None) -> dict[str, Any]:
    """Return the chat's timeline, or only its *newest* messages."""
    service = get_harness_service()
    return timeline_to_out(
        ConversationService(),
        session,
        TimelineSources(
            interactions=service.interactions,
            pending_steers=service.list_pending_steers,
        ),
        TimelineBounds(limit=newest),
    )


@dataclass(frozen=True)
class TranscriptPage:
    """Which messages ``chat_read`` returns: *limit* before *before*, at *detail*."""

    limit: int
    before: int | None
    detail: str


def transcript(
    ctx: ToolContext,
    session: HarnessSession,
    workspace: resolve.WorkspaceLabel,
    page: TranscriptPage,
) -> dict[str, Any]:
    """Return the chat header, state, pending input and one page of messages."""
    saved = ConversationService().count_messages(session.id)
    before, detail = page.before, page.detail
    end = saved if before is None else max(0, min(before, saved))
    start = max(0, end - page.limit)
    timeline = _timeline(session, saved - start)
    # Messages are numbered from the first one of the chat.
    messages = dict(enumerate(timeline["messages"], timeline["older_count"]))
    pending = pending_inputs(session)
    data: dict[str, Any] = {
        "chat": chat_header(session, workspace),
        "state": chat_state(session, pending),
    }
    if pending:
        data["waiting_for_input"] = pending
    queued = [steer.get("content") for steer in timeline.get("steers") or []]
    if queued:
        data["queued_messages"] = queued
    shown = {
        index: message for index, message in messages.items() if start <= index < end
    }
    skill_names = resolve.skill_names(
        ctx,
        [
            skill_id
            for message in shown.values()
            for skill_id in message.get("skill_ids") or []
        ],
    )
    data["messages"] = [
        _message(index, message, detail, skill_names)
        for index, message in shown.items()
    ]
    data["total_messages"] = saved
    if start > 0:
        data["older_messages"] = start
        data["next_before"] = start
    return data


def _answers(session: HarnessSession, first_index: int) -> dict[int, dict[str, Any]]:
    """Return assistant messages by index: from *first_index* on, else the last."""
    saved = ConversationService().count_messages(session.id)
    timeline = _timeline(session, max(saved - first_index, _RECENT_MESSAGES))
    answers = _assistant_messages(timeline)
    if not answers and timeline["older_count"]:
        answers = _assistant_messages(_timeline(session))
    since = {index: row for index, row in answers.items() if index >= first_index}
    return since or dict(list(answers.items())[-1:])


def _assistant_messages(timeline: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """Return the assistant messages by their index in the chat."""
    messages = enumerate(timeline["messages"], timeline["older_count"])
    return {
        index: message for index, message in messages if message["role"] == "assistant"
    }


def reply_since(session_id: uuid.UUID, first_index: int) -> dict[str, Any]:
    """Return the state plus assistant messages from *first_index* on."""
    session = ConversationService().get_session(session_id)
    pending = pending_inputs(session)
    replies = [
        _message(index, message, "concise", {})
        for index, message in _answers(session, first_index).items()
    ]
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


async def wait_for_chat(session_id: uuid.UUID, seconds: int) -> None:
    """Block until the chat is idle or waiting for input, or *seconds* pass.

    A server that ends does not wait: the caller sees a chat that still runs.
    """
    if seconds <= 0:
        return

    def busy() -> bool:
        session = ConversationService().get_session(session_id)
        return chat_state(session, pending_inputs(session)) == "running"

    deadline = time.monotonic() + seconds
    while await sync_to_async(busy)():
        if server_end.has_begun or time.monotonic() >= deadline:
            return
        await asyncio.sleep(_POLL_SECONDS)


def part_detail(session: HarnessSession, part_id: str) -> dict[str, Any]:
    """Return the full input and output of one step of the chat."""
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
