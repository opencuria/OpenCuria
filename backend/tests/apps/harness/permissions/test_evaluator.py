"""Tests for the permission evaluator (OpenCode semantics)."""

from __future__ import annotations

import pytest
import structlog

from apps.harness.permissions.evaluator import PermissionEvaluator, combine_decisions


def test_default_is_allow() -> None:
    """No rules means allow."""
    evaluator = PermissionEvaluator()
    assert evaluator.evaluate("read", "/workspace/a.txt", mode="") == "allow"
    assert evaluator.evaluate("bash", "ls", mode="") == "allow"


def test_reserved_defaults() -> None:
    """doom_loop defaults to ask; external_directory falls through to allow."""
    evaluator = PermissionEvaluator()
    assert (
        evaluator.evaluate("read", "/srv/x", external_directory=True, mode="")
        == "allow"
    )
    assert evaluator.evaluate("bash", "ls", doom_loop=True, mode="") == "ask"


def test_last_match_wins() -> None:
    """Later rules override earlier ones in the same dict."""
    # Insertion order decides: a later matching tool pattern wins.
    ordered = PermissionEvaluator(global_rules={"*": "ask", "bash": "allow"})
    assert ordered.evaluate("bash", "ls", mode="") == "allow"
    assert ordered.evaluate("read", "x", mode="") == "ask"


def test_wildcards_star_and_question() -> None:
    """* and ? wildcards match tool names."""
    evaluator = PermissionEvaluator(global_rules={"re*": "deny", "???h": "ask"})
    assert evaluator.evaluate("read", "f", mode="") == "deny"
    assert evaluator.evaluate("bash", "ls", mode="") == "ask"
    assert evaluator.evaluate("glob", "p", mode="") == "allow"


def test_granular_patterns_last_match_wins() -> None:
    """Granular per-tool patterns apply last-match-wins on the action."""
    evaluator = PermissionEvaluator(
        global_rules={
            "edit": {"*": "ask", "/workspace/src/**": "allow"},
        }
    )
    assert evaluator.evaluate("edit", "/workspace/src/a.py", mode="") == "allow"
    assert evaluator.evaluate("edit", "/workspace/other.py", mode="") == "ask"


def test_invalid_decision_rejected() -> None:
    """Unknown decision strings raise ValueError."""
    with pytest.raises(
        ValueError, match=r"^Invalid permission 'sometimes' in rule 'bash'$"
    ):
        PermissionEvaluator(global_rules={"bash": "sometimes"})
    with pytest.raises(
        ValueError, match=r"^Invalid permission 'maybe' in rule 'bash/src/\*'$"
    ):
        PermissionEvaluator(global_rules={"bash": {"src/*": "maybe"}})


def test_mode_merge_global_agent_mode() -> None:
    """Layers merge global -> agent -> mode; deny always wins."""
    evaluator = PermissionEvaluator(
        global_rules={"*": "ask"},
        agent_rules={"bash": "allow"},
        mode_rules={"plan": {"bash": "ask", "edit": "deny"}},
    )
    assert evaluator.evaluate("bash", "ls", mode="") == "allow"
    assert evaluator.evaluate("bash", "ls", mode="plan") == "ask"
    assert evaluator.evaluate("edit", "f", mode="plan") == "deny"
    assert evaluator.evaluate("read", "f", mode="plan") == "ask"
    assert evaluator.evaluate("read", "f", mode="") == "ask"


def test_deny_wins_over_merged_allow() -> None:
    """A deny in any layer beats allow from another layer."""
    evaluator = PermissionEvaluator(
        global_rules={"bash": "deny"},
        agent_rules={"bash": "allow"},
        mode_rules={"build": {"bash": "allow"}},
    )
    assert evaluator.evaluate("bash", "ls", mode="") == "deny"
    assert evaluator.evaluate("bash", "ls", mode="build") == "deny"


def test_reserved_keys_overridable() -> None:
    """Explicit rules can override reserved-key defaults."""
    evaluator = PermissionEvaluator(
        global_rules={"doom_loop": "deny", "external_directory": "ask"}
    )
    assert evaluator.evaluate("bash", "x", doom_loop=True, mode="") == "deny"
    assert (
        evaluator.evaluate("read", "/srv/x", external_directory=True, mode="") == "ask"
    )


def test_external_directory_does_not_bypass_tool_deny() -> None:
    """Fall-through still applies bash deny rules (e.g. explore)."""
    evaluator = PermissionEvaluator(
        agent_rules={"bash": {"*": "allow", "rm *": "deny"}}
    )
    assert (
        evaluator.evaluate("bash", "rm /etc/passwd", external_directory=True, mode="")
        == "deny"
    )
    assert (
        evaluator.evaluate("bash", "cat /etc/passwd", external_directory=True, mode="")
        == "allow"
    )


def test_default_global_rules_do_not_gate_env() -> None:
    """Built-in rules allow env reads; explicit granular rules still match."""
    from apps.harness.permissions.evaluator import DEFAULT_GLOBAL_RULES

    evaluator = PermissionEvaluator(global_rules=dict(DEFAULT_GLOBAL_RULES))
    assert evaluator.evaluate("read", "/workspace/.env", mode="") == "allow"
    assert evaluator.evaluate("read", "/etc/app.env.local", mode="") == "allow"
    assert evaluator.evaluate("read", ".env", mode="") == "allow"
    custom = PermissionEvaluator(global_rules={"read": {"*.env": "ask"}})
    assert custom.evaluate("read", "/workspace/.env", mode="") == "ask"
    assert custom.evaluate("read", ".env", mode="") == "ask"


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
    assert policy.evaluate("bash", "ls", mode="") == "ask"
    assert policy.evaluate("edit", "f", mode="") == "deny"
    assert policy.evaluate("read", "f", mode="") == "allow"
    layered = PermissionEvaluator(
        global_rules={"*": "ask"}, agent_rules={"bash": "allow"}
    )
    assert layered.evaluate("bash", "ls", mode="") == "allow"


def test_agent_policy_forwards_mode_and_reserved_keys() -> None:
    """Mode slices and reserved keys apply in both combined policies."""
    base = PermissionEvaluator(mode_rules={"plan": {"bash": "ask"}})
    policy = base.for_agent({"external_directory": "deny"})
    assert policy.evaluate("bash", "ls", mode="") == "allow"
    assert policy.evaluate("bash", "ls", mode="plan") == "ask"
    assert (
        policy.evaluate("bash", "cat /etc/x", external_directory=True, mode="")
        == "deny"
    )
    assert policy.evaluate("bash", "ls", doom_loop=True, mode="") == "ask"
    assert base.for_agent(None).evaluate("bash", "ls", mode="") == "allow"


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


def test_a_rule_for_another_tool_never_ends_the_search() -> None:
    evaluator = PermissionEvaluator(global_rules={"read": "deny", "bash": "ask"})

    assert evaluator.evaluate("bash", "ls", mode="") == "ask"


def test_granular_rules_without_a_matching_pattern_fall_through() -> None:
    evaluator = PermissionEvaluator(global_rules={"edit": {"src/*": "deny"}})

    assert evaluator.evaluate("edit", "docs/readme.md", mode="") == "allow"
    assert evaluator.evaluate("edit", "src/main.py", mode="") == "deny"


@pytest.mark.parametrize(
    ("action", "decision"),
    [
        ("/workspace/.env", "deny"),
        ("/workspace/app/.env", "deny"),
        (".env", "deny"),
        ("/workspace/.env.example", "allow"),
        ("/workspace/.env/notes", "allow"),
        # A directory has no basename: the empty rule pattern matches nothing.
        ("/workspace/dir/", "allow"),
    ],
)
def test_granular_patterns_also_match_the_basename(action: str, decision: str) -> None:
    """``.env`` names the file anywhere, as in OpenCode."""
    evaluator = PermissionEvaluator(global_rules={"read": {".env": "deny", "": "deny"}})

    assert evaluator.evaluate("read", action, mode="") == decision


def test_a_call_without_an_action_is_the_empty_action() -> None:
    evaluator = PermissionEvaluator(global_rules={"bash": {"*": "allow", "?*": "ask"}})

    assert evaluator.evaluate("bash", mode="") == "allow"
    assert evaluator.evaluate("bash", "", mode="") == "allow"
    assert evaluator.evaluate("bash", "ls", mode="") == "ask"
    policy = evaluator.for_agent(None)
    assert policy.evaluate("bash", mode="") == "allow"
    assert policy.evaluate("bash", "ls", mode="") == "ask"


def test_reserved_keys_carry_no_action() -> None:
    """Granular reserved-key rules see the empty action only."""
    rules = {"*": "deny", "?*": "allow"}
    doom = PermissionEvaluator(global_rules={"doom_loop": rules})
    external = PermissionEvaluator(global_rules={"external_directory": rules})

    assert doom.evaluate("bash", "ls", doom_loop=True, mode="") == "deny"
    assert external.evaluate("bash", "ls", external_directory=True, mode="") == "deny"


@pytest.mark.parametrize("key", ["doom_loop", "external_directory"])
def test_reserved_keys_follow_only_the_active_mode(key: str) -> None:
    """An inactive mode's rules never decide a reserved key; the active mode's do."""
    evaluator = PermissionEvaluator(
        global_rules={key: "ask"},
        mode_rules={"plan": {"*": "deny"}, "build": {key: "allow"}},
    )

    def decide(mode: str) -> str:
        return evaluator.evaluate(
            "bash",
            "ls",
            mode=mode,
            doom_loop=key == "doom_loop",
            external_directory=key == "external_directory",
        )

    assert decide("") == "ask"
    assert decide("review") == "ask"
    assert decide("build") == "allow"
    assert decide("plan") == "deny"


def test_an_inactive_mode_never_lifts_the_doom_loop_default() -> None:
    evaluator = PermissionEvaluator(mode_rules={"build": {"doom_loop": "allow"}})

    assert evaluator.evaluate("bash", "ls", doom_loop=True, mode="") == "ask"
    assert evaluator.evaluate("bash", "ls", mode="plan", doom_loop=True) == "ask"
    assert evaluator.evaluate("bash", "ls", mode="build", doom_loop=True) == "allow"


def test_an_inactive_mode_never_lets_external_paths_skip_tool_rules() -> None:
    evaluator = PermissionEvaluator(
        global_rules={"bash": "deny"},
        mode_rules={"build": {"external_directory": "allow"}},
    )

    def decide(mode: str) -> str:
        return evaluator.evaluate("bash", "ls /srv", mode=mode, external_directory=True)

    assert decide("plan") == "deny"
    assert decide("build") == "allow"


def test_default_allows_are_logged_with_tool_and_action() -> None:
    evaluator = PermissionEvaluator(global_rules={"read": "deny"})

    with structlog.testing.capture_logs() as logs:
        evaluator.evaluate("bash", "ls", mode="")
        evaluator.evaluate("read", "x", mode="")

    assert logs == [
        {
            "event": "permission_default_allow",
            "tool": "bash",
            "action": "ls",
            "log_level": "debug",
        }
    ]
