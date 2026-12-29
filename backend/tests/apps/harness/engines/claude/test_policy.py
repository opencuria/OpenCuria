"""Focused Claude policy tests for identity, paths and child scope."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

import pytest

from apps.harness.agents.definitions import canonical_subagent_type, get_agent
from apps.harness.contracts.engine import RunOptions
from apps.harness.engines.claude.permissionbridge import PermissionBridge, ToolPolicy
from apps.harness.engines.claude.policy import (
    Decision,
    ToolScope,
    decide_tool,
    tool_identity,
)
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.tools import default_tool_registry


@pytest.mark.parametrize("source_name", ["Write", "Edit", "NotebookEdit"])
@pytest.mark.parametrize(
    ("agent_name", "expected"),
    [("plan", "ask"), ("general", "allow"), ("explore", "deny")],
)
def test_plan_file_edits_follow_scoped_agent_permissions(
    source_name: str, agent_name: str, expected: str
) -> None:
    """Plan uses each agent's edit rules, not an unconditional mode-level ask."""
    decision, _event_tool, _action, _title = decide_tool(
        source_name,
        {"file_path": "/workspace/change.txt", "content": "x"},
        ToolScope(
            tools=default_tool_registry(),
            agent=get_agent(agent_name),
            evaluator=PermissionEvaluator(global_rules={"*": "allow"}),
            mode="plan",
            depth=1 if agent_name != "plan" else 0,
            max_depth=2,
        ),
    )
    assert decision == expected


def test_global_bash_ask_applies_to_plan_test_commands() -> None:
    bridge = PermissionBridge(
        ToolPolicy(
            tools=default_tool_registry(),
            evaluator=PermissionEvaluator(global_rules={"bash": "ask"}),
            agent=get_agent("plan"),
            mode="plan",
            max_depth=2,
        ),
        options=RunOptions(session_id="plan-ask"),
    )
    decision, *_ = bridge.decide(
        "Bash", {"command": "pytest -q"}, agent=get_agent("plan"), depth=0
    )
    assert decision == "ask"


def test_plan_child_edit_deny_overrides_agent_allow() -> None:
    tools = default_tool_registry()
    decision, *_ = decide_tool(
        "Write",
        {"file_path": "/workspace/blocked.txt", "content": "x"},
        ToolScope(
            tools=tools,
            agent=get_agent("general"),
            evaluator=PermissionEvaluator(global_rules={"edit": "deny"}),
            mode="plan",
            depth=1,
            max_depth=2,
        ),
    )
    assert decision == "deny"


def test_native_identity_is_explicit_and_file_paths_are_canonicalized() -> None:
    tools = default_tool_registry()
    evaluator = PermissionEvaluator(
        global_rules={"edit": {"/workspace/secret.txt": "deny"}}
    )

    decision, event_tool, action, _title = decide_tool(
        "Write",
        {"file_path": "../secret.txt", "content": "x"},
        ToolScope(
            tools=tools,
            agent=get_agent("build"),
            evaluator=evaluator,
            mode="build",
            depth=0,
            max_depth=2,
            cwd="/workspace/project",
        ),
    )
    assert (decision, event_tool, action) == (
        "deny",
        "write",
        "/workspace/secret.txt",
    )

    decision, event_tool, _action, _title = decide_tool(
        "Edit",
        {"file_path": "/workspace/notes.txt", "old_string": "a"},
        ToolScope(
            tools=tools,
            agent=get_agent("build"),
            evaluator=PermissionEvaluator(),
            mode="build",
            depth=0,
            max_depth=2,
        ),
    )
    assert (decision, event_tool) == ("allow", "edit")


@pytest.mark.parametrize(
    "wire_name",
    ["persist_note", "mcp__opencuria__persist_note"],
)
def test_native_and_mcp_identity_routes_remain_explicit(wire_name: str) -> None:
    from apps.harness.tools.base import ToolRegistry
    from tests.apps.harness.engines.claude.bridge_fixtures import PersistNoteTool

    tool = PersistNoteTool()
    registry = ToolRegistry()
    registry.register(tool)
    decision, event_tool, action, _title = decide_tool(
        wire_name,
        {"text": "payload"},
        ToolScope(
            tools=registry,
            agent=get_agent("build"),
            evaluator=PermissionEvaluator(global_rules={"*": "allow"}),
            mode="build",
            depth=0,
            max_depth=2,
        ),
    )
    assert (decision, event_tool, action) == (
        "allow",
        tool.name,
        tool.original_name,
    )


#: Identity of the bridge fixture's MCP tool.
_FIXTURE_TOOL = ("mcp_fixture_persist", "fixture.persist_note", "persist_note")


@pytest.mark.parametrize(
    ("source_name", "arguments", "identity"),
    [
        ("TodoWrite", {"todos": []}, ("todowrite", "todowrite", "")),
        (
            "WebFetch",
            {"url": "https://a.test"},
            ("webfetch",) * 2 + ("https://a.test",),
        ),
        ("WebSearch", {"query": "docs"}, ("websearch", "websearch", "docs")),
        ("mcp__other__mcp_fixture_persist", {}, _FIXTURE_TOOL),
        ("mcp_fixture_persist", {}, _FIXTURE_TOOL),
        # Only OpenCuria's own servers may use a tool's source name.
        ("mcp__opencuria__persist_note", {}, _FIXTURE_TOOL),
        ("mcp__other__persist_note", {}, ("persist_note", "__unknown_mcp_tool__", "")),
        ("mcp__other", {}, ("mcp__other", "__unknown_mcp_tool__", "")),
        ("persist_note", {}, ("persist_note", "__unknown_tool__", "")),
    ],
)
def test_every_call_has_one_permission_identity(
    source_name: str, arguments: dict[str, Any], identity: tuple[str, str, str]
) -> None:
    from tests.apps.harness.engines.claude.bridge_fixtures import PersistNoteTool

    registry = default_tool_registry()
    registry.register(PersistNoteTool())
    assert tool_identity(source_name, arguments, registry) == identity


def test_unknown_server_mcp_identity_fails_closed() -> None:
    decision, *_ = decide_tool(
        "mcp__other__persist_note",
        {"text": "payload"},
        ToolScope(
            tools=default_tool_registry(),
            agent=get_agent("build"),
            evaluator=PermissionEvaluator(global_rules={"*": "allow"}),
            mode="build",
            depth=0,
            max_depth=2,
        ),
    )
    assert decision == "deny"


def test_unknown_sdk_child_agent_alias_fails_closed() -> None:
    with pytest.raises(ValueError, match="Unknown Claude subagent type"):
        canonical_subagent_type("unknown-child")


@dataclass
class _Identities:
    """Subagent identities as the permission bridge reads them from the engine."""

    agent_parent_tool: dict[str, str]
    agent_type_raw: dict[str, str]
    agent_depth: dict[str, int]
    tool_events: dict[str, dict[str, Any]]
    started_subtasks: set[str] = field(default_factory=set)
    finished_subtasks: set[str] = field(default_factory=set)


def test_scope_never_escalates_unknown_or_unmapped_child_to_general(
    fake_accessor,
) -> None:
    tools = default_tool_registry()
    options = RunOptions(session_id="scope", workspace_id=fake_accessor.workspace_id)
    bridge = PermissionBridge(
        ToolPolicy(
            tools=tools,
            evaluator=PermissionEvaluator(global_rules={"*": "allow"}),
            agent=get_agent("build"),
            mode="build",
            max_depth=2,
        ),
        options=options,
    )

    engine = _Identities(
        agent_parent_tool={"valid": "task-call", "unknown-type": "task-call"},
        agent_type_raw={"valid": "general-purpose", "unknown-type": "researcher"},
        agent_depth={"valid": 1, "unknown-type": 1},
        tool_events={"task-call": {"tool": "task"}},
    )

    parent, child, depth = bridge.scope(engine, {"agent_id": "valid"})
    assert (parent, child.name, depth) == ("task-call", "general", 1)
    with pytest.raises(ValueError, match="Unknown Claude subagent type"):
        bridge.scope(engine, {"agent_id": "unknown-type"})
    with pytest.raises(ValueError, match="Unknown Claude subagent identity"):
        bridge.scope(engine, {"agent_id": "missing"})
    orphan = _Identities(
        agent_parent_tool={"orphan": "missing-call"},
        agent_type_raw={"orphan": "explorer"},
        agent_depth={},
        tool_events={},
    )
    with pytest.raises(ValueError, match="Unmapped Claude subagent identity"):
        bridge.scope(orphan, {"agent_id": "orphan"})


@pytest.mark.parametrize("source_name", ["Task", "Agent"])
@pytest.mark.parametrize("subagent_type", ["fork", "unknown", "", None])
def test_native_delegation_rejects_unscoped_children(
    source_name: str, subagent_type: str | None
) -> None:
    """New CLI fork defaults cannot inherit the root's tool/permission scope."""
    decision, *_ = decide_tool(
        source_name,
        {"subagent_type": subagent_type, "prompt": "Inspect the project"},
        ToolScope(
            tools=default_tool_registry(),
            agent=get_agent("build"),
            evaluator=PermissionEvaluator(global_rules={"*": "allow"}),
            mode="build",
            depth=0,
            max_depth=2,
        ),
    )
    assert decision == "deny"


@pytest.mark.parametrize("source_name", ["Task", "Agent"])
@pytest.mark.parametrize("subagent_type", ["general", "general-purpose", "explore"])
def test_native_delegation_keeps_scoped_children(
    source_name: str, subagent_type: str
) -> None:
    """Both delegated-call wire names retain the supported OpenCuria scopes."""
    decision, *_ = decide_tool(
        source_name,
        {"subagent_type": subagent_type, "prompt": "Inspect the project"},
        ToolScope(
            tools=default_tool_registry(),
            agent=get_agent("build"),
            evaluator=PermissionEvaluator(),
            mode="build",
            depth=0,
            max_depth=2,
        ),
    )
    assert decision == "allow"


@pytest.mark.parametrize(
    "source_name",
    ["Monitor", "Workflow", "SendMessage", "TaskCreate", "TaskUpdate", "TaskOutput"],
)
def test_unexposed_native_tools_cannot_borrow_an_allowed_permission_key(
    source_name: str,
) -> None:
    """A known task permission key must not authorize an absent native tool."""
    decision, *_ = decide_tool(
        source_name,
        {"command": "printf fixture", "task_id": "fixture"},
        ToolScope(
            tools=default_tool_registry(),
            agent=get_agent("build"),
            evaluator=PermissionEvaluator(global_rules={"*": "allow"}),
            mode="build",
            depth=0,
            max_depth=2,
        ),
    )
    assert decision == "deny"


def _decide_workflow(**overrides: Any) -> Decision:
    scope = ToolScope(
        tools=default_tool_registry(),
        agent=get_agent("build"),
        evaluator=PermissionEvaluator(global_rules={"*": "allow"}),
        mode="build",
        depth=0,
        max_depth=2,
        ultracode=True,
    )
    return decide_tool(
        "Workflow", {"name": "audit-routes"}, replace(scope, **overrides)
    )


def test_workflow_is_offered_only_at_the_root_of_ultracode_runs() -> None:
    decision, event_tool, action, title = _decide_workflow()
    assert (decision, event_tool, action, title) == (
        "allow",
        "task",
        "audit-routes",
        "Workflow: audit-routes",
    )
    assert _decide_workflow(ultracode=False)[0] == "deny"
    assert _decide_workflow(agent=get_agent("explore"))[0] == "deny"
    assert _decide_workflow(depth=2)[0] == "deny"
    # Workflow shares the task permission: a task deny also blocks it.
    assert (
        _decide_workflow(
            evaluator=PermissionEvaluator(global_rules={"*": "allow", "task": "deny"})
        )[0]
        == "deny"
    )


def _windows_decision(
    source_name: str, arguments: dict[str, Any], rules: dict[str, Any], guest=None
) -> tuple[str, str]:
    from apps.harness.access.guest import WINDOWS_GUEST

    decision, _event_tool, action, _title = decide_tool(
        source_name,
        arguments,
        ToolScope(
            tools=default_tool_registry(),
            agent=get_agent("build"),
            evaluator=PermissionEvaluator(global_rules=rules),
            mode="build",
            depth=0,
            max_depth=2,
            cwd="/workspace",
            guest=guest or WINDOWS_GUEST,
        ),
    )
    return decision, action


@pytest.mark.parametrize(
    "spelling",
    [
        "C:\\workspace\\secret\\key.pem",
        "c:/Workspace/secret/key.pem",
        "/c/workspace/secret/key.pem",
        "C:\\workspace\\src\\..\\secret\\key.pem",
    ],
)
def test_windows_native_paths_match_workspace_rules(spelling: str) -> None:
    """Every spelling the Windows CLI may report hits the same path rule."""
    rules = {"*": "allow", "read": {"*": "allow", "/workspace/secret/*": "deny"}}
    decision, action = _windows_decision("Read", {"file_path": spelling}, rules)
    assert (decision, action) == ("deny", "/workspace/secret/key.pem")


def test_windows_paths_outside_the_workspace_never_match_workspace_rules() -> None:
    """A native path outside C:\\workspace keeps its spelling (fail closed)."""
    rules = {"*": "allow", "read": {"*": "ask", "/workspace/*": "allow"}}
    decision, action = _windows_decision(
        "Read", {"file_path": "C:\\Users\\root\\.ssh\\id_rsa"}, rules
    )
    assert (decision, action) == ("ask", "C:\\Users\\root\\.ssh\\id_rsa")
    decision, action = _windows_decision(
        "Read", {"file_path": "C:\\workspace\\notes.txt"}, rules
    )
    assert (decision, action) == ("allow", "/workspace/notes.txt")


def test_windows_bash_external_paths_apply_external_directory_rules() -> None:
    """Native shell paths outside C:\\workspace trigger external_directory."""
    rules = {"*": "allow", "external_directory": "deny"}
    command = {"command": 'type "C:\\Users\\root\\secret.txt"'}
    assert _windows_decision("Bash", command, rules)[0] == "deny"
    assert _windows_decision("Bash", {"command": "ls /c/workspace"}, rules)[0] == (
        "allow"
    )


def test_linux_guest_keeps_the_existing_canonical_paths() -> None:
    """Linux guests canonicalize exactly as before."""
    from apps.harness.access.guest import LINUX_GUEST

    rules = {"*": "allow"}
    _decision, action = _windows_decision(
        "Read", {"file_path": "C:\\workspace\\a"}, rules, LINUX_GUEST
    )
    assert action == "/workspace/C:\\workspace\\a"
    assert (
        _windows_decision(
            "Bash",
            {"command": "ls /c/workspace"},
            {**rules, "external_directory": "deny"},
            LINUX_GUEST,
        )[0]
        == "deny"
    )
