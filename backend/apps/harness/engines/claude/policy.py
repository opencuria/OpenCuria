"""Claude Code tool identity and permission-policy helpers."""

from __future__ import annotations

import os
import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

import structlog

from apps.harness.access.guest import HARNESS_WORKSPACE_ROOT, LINUX_GUEST, GuestPlatform
from apps.harness.agents.definitions import AgentDefinition, canonical_subagent_type
from apps.harness.permissions.evaluator import (
    ASK,
    DENY,
    PermissionEvaluator,
    combine_decisions,
)
from apps.harness.tools.base import Tool, ToolRegistry
from apps.harness.tools.shell import (
    detect_external_directory,
    shell_permission_action,
)

from .servers import managed_wire_name

log = structlog.get_logger(__name__)

# Claude Code native tools mapped to OpenCuria registry/policy keys.
NATIVE_TOOL_KEYS: dict[str, str] = {
    "Bash": "bash",
    "Read": "read",
    "Write": "write",
    "Edit": "edit",
    "NotebookEdit": "edit",
    "Glob": "glob",
    "Grep": "grep",
    "Task": "task",
    "Agent": "task",
    "TaskStop": "task",
    "TaskCreate": "task",
    "TaskUpdate": "task",
    "TaskGet": "task",
    "TaskList": "task",
    "TaskOutput": "task",
    # Ultracode's dynamic workflows orchestrate subagents, so they share the
    # task permission and are offered only when ultracode is on.
    "Workflow": "task",
    "AskUserQuestion": "question",
    "WebFetch": "webfetch",
    "WebSearch": "websearch",
    "Skill": "skill",
    "TodoWrite": "todowrite",
    "ExitPlanMode": "exit_plan_mode",
}


@dataclass(frozen=True)
class ToolScope:
    """Where a Claude tool call runs: registry, agent, rules, mode and depth."""

    tools: ToolRegistry
    agent: AgentDefinition
    evaluator: PermissionEvaluator
    mode: str
    depth: int
    max_depth: int
    #: Skills selected for the run (the CLI's Skill tool offers only these).
    selected_skills: Collection[str] = ()
    #: Root scope of an ultracode run: the only place Workflow is offered.
    ultracode: bool = False
    #: Working directory relative native paths are resolved against.
    cwd: str | None = None
    #: The workspace guest whose native paths the CLI reports.
    guest: GuestPlatform = LINUX_GUEST


#: Native CLI tools OpenCuria may offer, with their registry tool.
_NATIVE_TOOLS: tuple[tuple[str, str], ...] = (
    ("Bash", "bash"),
    ("Read", "read"),
    ("Write", "write"),
    ("Edit", "edit"),
    ("NotebookEdit", "edit"),
    ("Glob", "glob"),
    ("Grep", "grep"),
    ("Task", "task"),
    ("TaskStop", "task"),
    ("Workflow", "task"),
    ("WebFetch", "webfetch"),
    ("WebSearch", "websearch"),
    ("Skill", "skill"),
)
#: Argument fields that carry the permission action, by permission key.
_PATH_FIELDS = ("file_path", "path", "notebook_path")
_ACTION_FIELDS: dict[str, tuple[str, ...]] = {
    "read": _PATH_FIELDS,
    "edit": _PATH_FIELDS,
    "write": _PATH_FIELDS,
    "list": _PATH_FIELDS,
    "glob": ("path",),
    "grep": ("path", "pattern"),
    "webfetch": ("url",),
    "websearch": ("query",),
    "task": ("description", "prompt"),
    "todowrite": ("skill",),
    "skill": ("skill",),
    "exit_plan_mode": ("skill",),
}
#: Permission keys whose action is a workspace path.
_PATH_KEYS = frozenset({"read", "edit", "write", "list", "glob", "grep"})
#: Native tools that need the CLI's own UI, with the reason they are denied.
_HOST_UI_DENIALS = {
    "ExitPlanMode": "ExitPlanMode requires an OpenCuria build-mode restart",
    "AskUserQuestion": "Use the OpenCuria question tool instead",
}
#: Title prefixes of native calls without a registry tool to render them.
_TITLE_PREFIXES = {
    "WebFetch": "WebFetch",
    "WebSearch": "WebSearch",
    "Read": "Read",
    "Write": "Write",
    "Edit": "Edit",
    "NotebookEdit": "NotebookEdit",
    "Glob": "Glob",
    "Grep": "Grep",
    "Task": "Subagent",
    "Agent": "Subagent",
    "TaskCreate": "Subagent",
    "TaskStop": "Subagent",
}
_UNKNOWN_MCP_TOOL = "__unknown_mcp_tool__"
_UNKNOWN_TOOL = "__unknown_tool__"
#: (decision, event tool, safe action, human-readable title)
Decision = tuple[str, str, str, str]


def original_name(tool: Tool | None) -> str:
    """Return the source name of a renamed (e.g. MCP proxy) tool, else ""."""
    return str(getattr(tool, "original_name", "") or "")


def _first_field(arguments: dict[str, Any], fields: tuple[str, ...]) -> str:
    """Return the first truthy argument among *fields* as text ("" if none)."""
    return str(next((arguments[f] for f in fields if arguments.get(f)), ""))


def _canonical_path(
    path: object, cwd: str | None = None, guest: GuestPlatform = LINUX_GUEST
) -> str:
    r"""Canonicalize a workspace VM path before granular permission matching.

    Guest-native spellings of workspace files (``C:\workspace\a``) match
    the same rules as ``/workspace/a``. Native paths outside the workspace
    keep their spelling, so workspace rules never match them.
    """
    value = str(path or "")
    if not value:
        return ""
    mapped = guest.to_workspace_path(value)
    if mapped is None:
        return value
    value = mapped
    if not os.path.isabs(value):
        value = os.path.join(cwd or HARNESS_WORKSPACE_ROOT, value)
    return os.path.normpath(value)


def _lookup(tools: ToolRegistry, name: str) -> Tool | None:
    """Find a registry tool by name, else by a unique original (source) name."""
    try:
        return tools.get(name)
    except KeyError:
        pass
    if name.strip().lower() in tools:
        return None
    candidates = [
        tool
        for tool in tools.list()
        if original_name(tool).strip().lower() == name.strip().lower()
    ]
    return candidates[0] if len(candidates) == 1 else None


def _registered_identity(
    registered: Tool, arguments: dict[str, Any]
) -> tuple[str, str, str]:
    """Return the identity of a call to a registry tool."""
    return (
        registered.name,
        registered.permission_key or registered.name,
        _action(registered.name, arguments, registered),
    )


def tool_identity(
    source_name: str,
    arguments: dict[str, Any],
    tools: ToolRegistry,
    *,
    cwd: str | None = None,
    guest: GuestPlatform = LINUX_GUEST,
) -> tuple[str, str, str]:
    """Return (event tool, permission key, action) for Claude tool calls."""
    raw_name = str(source_name or "")
    wire_name = managed_wire_name(raw_name)
    if wire_name is not None:
        # A configured MCP tool is always resolved by the exact registry wire
        # name; never reinterpret source names as Claude-native tool names.
        registered = _lookup(tools, wire_name)
        return (
            _registered_identity(registered, arguments)
            if registered is not None
            else (wire_name, _UNKNOWN_MCP_TOOL, "")
        )
    if raw_name in {"WebSearch", "WebFetch"}:
        key = raw_name.lower()
        return key, key, _first_field(arguments, _ACTION_FIELDS[key])
    if raw_name.startswith("mcp__"):
        return _mcp_identity(raw_name, arguments, tools)
    if raw_name in NATIVE_TOOL_KEYS:
        return _native_identity(raw_name, arguments, tools, cwd, guest)
    try:
        registered = tools.get(raw_name)
    except KeyError:
        return raw_name, _UNKNOWN_TOOL, ""
    return _registered_identity(registered, arguments)


def _mcp_identity(
    raw_name: str, arguments: dict[str, Any], tools: ToolRegistry
) -> tuple[str, str, str]:
    """Return the identity of an ``mcp__server__tool`` call by its tool name."""
    parts = raw_name.split("__", 2)
    tool_name = parts[2] if len(parts) == 3 else ""
    try:
        registered = tools.get(tool_name) if tool_name else None
    except KeyError:
        registered = None
    if registered is None:
        return tool_name or raw_name, _UNKNOWN_MCP_TOOL, ""
    return _registered_identity(registered, arguments)


def _native_identity(
    raw_name: str,
    arguments: dict[str, Any],
    tools: ToolRegistry,
    cwd: str | None,
    guest: GuestPlatform,
) -> tuple[str, str, str]:
    """Return the identity of a native CLI tool call (paths canonicalized)."""
    key = NATIVE_TOOL_KEYS[raw_name]
    try:
        registered = tools.get(key)
    except KeyError:
        registered = None
    if raw_name == "Workflow":
        action = workflow_label(arguments)
    else:
        action = _action(key, arguments, registered)
    if registered is None:
        return raw_name, key, action
    # Normalize native edit paths while retaining the harness event and
    # permission identity (notably Write -> write, Edit -> edit).
    permission_key = registered.permission_key or key
    if permission_key.lower() in _PATH_KEYS:
        action = _canonical_path(_first_field(arguments, _PATH_FIELDS), cwd, guest)
    return registered.name, permission_key, action


def _action(name: str, arguments: dict[str, Any], registered: Tool | None) -> str:
    """Extract the same non-secret action strings as the native harness."""
    source_name = original_name(registered)
    if source_name:
        return source_name
    key = ((registered.permission_key if registered else "") or name or "").lower()
    if key in ("bash", "process"):
        return shell_permission_action(arguments)
    return _first_field(arguments, _ACTION_FIELDS.get(key, ()))


_WORKFLOW_META_NAME = re.compile(r"""\bname\s*:\s*(['"`])([^'"`\n]{1,120})\1""")


def workflow_label(arguments: dict[str, Any]) -> str:
    """Name a Workflow call by its saved name, script file or script meta name."""
    name = str(arguments.get("name") or "").strip()
    if name:
        return name
    script_path = str(arguments.get("scriptPath") or "").strip()
    if script_path:
        return os.path.basename(script_path)
    match = _WORKFLOW_META_NAME.search(str(arguments.get("script") or "")[:4000])
    return match.group(2).strip() if match else ""


def registry_tool_identity(
    source_name: str,
    arguments: dict[str, Any],
    tools: ToolRegistry,
) -> tuple[str, str, str]:
    """Resolve a normalized configured SDK tool name through the registry."""
    registered = _lookup(tools, source_name)
    if registered is None:
        return source_name, _UNKNOWN_TOOL, ""
    return _registered_identity(registered, arguments)


def _call_identity(
    raw_source: str, arguments: dict[str, Any], scope: ToolScope
) -> tuple[str, str, str]:
    """Route a call to the native, managed-MCP or registry identity."""
    # Explicit hook routing prevents native names such as Write being treated
    # as similarly named registry tools, and MCP wire identities stay exact.
    if managed_wire_name(raw_source) is not None or raw_source in NATIVE_TOOL_KEYS:
        return tool_identity(
            raw_source, arguments, scope.tools, cwd=scope.cwd, guest=scope.guest
        )
    parts = raw_source.split("__", 2)
    if raw_source.startswith("mcp__") and len(parts) == 3:
        return parts[-1], _UNKNOWN_MCP_TOOL, ""
    return registry_tool_identity(raw_source, arguments, scope.tools)


def _unavailable_reason(
    raw: str, key: str, arguments: dict[str, Any], scope: ToolScope
) -> str | None:
    """Return why a call is unavailable in its scope, None if it is available."""
    if raw in {"Task", "Agent"}:
        if scope.depth >= scope.max_depth:
            return "Subagent depth limit reached"
        try:
            canonical_subagent_type(str(arguments.get("subagent_type") or ""))
        except ValueError:
            return "Unsupported OpenCuria subagent type"
    # Match CLI availability at the hook/callback boundary as well. Agent is
    # the current wire alias for Task; other task-management tools are not
    # implicitly authorized just because they share the task permission key.
    native_name = "Task" if raw == "Agent" else raw
    if raw in NATIVE_TOOL_KEYS and native_name not in native_tools_for_claude(scope):
        return "Native tool is unavailable in this scope"
    if key == "todowrite" and scope.depth > 0:
        return "TodoWrite is unavailable to subagents"
    return _HOST_UI_DENIALS.get(raw)


def decide_tool(
    source_name: str, arguments: dict[str, Any], scope: ToolScope
) -> Decision:
    """Return decision, event tool, safe action and human-readable title."""
    raw = str(source_name or "")
    event_tool, key, action = _call_identity(raw, arguments, scope)
    if key.startswith("__unknown_"):
        return DENY, event_tool, action, event_tool
    reason = _unavailable_reason(raw, key, arguments, scope)
    if reason is not None:
        return DENY, event_tool, action, reason
    try:
        registered: Tool | None = scope.tools.get(event_tool)
    except KeyError:
        registered = None
    if registered is None and not (
        raw in {"WebSearch", "WebFetch", "Skill"}
        or (raw.startswith("mcp__") and event_tool)
    ):
        return DENY, event_tool, action, event_tool
    if raw == "Skill" and str(arguments.get("skill", "") or "") not in set(
        scope.selected_skills
    ):
        return DENY, event_tool, action, "Skill is not selected in OpenCuria"
    policy = scope.evaluator.for_agent(scope.agent.permissions)
    title = _title(raw, action, arguments, registered)
    if raw in {"WebFetch", "WebSearch", "Skill"}:
        return policy.evaluate(key, action, mode=scope.mode), event_tool, action, title
    decision = policy.evaluate(key, action, mode=scope.mode)
    if (
        scope.mode == "plan"
        and registered is not None
        and getattr(registered, "execution_tool", False)
    ):
        decision = combine_decisions(decision, ASK)
    if (
        key in ("bash", "process")
        and action
        and detect_external_directory(action, scope.guest)
    ):
        decision = combine_decisions(
            decision,
            policy.evaluate(key, action, mode=scope.mode, external_directory=True),
        )
    return decision, event_tool, action, title


def _title(
    raw: str, action: str, arguments: dict[str, Any], registered: Tool | None
) -> str:
    """Return the human-readable title of a call."""
    if raw == "Skill":
        return f"Skill: {arguments.get('skill', '') or ''}"[:240]
    if raw == "Workflow":
        # Shares the task registry entry for permissions, not its argument shape.
        return f"Workflow: {action}"[:240] if action else "Workflow"
    if registered is not None and raw not in {"WebFetch", "WebSearch"}:
        return _registered_title(registered, arguments, action)
    if raw == "Bash":
        return str(arguments.get("command", "Bash"))[:240]
    prefix = _TITLE_PREFIXES.get(raw)
    return f"{prefix}: {action}"[:240] if prefix else raw


def _registered_title(registered: Tool, arguments: dict[str, Any], action: str) -> str:
    """Return a registry tool's own title of the call's (path-normalized) args."""
    normalized = dict(arguments)
    if "path" in registered.args_schema.model_fields:
        path = (
            normalized.get("path")
            or normalized.get("file_path")
            or normalized.get("notebook_path")
        )
        if path is not None:
            normalized["path"] = path
    try:
        return registered.title(registered.coerce_args(normalized))
    except Exception:
        # Titles are labels only; a tool that cannot render one is named.
        log.debug(
            "claude_tool_title_failed",
            tool=registered.name,
            exc_info=True,
            secret_safe=True,
        )
        return f"{registered.name}: {action}"[:240] or registered.name


def tool_schemas_for_claude(scope: ToolScope) -> list[dict[str, Any]]:
    """Return registered tool schemas visible to Claude Code."""
    schemas: list[dict[str, Any]] = []
    policy = scope.evaluator.for_agent(scope.agent.permissions)
    for registered in scope.tools.list():
        name = (registered.name or "").strip().lower()
        if name == "task" and scope.depth >= scope.max_depth:
            continue
        if name == "todowrite" and scope.depth > 0:
            continue
        key = registered.permission_key or registered.name
        if scope.agent.name == "explore" and (
            name.startswith("mcp_") or key.startswith("mcp_")
        ):
            continue
        if policy.evaluate(key, "", mode=scope.mode) == DENY:
            continue
        schemas.append(
            {
                "name": registered.name,
                "description": registered.description,
                "input_schema": registered.parameters_schema(),
            }
        )
    return schemas


def _native_offered(cli_name: str, scope: ToolScope) -> bool:
    """Return whether a native tool may be offered at all in *scope*."""
    if cli_name == "Workflow" and not scope.ultracode:
        return False
    if cli_name in {"Task", "Workflow"} and scope.depth >= scope.max_depth:
        return False
    if scope.agent.name == "explore" and cli_name in {
        "Task",
        "TaskStop",
        "Workflow",
        "Skill",
    }:
        return False
    return not (cli_name == "Skill" and not scope.selected_skills)


def _native_permission_key(
    cli_name: str, registry_name: str, scope: ToolScope
) -> str | None:
    """Return the permission key of an offerable native tool, None if not."""
    if not _native_offered(cli_name, scope):
        return None
    if cli_name in {"WebSearch", "WebFetch", "Skill"}:
        return registry_name
    try:
        registered = scope.tools.get(registry_name)
    except KeyError:
        return None
    return registered.permission_key or registry_name


def native_tools_for_claude(scope: ToolScope) -> list[str]:
    """Build a small allowlist of Claude Code built-ins for this registry.

    Workflow is offered only with ``ultracode`` (root scope of an ultracode
    run) and, as it spawns subagents, under the same limits as Task.
    """
    policy = scope.evaluator.for_agent(scope.agent.permissions)
    names: list[str] = []
    for cli_name, registry_name in _NATIVE_TOOLS:
        key = _native_permission_key(cli_name, registry_name, scope)
        if key is not None and policy.evaluate(key, "", mode=scope.mode) != DENY:
            names.append(cli_name)
    return names


__all__ = [
    "ASK",
    "DENY",
    "NATIVE_TOOL_KEYS",
    "Decision",
    "ToolScope",
    "decide_tool",
    "native_tools_for_claude",
    "original_name",
    "registry_tool_identity",
    "tool_identity",
    "tool_schemas_for_claude",
    "workflow_label",
]
