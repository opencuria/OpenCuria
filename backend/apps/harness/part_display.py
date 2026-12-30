"""Small persisted display projections for fast harness timelines.

Timeline patch preview contract: ``display.preview`` is at most four objects
``{type, oldNo, newNo, content}``, matching the frontend collapsed diff window;
the browser should render these lines directly and never parse full diffs here.
Question calls expose bounded ``display.question_rows`` so the timeline
need not send potentially large tool input/output fields. Published apps
expose ``display.app`` so clients can offer the install in the transcript;
``preview_show`` calls expose ``display.preview_show`` (process, selector,
text, note, path) so the web app can point at the element in the preview.
A desktop tool's ``request_user_control`` exposes ``display.desktop_control``
(reason) so clients offer to take the desktop over.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, TypedDict, Unpack

from apps.harness.json_types import is_array, is_object
from apps.harness.tool_names import mcp_tool_name
from apps.plugins.bundled import apps as bundled_apps

#: Part types whose full text travels with the lightweight timeline.
TIMELINE_TEXT_PART_TYPES = ("text", "steer")
DISPLAY_TEXT_LIMIT = 240
QUESTION_TEXT_LIMIT = 500
PATCH_PREVIEW_LINES = 4
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
#: The Apps core plugin's tool that sends an app to the user's phone.
APP_PUBLISH_TOOL = mcp_tool_name(
    bundled_apps.PLUGIN_SLUG, bundled_apps.SERVER_SLUG, "app_publish"
)
#: The harness tool that points the user at an element of a web preview
#: (bridged engines may prefix it).
PREVIEW_SHOW_TOOL = "preview_show"
#: The Computer Use desktop tool (its ``request_user_control`` asks for help).
DESKTOP_TOOL = "cua_repl_desktop"


def _short(value: object, limit: int = DISPLAY_TEXT_LIMIT) -> str:
    """Normalize and cap one-line display text."""
    text = " ".join(str(value or "").split())
    return text[:limit]


def _as_object(value: object) -> dict[str, Any]:
    """Return *value* if it is a mapping (JSON object), else an empty one."""
    return value if is_object(value) else {}


def _as_list(value: object) -> list[Any]:
    """Return *value* if it is a list (JSON array), else an empty one."""
    return value if is_array(value) else []


def _json_object(value: object) -> dict[str, Any]:
    if isinstance(value, str) and value:
        try:
            parsed: object = json.loads(value)
        except (ValueError, TypeError):
            return {}
        return _as_object(parsed)
    return _as_object(value)


def _published_app(output: object) -> dict[str, Any] | None:
    """Bounded app reference from a successful ``app_publish`` result."""
    result = _json_object(output)
    if not result.get("app_id") or not result.get("version_id"):
        return None
    version = result.get("version")
    return {
        "app_id": _short(result["app_id"], 64),
        "version_id": _short(result["version_id"], 64),
        "name": _short(result.get("name")),
        "version": version if isinstance(version, int) else None,
        "version_name": _short(result.get("version_name"), 64),
    }


def _preview_show(args: dict[str, Any]) -> dict[str, str] | None:
    """Bounded element reference of a ``preview_show`` call's arguments."""
    arguments = _json_object(args.get("arguments"))
    process = _short(arguments.get("process"), 255)
    if not process:
        return None
    return {
        "process": process,
        "selector": _short(arguments.get("selector"), 500),
        "text": _short(arguments.get("text"), 200),
        "note": _short(arguments.get("note"), 200),
        "path": _short(arguments.get("path"), 2000),
    }


def _question_option(option: object) -> dict[str, str] | None:
    """Bound one answer option (an object with label/description or a label)."""
    if isinstance(option, str):
        return {"label": _short(option, QUESTION_TEXT_LIMIT), "description": ""}
    if is_object(option):
        fields = option
        return {
            "label": _short(fields.get("label", ""), QUESTION_TEXT_LIMIT),
            "description": _short(fields.get("description", ""), QUESTION_TEXT_LIMIT),
        }
    return None


def project_question_definitions(source: object) -> list[dict[str, Any]]:
    """Bound structured question fields for compact timeline/gate responses."""
    rows: list[dict[str, Any]] = []
    for item in _as_list(source)[:8]:
        if not is_object(item):
            continue
        question = item
        options = [
            _question_option(option) for option in _as_list(question.get("options"))[:8]
        ]
        rows.append(
            {
                "header": _short(question.get("header", ""), QUESTION_TEXT_LIMIT),
                "question": _short(question.get("question", ""), QUESTION_TEXT_LIMIT),
                "options": [option for option in options if option is not None],
                "multiple": bool(question.get("multiple", False)),
            }
        )
    return rows


def _question_rows(
    args: dict[str, Any], meta: dict[str, Any], output: str
) -> list[dict[str, Any]]:
    """Project structured questions and their answers safely."""
    arguments = _json_object(args.get("arguments"))
    source = meta.get("questions") or arguments.get("questions")
    definitions = project_question_definitions(source)
    result = _json_object(output)
    stored = meta.get("answers")
    answers = stored if is_array(stored) else _as_list(result.get("answers"))

    rows: list[dict[str, Any]] = []
    for index, definition in enumerate(definitions):
        rows.append(
            {
                **definition,
                "answer": _short(
                    answers[index] if index < len(answers) else "",
                    QUESTION_TEXT_LIMIT,
                ),
            }
        )

    return rows


def _diff_lines(output: str) -> Iterator[str]:
    """Yield each physical diff line without its line ending.

    StringIO copies the whole diff. Slice one physical line at a time,
    retaining the existing LF/CRLF handling, including bare internal CRs.
    """
    cursor = 0
    while cursor < len(output):
        end = output.find("\n", cursor)
        if end < 0:
            end = len(output)
        yield output[cursor:end].rstrip("\r")
        cursor = end + 1


class _PatchWindow:
    """Count a diff once, retaining only the bounded collapsed-window candidates."""

    def __init__(self) -> None:
        self.leading: list[dict[str, Any]] = []
        self.window: list[dict[str, Any]] = []
        self.previous: dict[str, Any] | None = None
        self.old_no = self.new_no = 1
        self.additions = self.deletions = self.line_count = 0
        self.first_change = self.last_change = -1

    def feed(self, raw: str) -> None:
        """Consume one diff line; headers and unknown lines only move numbers."""
        if not raw or raw.startswith(("--- ", "+++ ", "\\")):
            return
        if raw.startswith("@@ "):
            match = _HUNK_RE.match(raw)
            if match:
                self.old_no, self.new_no = int(match.group(1)), int(match.group(3))
            return
        numbered = self._number(raw[0])
        if numbered is not None:
            kind, line_old, line_new = numbered
            self._record(
                {
                    "type": kind,
                    "oldNo": line_old,
                    "newNo": line_new,
                    "content": raw[1:501],
                }
            )

    def _number(self, prefix: str) -> tuple[str, int | None, int | None] | None:
        if prefix == "+":
            self.new_no += 1
            self.additions += 1
            return "add", None, self.new_no - 1
        if prefix == "-":
            self.old_no += 1
            self.deletions += 1
            return "del", self.old_no - 1, None
        if prefix == " ":
            self.old_no += 1
            self.new_no += 1
            return "context", self.old_no - 1, self.new_no - 1
        return None

    def _record(self, line: dict[str, Any]) -> None:
        index = self.line_count
        self.line_count += 1
        if line["type"] != "context":
            if self.first_change < 0:
                self.first_change = index
                # Before the first change, every parsed line is context.
                if self.previous is not None:
                    self.window.append(self.previous)
            self.last_change = index
        if index < PATCH_PREVIEW_LINES:
            self.leading.append(line)
        if self.first_change < 0:
            self.previous = line
        elif len(self.window) < PATCH_PREVIEW_LINES:
            self.window.append(line)

    def preview(self) -> list[dict[str, Any]]:
        """Return the collapsed window: the first lines, or around the change."""
        if self.line_count <= PATCH_PREVIEW_LINES or self.first_change < 0:
            return self.leading
        if self.additions <= 1 and self.deletions <= 1:
            # Single-line changes end after their first trailing context line.
            start = max(0, self.first_change - 1)
            return self.window[: self.last_change + 2 - start]
        return self.window


def _patch_projection(output: str) -> tuple[list[dict[str, Any]], int, int]:
    """Return the diff preview window and its addition and deletion counts."""
    scan = _PatchWindow()
    for raw in _diff_lines(output):
        scan.feed(raw)
    return scan.preview(), scan.additions, scan.deletions


class PartDisplayFields(TypedDict, total=False):
    """The full part fields a display projection is built from."""

    #: Part title; absent: "".
    title: str
    #: Tool call id; absent: "".
    call_id: str
    #: Tool arguments; absent: None.
    input_data: object
    #: Tool output text; absent or None: "".
    output: str
    #: Part metadata; absent: None.
    meta_data: object


@dataclass(frozen=True)
class _Fields:
    title: str
    call_id: str
    args: dict[str, Any]
    output: str
    meta: dict[str, Any]


def _tool_display(fields: _Fields) -> dict[str, Any]:
    tool_name = str(fields.args.get("tool") or fields.meta.get("tool") or "")
    if not tool_name and fields.title:
        tool_name = str(fields.title).split(" ", 1)[0].strip().lower()
    display: dict[str, Any] = {
        "tool": tool_name,
        "summary": _short(fields.title),
        "step": fields.meta.get("step"),
    }
    if tool_name == "question":
        display["question_rows"] = _question_rows(
            fields.args, fields.meta, fields.output
        )
    elif tool_name == APP_PUBLISH_TOOL:
        app = _published_app(fields.output)
        if app:
            display["app"] = app
    elif tool_name.endswith(PREVIEW_SHOW_TOOL):
        shown = _preview_show(fields.args)
        if shown:
            display["preview_show"] = shown
    elif tool_name.endswith(DESKTOP_TOOL):
        arguments = _json_object(fields.args.get("arguments"))
        if arguments.get("action") == "request_user_control":
            display["desktop_control"] = {
                "reason": _short(arguments.get("reason"), 500)
            }
    return display


def _reasoning_display(fields: _Fields) -> dict[str, Any]:
    normalized = fields.output.replace("\r\n", "\n").replace("\r", "\n")
    final_line = normalized.strip().splitlines()[-1] if normalized.strip() else ""
    return {
        "summary": _short(final_line),
        "_reasoning_line": normalized.split("\n")[-1][:DISPLAY_TEXT_LIMIT],
        "step": fields.meta.get("step"),
    }


def _patch_display(fields: _Fields) -> dict[str, Any]:
    preview, additions, deletions = _patch_projection(fields.output)
    return {
        "path": _short(fields.meta.get("path") or "", 500),
        "preview": preview,
        "additions": additions,
        "deletions": deletions,
        "step": fields.meta.get("step"),
        "tool": _short(fields.meta.get("tool") or "", 100),
    }


def _step_display(fields: _Fields) -> dict[str, Any]:
    tokens = fields.meta.get("tokens", {})
    display: dict[str, Any] = {
        "step": fields.meta.get("step"),
        "cost": fields.meta.get("cost", 0),
        "tokens": tokens if isinstance(tokens, dict) else {},
    }
    if isinstance(fields.meta.get("context"), dict):
        display["context"] = fields.meta["context"]
    return display


def _subtask_display(fields: _Fields) -> dict[str, Any]:
    meta = fields.meta
    return {
        "summary": _short(fields.title),
        "subtask_id": str(meta.get("subtask_id") or ""),
        "child_session_id": str(meta.get("child_session_id") or ""),
        "agent": str(meta.get("agent") or ""),
        "status": str(meta.get("status") or ""),
        "step": meta.get("step"),
    }


def _compaction_display(fields: _Fields) -> dict[str, Any]:
    return {
        "summary": _short(fields.output, 600),
        "auto": bool(fields.meta.get("auto", True)),
        "overflow": bool(fields.meta.get("overflow", False)),
    }


#: Display projection per part type; other types show their title.
_DISPLAYS: dict[str, Callable[[_Fields], dict[str, Any]]] = {
    "tool": _tool_display,
    "reasoning": _reasoning_display,
    "patch": _patch_display,
    "step-start": _step_display,
    "step-finish": _step_display,
    "subtask": _subtask_display,
    "compaction": _compaction_display,
    "text": lambda fields: {"step": fields.meta.get("step")},
    "steer": lambda fields: {
        "steer_id": str(fields.meta.get("steer_id") or fields.call_id or ""),
        "skill_ids": fields.meta.get("skill_ids") or [],
        "client_message_ids": fields.meta.get("client_message_ids") or [],
    },
}


def build_part_display(
    *, part_type: str, **fields: Unpack[PartDisplayFields]
) -> dict[str, Any]:
    """Build a safe, bounded timeline projection from the full part fields."""
    input_data = fields.get("input_data")
    meta_data = fields.get("meta_data")
    projection = _DISPLAYS.get(part_type)
    title = fields.get("title", "")
    if projection is None:
        return {"summary": _short(title)}
    return projection(
        _Fields(
            title=title,
            call_id=fields.get("call_id", ""),
            args=_as_object(input_data),
            output=fields.get("output") or "",
            meta=_as_object(meta_data),
        )
    )


def append_part_display(
    display: object, *, part_type: str, delta: str
) -> dict[str, Any]:
    """Update the stream summary from the new delta, not the growing body."""
    result = dict(_as_object(display))
    if part_type == "reasoning":
        previous_summary = str(result.get("summary", "") or "")
        previous_line = str(result.get("_reasoning_line", "") or "")
        addition = (delta or "").replace("\r\n", "\n").replace("\r", "\n")
        joined = f"{previous_line}{addition}"
        lines = joined.split("\n")
        current = lines[-1]
        completed = [line for line in lines[:-1] if line.strip()]
        summary_line = (
            current
            if current.strip()
            else (completed[-1] if completed else previous_summary)
        )
        result["summary"] = _short(summary_line)
        result["_reasoning_line"] = current[:DISPLAY_TEXT_LIMIT]
    return result


class TimelinePart(Protocol):
    """The lightweight part columns the timeline reads (row or model)."""

    @property
    def id(self) -> uuid.UUID:
        """Part id."""
        ...

    @property
    def message_id(self) -> uuid.UUID:
        """Id of the part's message."""
        ...

    @property
    def type(self) -> str:
        """Part type (text, tool, patch, ...)."""
        ...

    @property
    def state(self) -> str:
        """Lifecycle state (pending, running, completed, error)."""
        ...

    @property
    def call_id(self) -> str:
        """Tool call the part belongs to, if any."""
        ...

    @property
    def title(self) -> str:
        """Short title."""
        ...

    @property
    def position(self) -> int:
        """Position within its message."""
        ...

    @property
    def display(self) -> dict[str, Any]:
        """Stored display projection."""
        ...


@dataclass(slots=True)
class TimelinePartRow:
    """One lightweight timeline part as the timeline query reads it."""

    id: uuid.UUID
    message_id: uuid.UUID
    type: str
    state: str
    call_id: str
    title: str
    position: int
    display: dict[str, Any]
    message_position: int
    timeline_output: str


@dataclass(slots=True)
class TimelineMessageRow:
    """One message header as the timeline query reads it.

    A long chat has thousands of rows and model instances cost several times
    more to build. Assistant text is empty: it comes from ordered text parts.
    """

    id: uuid.UUID
    session_id: uuid.UUID
    role: str
    model: str
    reasoning_effort: str
    cost: float
    tokens: dict[str, int]
    finish: str
    error: str
    retry_at: datetime | None
    skill_ids: list[str]
    client_message_ids: list[str]
    harness_id: str
    notice_dismissed_at: datetime | None
    position: int
    created_at: datetime
    completed_at: datetime | None
    timeline_content: str


def timeline_part_payload(
    part: TimelinePart, *, text_output: str | None = None
) -> dict[str, Any]:
    """Map a lightweight part row to the timeline API contract."""
    part_type = str(part.type)
    display = dict(part.display or {})
    # Internal incremental reasoning state is persisted only to update summaries.
    display.pop("_reasoning_line", None)
    if not display:
        # Parts created without a stored projection (e.g. engine tail text)
        # get one from the lightweight columns the timeline query reads.
        display = build_part_display(
            part_type=part_type,
            title=str(part.title or ""),
            call_id=str(part.call_id or ""),
        )
    omitted_detail = part_type in {"tool", "patch", "reasoning", "compaction"}
    payload: dict[str, Any] = {
        "id": part.id,
        "message_id": part.message_id,
        "type": part_type,
        "state": part.state,
        "call_id": part.call_id or "",
        "title": part.title or "",
        "output": (
            "" if omitted_detail else (text_output if text_output is not None else "")
        ),
        "input": {"tool": display.get("tool", "")} if part_type == "tool" else {},
        "meta": {},
        "position": int(part.position or 0),
        "message_position": int(getattr(part, "message_position", 0) or 0),
        "display": display,
        "detail_loaded": not omitted_detail,
    }
    if part_type == "tool":
        payload["tool"] = display.get("tool", "")
    return payload
