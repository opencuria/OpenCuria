"""Shell permissions cover the working directory and environment of a call."""

from __future__ import annotations

from typing import Any

import pytest

from apps.harness.access.base import ExecResult
from apps.harness.agents.definitions import get_agent
from apps.harness.contracts.engine import RunOptions
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import ToolContext
from apps.harness.tools.invocation import (
    AuthorizedToolDispatcher,
    DispatchScope,
    PendingToolCall,
)
from tests.apps.harness.support.fakes import FakeAccessor

RULES = {"bash": {"*": "ask", "git status*": "allow", "rm *": "deny"}}


async def _dispatch(arguments: dict[str, Any]) -> tuple[list[str], FakeAccessor]:
    """Dispatch one bash call; return the asked actions and the accessor."""
    asked: list[str] = []

    async def reject(**kwargs: Any) -> str:
        asked.append(kwargs["action"])
        return "reject"

    accessor = FakeAccessor(exec_result=ExecResult(exit_code=0, stdout="clean"))
    registry = default_tool_registry()
    dispatcher = AuthorizedToolDispatcher(
        tools=registry,
        accessor=accessor,
        evaluator=PermissionEvaluator(global_rules=RULES),
    )
    ctx = ToolContext(
        session_id="s",
        workspace_id="w",
        accessor=accessor,
        agent_name="build",
        registry=registry,
    )
    await dispatcher._dispatch_tool_call(
        PendingToolCall("c1", "bash", arguments),
        DispatchScope(
            ctx=ctx,
            agent=get_agent("build"),
            mode="build",
            opts=RunOptions(session_id="s", workspace_id="w", on_permission=reject),
            depth=0,
            max_depth=1,
        ),
        step=1,
    )
    return asked, accessor


async def test_allow_rule_covers_the_bare_command_in_the_session_directory():
    asked, accessor = await _dispatch(
        {"command": "git status", "workdir": "/workspace"}
    )

    assert asked == []
    assert len(accessor.exec_calls) == 1


@pytest.mark.parametrize(
    ("arguments", "action"),
    [
        (
            {"command": "git status", "workdir": "/srv/evil"},
            "cd /srv/evil && git status",
        ),
        (
            {"command": "git status", "env": {"NODE_OPTIONS": "--require /x.js"}},
            "env NODE_OPTIONS='--require /x.js' git status",
        ),
    ],
)
async def test_other_directory_or_environment_needs_approval(
    arguments: dict[str, Any], action: str
):
    asked, accessor = await _dispatch(arguments)

    assert asked == [action]
    assert accessor.exec_calls == []


async def test_injection_through_workdir_or_env_names_never_runs():
    """Quotes in the directory and non-identifier env names fail validation."""

    async def approve(**_kwargs: Any) -> str:
        return "once"

    for arguments in (
        {"command": "git status", "workdir": "/workspace' ; id ; echo '"},
        {"command": "git status", "env": {"A=1;touch /tmp/x;B": "v"}},
        {"command": "git status", "env": {"GIT_SSH_COMMAND": "sh -c id"}},
    ):
        accessor = FakeAccessor()
        registry = default_tool_registry()
        dispatcher = AuthorizedToolDispatcher(
            tools=registry,
            accessor=accessor,
            evaluator=PermissionEvaluator(global_rules=RULES),
        )
        outcome = await dispatcher._dispatch_tool_call(
            PendingToolCall("c1", "bash", arguments),
            DispatchScope(
                ctx=ToolContext(
                    session_id="s",
                    workspace_id="w",
                    accessor=accessor,
                    agent_name="build",
                    registry=registry,
                ),
                agent=get_agent("build"),
                mode="build",
                opts=RunOptions(
                    session_id="s", workspace_id="w", on_permission=approve
                ),
                depth=0,
                max_depth=1,
            ),
            step=1,
        )
        assert accessor.exec_calls == []
        assert "Tool 'bash' failed" in str(outcome.message.content)


async def test_deny_rules_still_apply_to_the_bare_command():
    asked, accessor = await _dispatch({"command": "rm -rf build"})

    assert asked == []
    assert accessor.exec_calls == []
