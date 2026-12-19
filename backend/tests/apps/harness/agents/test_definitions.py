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
        "browser_login": "allow",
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
    assert evaluator.evaluate("edit", "/workspace/a.py", mode="") == "ask"
    assert evaluator.evaluate("write", "/workspace/a.py", mode="") == "ask"
    assert evaluator.evaluate("bash", "git status", mode="") == "allow"
    assert evaluator.evaluate("bash", "git log --oneline", mode="") == "allow"
    assert evaluator.evaluate("bash", "ls -la", mode="") == "allow"
    assert evaluator.evaluate("bash", "cat README.md", mode="") == "allow"
    assert evaluator.evaluate("bash", "rm -rf /tmp/x", mode="") == "allow"
    assert evaluator.evaluate("bash", "sudo reboot", mode="") == "allow"
    assert evaluator.evaluate("process", "sleep 60", mode="") == "allow"
    assert evaluator.evaluate("read", "/workspace/a.py", mode="") == "allow"
    assert "question tool" in agent.system_prompt
    assert "open questions" in agent.system_prompt


def test_explore_is_read_only() -> None:
    """Explore denies edits/destructive bash, allows research tools."""
    from apps.harness.permissions.evaluator import PermissionEvaluator

    evaluator = PermissionEvaluator(agent_rules=dict(get_agent("explore").permissions))
    assert evaluator.evaluate("edit", "/workspace/a.py", mode="") == "deny"
    assert evaluator.evaluate("write", "/workspace/a.py", mode="") == "deny"
    assert evaluator.evaluate("bash", "git diff", mode="") == "allow"
    assert evaluator.evaluate("bash", "ls", mode="") == "allow"
    assert (
        evaluator.evaluate("bash", "find /workspace -name '*.py'", mode="") == "allow"
    )
    assert (
        evaluator.evaluate("bash", "rg --line-number pattern /workspace", mode="")
        == "allow"
    )
    assert evaluator.evaluate("bash", "grep -rn pattern /workspace", mode="") == "allow"
    assert evaluator.evaluate("bash", "rm -rf /tmp/x", mode="") == "deny"
    assert evaluator.evaluate("bash", "sudo reboot", mode="") == "deny"
    assert evaluator.evaluate("read", "/workspace/a.py", mode="") == "allow"
    assert evaluator.evaluate("grep", "/workspace", mode="") == "allow"
    assert evaluator.evaluate("process", "", mode="") == "deny"
    assert evaluator.evaluate("browser_login", "", mode="") == "deny"
    assert get_agent("explore").steps is None


def test_computer_use_agents_may_sign_in_with_stored_logins() -> None:
    from apps.harness.permissions.evaluator import PermissionEvaluator

    rules = dict(get_agent("computeruse").permissions)
    evaluator = PermissionEvaluator(agent_rules=rules)
    assert evaluator.evaluate("browser_login", "", mode="") == "allow"
    assert evaluator.evaluate("bash", "ls", mode="") == "deny"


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
        assert evaluator.evaluate("question", "", mode="") == "deny"
    build_eval = PermissionEvaluator(agent_rules=dict(get_agent("build").permissions))
    assert build_eval.evaluate("question", "", mode="") == "allow"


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
