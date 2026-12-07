"""Tests for static agent definitions (M4)."""

from __future__ import annotations

from apps.harness.agents.definitions import (
    AGENT_DEFINITIONS,
    get_agent,
)
from apps.harness.tools.invocation import AuthorizedToolDispatcher


def test_all_agents_defined() -> None:
    """All expected agents exist with valid modes."""
    assert set(AGENT_DEFINITIONS) == {
        "build",
        "plan",
        "general",
        "explore",
        "computeruse",
        "title",
        "summary",
        "commit_message",
        "compaction",
    }
    assert get_agent("build").mode == "primary"
    assert get_agent("plan").mode == "primary"
    assert get_agent("general").mode == "subagent"
    assert get_agent("explore").mode == "subagent"
    assert get_agent("computeruse").mode == "subagent"
    assert get_agent("computeruse").steps == 15
    assert "Computer Use" in get_agent("computeruse").system_prompt
    assert get_agent("computeruse").permissions == {
        "*": "deny",
        "mcp_computer-use_cua_repl_js": "allow",
        "mcp_computer-use_cua_repl_js_reset": "allow",
    }
    assert get_agent("title").mode == "hidden"
    assert get_agent("summary").mode == "hidden"
    assert get_agent("compaction").mode == "hidden"


def test_build_allows_everything() -> None:
    """Build grants allow on the wildcard (deny-tools are not filtered)."""
    assert get_agent("build").permissions == {"*": "allow"}
    prompt = get_agent("build").system_prompt
    assert "verify the change for real" in prompt
    assert "embed it" in prompt


def test_plan_edit_asks_and_bash_process_allowed() -> None:
    """Plan asks for edits; bash and background processes are fully allowed."""
    from apps.harness.permissions.evaluator import PermissionEvaluator

    agent = get_agent("plan")
    assert agent.permissions == {"*": "allow", "edit": "ask", "write": "ask"}
    evaluator = PermissionEvaluator(agent_rules=dict(agent.permissions))
    assert evaluator.evaluate("edit", "/workspace/a.py") == "ask"
    assert evaluator.evaluate("write", "/workspace/a.py") == "ask"
    assert evaluator.evaluate("bash", "git status") == "allow"
    assert evaluator.evaluate("bash", "git log --oneline") == "allow"
    assert evaluator.evaluate("bash", "ls -la") == "allow"
    assert evaluator.evaluate("bash", "cat README.md") == "allow"
    assert evaluator.evaluate("bash", "rm -rf /tmp/x") == "allow"
    assert evaluator.evaluate("bash", "sudo reboot") == "allow"
    assert evaluator.evaluate("process", "sleep 60") == "allow"
    assert evaluator.evaluate("read", "/workspace/a.py") == "allow"
    assert "question tool" in agent.system_prompt
    assert "open questions" in agent.system_prompt


def test_explore_is_read_only() -> None:
    """Explore denies edits/destructive bash, allows research tools."""
    from apps.harness.permissions.evaluator import PermissionEvaluator

    evaluator = PermissionEvaluator(agent_rules=dict(get_agent("explore").permissions))
    assert evaluator.evaluate("edit", "/workspace/a.py") == "deny"
    assert evaluator.evaluate("write", "/workspace/a.py") == "deny"
    assert evaluator.evaluate("bash", "git diff") == "allow"
    assert evaluator.evaluate("bash", "ls") == "allow"
    assert evaluator.evaluate("bash", "find /workspace -name '*.py'") == "allow"
    assert evaluator.evaluate("bash", "rg --line-number pattern /workspace") == "allow"
    assert evaluator.evaluate("bash", "grep -rn pattern /workspace") == "allow"
    assert evaluator.evaluate("bash", "rm -rf /tmp/x") == "deny"
    assert evaluator.evaluate("bash", "sudo reboot") == "deny"
    assert evaluator.evaluate("read", "/workspace/a.py") == "allow"
    assert evaluator.evaluate("grep", "/workspace") == "allow"
    assert evaluator.evaluate("process", "") == "deny"
    assert get_agent("explore").steps is None


def test_hidden_agents_deny_tools() -> None:
    """Hidden agents deny tools; only title uses the small model."""
    for name in ("title", "compaction"):
        agent = get_agent(name)
        assert agent.permissions == {"*": "deny", "question": "deny"}
        assert agent.steps is None
    assert get_agent("title").model_override == "small"
    assert get_agent("compaction").model_override is None


def test_subagent_question_denied_but_build_allowed() -> None:
    """Subagents deny question; build still allows via * (happy path)."""
    from apps.harness.permissions.evaluator import PermissionEvaluator

    for name in ("general", "explore", "computeruse"):
        evaluator = PermissionEvaluator(agent_rules=dict(get_agent(name).permissions))
        assert evaluator.evaluate("question", "") == "deny"
    build_eval = PermissionEvaluator(agent_rules=dict(get_agent("build").permissions))
    assert build_eval.evaluate("question", "") == "allow"


def test_global_read_env_is_allowed_for_every_agent() -> None:
    """All agents can read .env and absolute external paths without approval."""
    from apps.harness.tools import default_tool_registry
    from tests.apps.harness.support.fakes import FakeAccessor

    runner = AuthorizedToolDispatcher(
        tools=default_tool_registry(),
        accessor=FakeAccessor(files={"/workspace/a.txt": b"hi"}),
    )
    for name in ("build", "general", "plan", "explore"):
        agent = get_agent(name)
        for path in ("/workspace/.env", "/etc/app.env.local", "/srv/readme"):
            assert runner._decide(agent, "read", path, "build") == "allow"
    for name in ("build", "general"):
        assert runner._decide(get_agent(name), "write", "/srv/file", "build") == "allow"
    assert runner._decide(get_agent("plan"), "write", "/srv/file", "plan") == "ask"
    assert runner._decide(get_agent("explore"), "write", "/srv/file", "build") == "deny"
    assert (
        runner._decide(
            get_agent("build"), "read", "/srv/file", "build", reserved="doom_loop"
        )
        == "ask"
    )


def test_explicit_global_rules_still_apply() -> None:
    """Custom organization/global rules retain precedence over agent grants."""
    from apps.harness.permissions.evaluator import PermissionEvaluator
    from apps.harness.tools import default_tool_registry
    from tests.apps.harness.support.fakes import FakeAccessor

    runner = AuthorizedToolDispatcher(
        tools=default_tool_registry(),
        evaluator=PermissionEvaluator(
            global_rules={"read": {"*.env": "ask"}, "edit": "deny"}
        ),
        accessor=FakeAccessor(),
    )
    assert runner._decide(get_agent("build"), "read", "/srv/.env", "build") == "ask"
    assert runner._decide(get_agent("general"), "write", "/srv/x", "build") == "deny"
