"""Tests for the permission evaluator (OpenCode semantics)."""

from __future__ import annotations

import pytest

from apps.harness.permissions.evaluator import PermissionEvaluator, combine_decisions


def test_default_is_allow() -> None:
    """No rules means allow."""
    evaluator = PermissionEvaluator()
    assert evaluator.evaluate("read", "/workspace/a.txt") == "allow"
    assert evaluator.evaluate("bash", "ls") == "allow"


def test_reserved_defaults() -> None:
    """doom_loop defaults to ask; external_directory falls through to allow."""
    evaluator = PermissionEvaluator()
    assert evaluator.evaluate("read", "/tmp/x", external_directory=True) == "allow"
    assert evaluator.evaluate("bash", "ls", doom_loop=True) == "ask"


def test_last_match_wins() -> None:
    """Later rules override earlier ones in the same dict."""
    # Insertion order decides: a later matching tool pattern wins.
    ordered = PermissionEvaluator(global_rules={"*": "ask", "bash": "allow"})
    assert ordered.evaluate("bash", "ls") == "allow"
    assert ordered.evaluate("read", "x") == "ask"


def test_wildcards_star_and_question() -> None:
    """* and ? wildcards match tool names."""
    evaluator = PermissionEvaluator(global_rules={"re*": "deny", "???h": "ask"})
    assert evaluator.evaluate("read", "f") == "deny"
    assert evaluator.evaluate("bash", "ls") == "ask"
    assert evaluator.evaluate("glob", "p") == "allow"


def test_granular_patterns_last_match_wins() -> None:
    """Granular per-tool patterns apply last-match-wins on the action."""
    evaluator = PermissionEvaluator(
        global_rules={
            "edit": {"*": "ask", "/workspace/src/**": "allow"},
        }
    )
    assert evaluator.evaluate("edit", "/workspace/src/a.py") == "allow"
    assert evaluator.evaluate("edit", "/workspace/other.py") == "ask"


def test_invalid_decision_rejected() -> None:
    """Unknown decision strings raise ValueError."""
    with pytest.raises(ValueError, match="Invalid permission"):
        PermissionEvaluator(global_rules={"bash": "sometimes"})
    with pytest.raises(ValueError, match="Invalid permission"):
        PermissionEvaluator(global_rules={"bash": {"*": "maybe"}})


def test_mode_merge_global_agent_mode() -> None:
    """Layers merge global -> agent -> mode; deny always wins."""
    evaluator = PermissionEvaluator(
        global_rules={"*": "ask"},
        agent_rules={"bash": "allow"},
        mode_rules={"plan": {"bash": "ask", "edit": "deny"}},
    )
    assert evaluator.evaluate("bash", "ls") == "allow"
    assert evaluator.evaluate("bash", "ls", mode="plan") == "ask"
    assert evaluator.evaluate("edit", "f", mode="plan") == "deny"
    assert evaluator.evaluate("read", "f", mode="plan") == "ask"
    assert evaluator.evaluate("read", "f") == "ask"


def test_deny_wins_over_merged_allow() -> None:
    """A deny in any layer beats allow from another layer."""
    evaluator = PermissionEvaluator(
        global_rules={"bash": "deny"},
        agent_rules={"bash": "allow"},
        mode_rules={"build": {"bash": "allow"}},
    )
    assert evaluator.evaluate("bash", "ls") == "deny"
    assert evaluator.evaluate("bash", "ls", mode="build") == "deny"


def test_reserved_keys_overridable() -> None:
    """Explicit rules can override reserved-key defaults."""
    evaluator = PermissionEvaluator(
        global_rules={"doom_loop": "deny", "external_directory": "ask"}
    )
    assert evaluator.evaluate("bash", "x", doom_loop=True) == "deny"
    assert evaluator.evaluate("read", "/tmp/x", external_directory=True) == "ask"


def test_external_directory_does_not_bypass_tool_deny() -> None:
    """Fall-through still applies bash deny rules (e.g. explore)."""
    evaluator = PermissionEvaluator(
        agent_rules={"bash": {"*": "allow", "rm *": "deny"}}
    )
    assert (
        evaluator.evaluate("bash", "rm /etc/passwd", external_directory=True) == "deny"
    )
    assert (
        evaluator.evaluate("bash", "cat /etc/passwd", external_directory=True)
        == "allow"
    )


def test_default_global_rules_do_not_gate_env() -> None:
    """Built-in rules allow env reads; explicit granular rules still match."""
    from apps.harness.permissions.evaluator import DEFAULT_GLOBAL_RULES

    evaluator = PermissionEvaluator(global_rules=dict(DEFAULT_GLOBAL_RULES))
    assert evaluator.evaluate("read", "/workspace/.env") == "allow"
    assert evaluator.evaluate("read", "/etc/app.env.local") == "allow"
    assert evaluator.evaluate("read", ".env") == "allow"
    custom = PermissionEvaluator(global_rules={"read": {"*.env": "ask"}})
    assert custom.evaluate("read", "/workspace/.env") == "ask"
    assert custom.evaluate("read", ".env") == "ask"


@pytest.mark.parametrize(
    ("decisions", "expected"),
    [
        ((), "allow"),
        (("allow", "allow"), "allow"),
        (("allow", "ask"), "ask"),
        (("ask", "deny", "allow"), "deny"),
    ],
)
def test_combine_decisions_keeps_the_strictest(
    decisions: tuple[str, ...], expected: str
) -> None:
    """Combined decisions follow deny > ask > allow precedence."""
    assert combine_decisions(*decisions) == expected


def test_agent_policy_never_relaxes_the_base_policy() -> None:
    """An agent allow cannot lift a base ask, unlike an in-evaluator layer."""
    base = PermissionEvaluator(global_rules={"*": "ask", "read": "allow"})
    policy = base.for_agent({"bash": "allow", "edit": "deny"})
    assert policy.evaluate("bash", "ls") == "ask"
    assert policy.evaluate("edit", "f") == "deny"
    assert policy.evaluate("read", "f") == "allow"
    layered = PermissionEvaluator(
        global_rules={"*": "ask"}, agent_rules={"bash": "allow"}
    )
    assert layered.evaluate("bash", "ls") == "allow"


def test_agent_policy_forwards_mode_and_reserved_keys() -> None:
    """Mode slices and reserved keys apply in both combined policies."""
    base = PermissionEvaluator(mode_rules={"plan": {"bash": "ask"}})
    policy = base.for_agent({"external_directory": "deny"})
    assert policy.evaluate("bash", "ls") == "allow"
    assert policy.evaluate("bash", "ls", mode="plan") == "ask"
    assert policy.evaluate("bash", "cat /etc/x", external_directory=True) == "deny"
    assert policy.evaluate("bash", "ls", doom_loop=True) == "ask"
    assert base.for_agent(None).evaluate("bash", "ls") == "allow"


@pytest.mark.parametrize(
    ("evaluator", "expected"),
    [
        (PermissionEvaluator(), False),
        (PermissionEvaluator(global_rules={"bash": "ask"}), True),
        (PermissionEvaluator(agent_rules={"edit": "deny"}), True),
        (PermissionEvaluator(mode_rules={"plan": {"bash": "ask"}}), True),
    ],
)
def test_has_rules_reports_any_configured_layer(
    evaluator: PermissionEvaluator, expected: bool
) -> None:
    """Engines without per-call policy hooks ask whether any rule layer exists."""
    assert evaluator.has_rules is expected
