"""The Claude permission bridge decides like the native harness runner."""

from __future__ import annotations

from typing import Any

import pytest

from apps.harness.agents.definitions import get_agent
from apps.harness.contracts.engine import RunOptions
from apps.harness.engines.claude.permissionbridge import PermissionBridge, ToolPolicy
from apps.harness.native.runner import HarnessRunner
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.tools import default_tool_registry
from tests.apps.harness.engines.claude.bridge_fixtures import PersistNoteTool


@pytest.mark.parametrize(
    ("agent_name", "mode", "global_rules", "mode_rules", "tool", "action", "expected"),
    [
        ("plan", "plan", {}, {}, "Bash", "git status", "allow"),
        ("plan", "plan", {}, {}, "Bash", "git branch -D fixture", "allow"),
        ("build", "plan", {}, {}, "Bash", "git branch -D fixture", "allow"),
        ("general", "plan", {}, {}, "Bash", "git branch -D fixture", "allow"),
        ("plan", "plan", {}, {}, "Edit", "/workspace/a.txt", "ask"),
        ("build", "plan", {}, {}, "Edit", "/workspace/a.txt", "allow"),
        ("general", "plan", {}, {}, "Edit", "/workspace/a.txt", "allow"),
        ("plan", "plan", {}, {}, "Write", "/workspace/a.txt", "ask"),
        ("build", "plan", {}, {}, "Write", "/workspace/a.txt", "allow"),
        ("general", "plan", {}, {}, "Write", "/workspace/a.txt", "allow"),
        ("plan", "build", {}, {}, "Edit", "/workspace/a.txt", "ask"),
        ("plan", "plan", {"bash": "ask"}, {}, "Bash", "echo hi", "ask"),
        ("build", "build", {"bash": "deny"}, {}, "Bash", "echo hi", "deny"),
        (
            "general",
            "plan",
            {},
            {"plan": {"bash": "deny"}},
            "Bash",
            "echo hi",
            "deny",
        ),
        (
            "plan",
            "build",
            {},
            {"build": {"edit": "ask"}},
            "Write",
            "/workspace/a.txt",
            "ask",
        ),
        (
            "general",
            "build",
            {},
            {"build": {"edit": "ask"}},
            "edit",
            "/workspace/a.txt",
            "ask",
        ),
        (
            "build",
            "build",
            {"external_directory": "ask"},
            {},
            "bash",
            "cat /etc/hosts",
            "ask",
        ),
        (
            "plan",
            "plan",
            {"external_directory": "deny"},
            {},
            "process_start",
            "cat /etc/hosts",
            "deny",
        ),
        ("general", "build", {}, {}, "process_start", "echo ok", "allow"),
        ("plan", "plan", {}, {}, "process_start", "rm -rf /workspace/tmp", "allow"),
        ("plan", "plan", {}, {}, "mcp_fixture_persist", "persist_note", "allow"),
        (
            "build",
            "build",
            {"fixture.persist_note": "ask"},
            {},
            "mcp_fixture_persist",
            "persist_note",
            "ask",
        ),
    ],
)
def test_native_harness_and_claude_bridge_permission_decision_parity(
    fake_accessor,
    agent_name: str,
    mode: str,
    global_rules: dict[str, Any],
    mode_rules: dict[str, dict[str, Any]],
    tool: str,
    action: str,
    expected: str,
) -> None:
    """Both engines merge native policy layers identically for each scope."""
    from apps.harness.tools.shell import detect_external_directory

    evaluator = PermissionEvaluator(
        global_rules=global_rules,
        mode_rules=mode_rules,
    )
    registry = default_tool_registry()
    if tool == "mcp_fixture_persist":
        registry.register(PersistNoteTool())
    native = object.__new__(HarnessRunner)
    native.tools = registry
    native.evaluator = evaluator
    agent = get_agent(agent_name)
    harness_tool = {"Bash": "bash", "Write": "write", "Edit": "edit"}.get(tool, tool)
    external = harness_tool in {"bash", "process_start"} and detect_external_directory(
        action
    )
    native_decision = native._decide(
        agent,
        harness_tool,
        action,
        mode,
        reserved="external_directory" if external else None,
    )
    claude_decision = PermissionBridge(
        ToolPolicy(
            tools=registry,
            evaluator=evaluator,
            agent=agent,
            mode=mode,
            max_depth=2,
        ),
        options=RunOptions(),
    ).decide(
        tool,
        (
            {"command": action}
            if tool in {"Bash", "bash", "process", "process_start"}
            else {"text": action}
            if tool == "mcp_fixture_persist"
            else {"file_path": action}
            if tool in {"Write", "Edit"}
            else {"path": action}
        ),
    )[0]
    assert native_decision == expected
    assert claude_decision == expected
