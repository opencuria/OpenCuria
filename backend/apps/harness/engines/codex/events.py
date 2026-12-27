"""Project native Codex items without changing the agent's tool contracts."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

MAX_OUTPUT = 100_000
NON_TOOL_ITEMS = {
    "userMessage",
    "hookPrompt",
    "agentMessage",
    "reasoning",
    "plan",
    "subAgentActivity",
    "contextCompaction",
}


def workspace_paths(
    item: dict[str, Any], to_workspace_path: Callable[[str], str | None]
) -> dict[str, Any]:
    r"""Return *item* with native guest paths of workspace files as /workspace.

    Native Windows Codex reports ``C:\workspace\...`` in ``cwd``, command
    actions, file changes and image paths. *to_workspace_path* is the guest's
    translation; paths it cannot place in the workspace keep their spelling.
    """

    def mapped(value: object) -> object:
        if not isinstance(value, str) or not value:
            return value
        path = to_workspace_path(value)
        return value if path is None else path

    result = dict(item)
    for key in ("cwd", "path", "savedPath"):
        if key in result:
            result[key] = mapped(result[key])
    for key in ("commandActions", "changes"):
        entries = result.get(key)
        if isinstance(entries, list):
            result[key] = [
                {**entry, "path": mapped(entry.get("path"))}
                if isinstance(entry, dict) and "path" in entry
                else entry
                for entry in entries
            ]
    return result


@dataclass
class _Shown:
    """How one native item is displayed: tool, title, arguments, result."""

    tool: str
    title: str
    args: dict[str, Any]
    output: object


_MEMORY_COMMAND_MARKERS = ("/memories/", "/memories_v2/", "$CODEX_HOME/memories")
_MEMORY_ROOTS = ("/memories/", "/memories_v2/")


def _command_action(action: dict[str, Any], args: dict[str, Any]) -> tuple[str, str]:
    """Return the display tool and title of a single-action command, or bash."""
    path = action.get("path") or ""
    kind = action.get("type")
    if kind == "read":
        args["path"] = path
        return "read", f"Read {path}"
    if kind == "listFiles":
        args["path"] = path
        return "list", f"List {path}".strip()
    if kind == "search":
        args.update(path=path, pattern=action.get("query") or "")
        return "grep", f"Grep {action.get('query') or ''}".strip()
    return "bash", f"$ {args['command']}"


def _command(item: dict[str, Any], _default: _Shown) -> _Shown:
    args = {"command": item.get("command", ""), "cwd": item.get("cwd", "")}
    shown = _Shown(
        "bash", f"$ {item.get('command', '')}", args, item.get("aggregatedOutput") or ""
    )
    actions = item.get("commandActions") or []
    if any(marker in args["command"] for marker in _MEMORY_COMMAND_MARKERS):
        shown.tool, shown.title = "memory", "Memory"
        args["operation"] = "Read/update native memory"
    elif len(actions) == 1:
        shown.tool, shown.title = _command_action(actions[0], args)
    return shown


def _file_change(item: dict[str, Any], _default: _Shown) -> _Shown:
    changes = item.get("changes", [])
    shown = _Shown("edit", "Edit files", {"changes": changes}, changes)
    if any(
        root in str(change.get("path", ""))
        for change in changes
        for root in _MEMORY_ROOTS
    ):
        shown.tool, shown.title = "memory", "Update memory"
        shown.args["operation"] = "Update"
    return shown


def _web_search(item: dict[str, Any], _default: _Shown) -> _Shown:
    return _Shown(
        "websearch",
        f"Search {item.get('query', '')}".strip(),
        {"query": item.get("query", ""), "action": item.get("action")},
        {"results": item.get("results"), "action": item.get("action")},
    )


def _mcp_tool_call(item: dict[str, Any], default: _Shown) -> _Shown:
    title = f"{item.get('server', 'MCP')}: {item.get('tool', 'tool')}"
    return _Shown(
        default.tool,
        title,
        {
            "name": title,
            "server": item.get("server"),
            "arguments": item.get("arguments"),
        },
        item.get("error") or item.get("result") or "",
    )


def _image_generation(item: dict[str, Any], _default: _Shown) -> _Shown:
    # The image result can be several MB of base64. Persist it only as a
    # checked attachment, never as truncated JSON or text.
    return _Shown(
        "image_generation",
        "Generate image",
        {
            "prompt": item.get("revisedPrompt", ""),
            "transparent_background": item.get("transparentBackground"),
        },
        {k: item.get(k) for k in ("savedPath", "status", "failure")},
    )


def _image_view(item: dict[str, Any], default: _Shown) -> _Shown:
    return _Shown(
        "read",
        f"Read {item.get('path', 'image')}",
        {"path": item.get("path", "")},
        default.output,
    )


def _collaboration(item: dict[str, Any], _default: _Shown) -> _Shown:
    name = str(item.get("tool", ""))
    return _Shown(
        "task" if name == "spawnAgent" else "tool_call",
        "Subagent: " + str(item.get("prompt") or name)[:160],
        {
            "name": name,
            "prompt": item.get("prompt"),
            "receiver_thread_ids": item.get("receiverThreadIds", []),
        },
        item.get("agentsStates") or {},
    )


def _dynamic_tool_call(item: dict[str, Any], default: _Shown) -> _Shown:
    shown = _Shown(
        default.tool,
        default.title,
        {"name": default.title, "arguments": item.get("arguments")},
        item.get("contentItems") or "",
    )
    if "memory" in default.title.lower():
        shown.tool = "memory"
        shown.args["operation"] = default.title
    return shown


def _function_call_output(item: dict[str, Any], default: _Shown) -> _Shown:
    default.output = item.get("output") or ""
    if "memor" in default.title.lower():
        default.tool = "memory"
        default.args["operation"] = default.title
    return default


def _memory(item: dict[str, Any], _default: _Shown) -> _Shown:
    return _Shown(
        "memory",
        "Memory citations",
        {"operation": "Recall", "thread_ids": item.get("threadIds", [])},
        {"entries": item.get("entries", [])},
    )


#: Native item type -> its display mapping; other types show as a generic call.
_PRESENTERS: dict[str, Callable[[dict[str, Any], _Shown], _Shown]] = {
    "commandExecution": _command,
    "fileChange": _file_change,
    "webSearch": _web_search,
    "mcpToolCall": _mcp_tool_call,
    "imageGeneration": _image_generation,
    "imageView": _image_view,
    "collabAgentToolCall": _collaboration,
    "dynamicToolCall": _dynamic_tool_call,
    "functionCallOutput": _function_call_output,
    "memory": _memory,
}


def presentation(item: dict[str, Any]) -> tuple[str, str, dict[str, Any], str]:
    """Return canonical display tool, title, arguments and bounded native result."""
    kind = item.get("type", "tool")
    title = str(item.get("tool") or item.get("name") or kind)
    args: dict[str, Any] = {"name": title, "native_type": kind}
    if "arguments" in item:
        args["arguments"] = item["arguments"]
    shown = _Shown("tool_call", title, args, item)
    presenter = _PRESENTERS.get(kind)
    if presenter is not None:
        shown = presenter(item, shown)
    output = shown.output
    return (
        shown.tool,
        shown.title[:500],
        shown.args,
        (output if isinstance(output, str) else json.dumps(output, ensure_ascii=False))[
            :MAX_OUTPUT
        ],
    )


@dataclass(frozen=True)
class _NativeCall:
    """One projected native tool call."""

    key: str
    item: dict[str, Any]
    tool: str
    title: str
    args: dict[str, Any]
    output: str
    parent: str | None

    def started(self) -> dict[str, Any]:
        """Return the call's identity and input event fields."""
        return {
            "step": 1,
            "call_id": self.key,
            "tool": self.tool,
            "title": self.title,
            "arguments": json.dumps(self.args, ensure_ascii=False),
        }


def has_failed(item: dict[str, Any]) -> bool:
    """Return whether a completed native item reports a failure."""
    return (
        item.get("status") in {"failed", "declined", "interrupted"}
        or item.get("exitCode", 0) not in {0, None}
        or bool(item.get("error") or item.get("failure"))
        or item.get("success") is False
    )


class CodexEventProjector:
    """Project native calls and child threads without engine or workspace access.

    The engine supplies live run inputs, event delivery and checked attachments.
    Projection owns only display mapping, buffering and balanced event lifecycles.
    """

    def __init__(
        self,
        *,
        emit: Callable[[dict[str, Any], str | None], Awaitable[None]],
        model: Callable[[], str],
        is_managed_tool: Callable[[str], bool],
        image_attachments: Callable[[dict[str, Any]], Awaitable[list[dict[str, Any]]]],
        to_workspace_path: Callable[[str], str | None] = lambda path: path,
    ) -> None:
        """Bind narrow ports; query run inputs when their events arrive."""
        self._emit = emit
        self._model = model
        self._is_managed_tool = is_managed_tool
        self._image_attachments = image_attachments
        self._to_workspace_path = to_workspace_path
        self.calls: dict[str, tuple[str, str | None]] = {}
        self.finished: set[str] = set()
        self.children: dict[str, dict[str, Any]] = {}
        self.early: list[dict[str, Any]] = []
        self.child_text: dict[str, str] = {}

    async def item(
        self, item: dict[str, Any], *, completed: bool, parent: str | None = None
    ) -> None:
        """Map observed tool items, including unknown future native tools."""
        kind, key = item.get("type"), str(item.get("id") or "")
        if kind == "subAgentActivity":
            await self._sub_agent_activity(item, key)
            return
        if not key or kind in NON_TOOL_ITEMS or self.is_managed(item):
            return
        if len(self.calls) >= 4096:
            raise ValueError("Codex native tool count limit reached")
        item = workspace_paths(item, self._to_workspace_path)
        call = _NativeCall(key, item, *presentation(item), parent)
        if key in self.finished:
            return
        if key not in self.calls:
            self.calls[key] = (call.tool, parent)
            await self._emit({"type": "tool_queued", **call.started()}, parent)
            await self._emit({"type": "tool_started", **call.started()}, parent)
        if kind == "collabAgentToolCall":
            await self.collaboration(item)
        if completed:
            await self._complete(call)

    async def _sub_agent_activity(self, item: dict[str, Any], key: str) -> None:
        """Open a native child announced by a started sub-agent activity."""
        if item.get("kind") != "started":
            return
        await self.collaboration(
            {
                "id": key,
                "tool": "spawnAgent",
                "receiverThreadIds": [item["agentThreadId"]],
                # This event identifies the child, but does not expose
                # its delegated instructions. Never use its name as a prompt.
                "agentPath": item.get("agentPath"),
                "model": item.get("model"),
                "reasoningEffort": item.get("reasoningEffort"),
            }
        )

    def is_managed(self, item: dict[str, Any]) -> bool:
        """Return whether the managed dispatcher already owns this call's lifecycle."""
        kind = item.get("type")
        if kind == "dynamicToolCall":
            return self._is_managed_tool(str(item.get("tool") or ""))
        if kind == "mcpToolCall":
            return self._is_managed_tool(
                f"mcp__{item.get('server')}__{item.get('tool')}"
            )
        return False

    async def _complete(self, call: _NativeCall) -> None:
        """Emit the terminal result (and file patches) of a completed call."""
        self.finished.add(call.key)
        item, parent = call.item, call.parent
        # Native image prompts/paths often arrive only on completion. Enrich
        # the existing call's input before its terminal result is persisted.
        await self._emit({"type": "tool_queued", **call.started()}, parent)
        failed = has_failed(item)
        attachments = [] if failed else await self._image_attachments(item)
        await self._emit(
            {
                "type": "tool_error" if failed else "tool_completed",
                "step": 1,
                "call_id": call.key,
                "tool": call.tool,
                "error" if failed else "output": call.output,
                "attachments": attachments,
            },
            parent,
        )
        if item.get("type") != "fileChange":
            return
        for change in item.get("changes", []):
            await self._emit(
                {
                    "type": "patch",
                    "step": 1,
                    "call_id": call.key,
                    "tool": "edit",
                    "path": change.get("path", ""),
                    "unified_diff": str(change.get("diff") or "")[:131072],
                },
                parent,
            )

    async def collaboration(self, item: dict[str, Any]) -> None:
        """Use native child IDs, not OpenCuria delegation or fabricated runs."""
        states = item.get("agentsStates") or {}
        for thread in item.get("receiverThreadIds", []):
            state = states.get(thread) or {}
            child = self.children.get(thread)
            if child is None:
                prompt = item.get("prompt")
                if not isinstance(prompt, str) or not prompt.strip():
                    prompt = None
                agent_path = item.get("agentPath") or ""
                native_model = str(item.get("model") or "")
                parent_model = self._model()
                provider = parent_model.split("/", 1)[0]
                model = (
                    provider + "/" + native_model.removeprefix("~")
                    if native_model
                    and not native_model.startswith(("chatgpt/", "openrouter/"))
                    else native_model or parent_model
                )
                child = self.children[thread] = {
                    "subtask_id": thread,
                    "parent_tool_use_id": item["id"],
                    "agent": "general",
                    "description": agent_path or prompt or "Subagent",
                    "agent_path": agent_path,
                    "prompt": prompt,
                    "model": model,
                    "reasoning_effort": item.get("reasoningEffort") or "",
                    "finished": False,
                }
                await self._emit({"type": "subtask_started", **child}, None)
                pending, self.early = self.early, []
                for event in pending:
                    if event.get("params", {}).get("threadId") == thread:
                        await self.child_notification(event)
                    else:
                        self.early.append(event)
            status = state.get("status")
            if status in {
                "completed",
                "errored",
                "shutdown",
                "notFound",
                "interrupted",
            }:
                await self.finish_child(
                    thread,
                    "completed"
                    if status == "completed"
                    else "aborted"
                    if status == "interrupted"
                    else "error",
                    str(state.get("message") or ""),
                )

    async def finish_child(self, thread: str, status: str, summary: str) -> None:
        """Emit a single terminal subtask even if wait repeats the same state."""
        child = self.children.get(thread)
        if child and not child["finished"]:
            child["finished"] = True
            await self._emit(
                {
                    **child,
                    "type": "subtask_finished",
                    "status": status,
                    "summary": summary[:MAX_OUTPUT],
                },
                None,
            )

    async def child_notification(self, message: dict[str, Any]) -> None:
        """Keep child text/tools out of the parent's answer, with bounded buffering."""
        method, params = message.get("method", ""), message.get("params", {})
        thread = params.get("threadId")
        if not thread or method not in {
            "item/started",
            "item/completed",
            "turn/completed",
        }:
            return
        child = self.children.get(thread)
        if child is None:
            if len(self.early) < 32 and len(json.dumps(message)) < 65536:
                self.early.append(message)
            return
        if child["finished"]:
            if (
                method != "item/started"
                or (params.get("item") or {}).get("type") != "userMessage"
            ):
                return
            # send_input/resume_agent may start another native turn in the
            # same child. Open a new projected activity without replaying text.
            child["finished"] = False
            child["subtask_id"] = f"{thread}:{params.get('turnId', '')}"
            await self._emit({"type": "subtask_started", **child}, None)
        child["turn_id"] = params.get("turnId") or (params.get("turn") or {}).get("id")
        parent = child["parent_tool_use_id"]
        if method == "turn/completed":
            turn = params.get("turn") or {}
            for item in turn.get("items", []):
                await self.child_item(item, parent)
            status = turn.get("status")
            await self.finish_child(
                thread,
                "completed"
                if status == "completed"
                else "aborted"
                if status == "interrupted"
                else "error",
                "",
            )
        else:
            item = params.get("item") or {}
            if method == "item/completed":
                await self.child_item(item, parent)
            else:
                await self.item(item, completed=False, parent=parent)

    async def child_item(self, item: dict[str, Any], parent: str) -> None:
        """Persist authoritative child text once and share native tool rendering."""
        if item.get("type") in {"agentMessage", "reasoning"}:
            key = str(item.get("id") or "")
            if key in self.child_text:
                return
            text = str(item.get("text") or "\n".join(item.get("summary") or []))
            self.child_text[key] = text[:MAX_OUTPUT]
            field = "text" if item["type"] == "agentMessage" else "reasoning"
            await self._emit(
                {
                    "type": "part_updated",
                    "step": 1,
                    "delta": {field: text[:MAX_OUTPUT]},
                },
                parent,
            )
        else:
            await self.item(item, completed=True, parent=parent)

    async def finish(self) -> None:
        """Close abandoned native tools and subtasks on all exit paths."""
        for key, (tool, parent) in self.calls.items():
            if key not in self.finished:
                await self._emit(
                    {
                        "type": "tool_error",
                        "step": 1,
                        "call_id": key,
                        "tool": tool,
                        "error": "Codex run ended before tool completion",
                    },
                    parent,
                )
                self.finished.add(key)
        for thread in self.children:
            await self.finish_child(thread, "aborted", "Parent Codex run ended")
