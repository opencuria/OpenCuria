"""A failing tool answers the model; only unexpected failures are logged, without text."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel

from apps.harness.access.base import MissingAccessor
from apps.harness.agents.definitions import get_agent
from apps.harness.contracts.engine import RunOptions
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import Tool, ToolContext, ToolError, ToolResult
from apps.harness.tools.invocation import (
    AuthorizedToolDispatcher,
    DispatchScope,
    PendingToolCall,
)
from tests.support.rendered_logs import SECRET, rendered_logs


class FailingArgs(BaseModel):
    pass


class FailingTool(Tool[FailingArgs]):
    """Raises the exception it was built with."""

    name = "failing"
    permission_key = "failing"
    description = "Fail."
    args_schema = FailingArgs

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def execute(
        self, args: BaseModel | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        raise self.error


async def _run(error: Exception) -> tuple[Any, list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    registry = default_tool_registry()
    registry.register(FailingTool(error))
    dispatcher = AuthorizedToolDispatcher(
        tools=registry, accessor=MissingAccessor("w"), emit=emit
    )
    outcome = await dispatcher._dispatch_tool_call(
        PendingToolCall("c1", FailingTool.name, {}),
        DispatchScope(
            ctx=ToolContext(
                session_id="s",
                workspace_id="w",
                accessor=MissingAccessor("w"),
                agent_name="build",
                registry=registry,
            ),
            agent=get_agent("build"),
            mode="build",
            opts=RunOptions(session_id="s", workspace_id="w", auto_approve=True),
            depth=0,
            max_depth=1,
        ),
        step=1,
    )
    return outcome, events


@pytest.mark.parametrize(
    ("error", "logged"),
    [
        (RuntimeError(f"stderr quoted {SECRET}"), True),
        (ToolError(f"grep failed with exit 2: {SECRET}"), False),
    ],
    ids=["unexpected", "tool-error"],
)
async def test_the_model_sees_the_failure_and_the_log_never_its_text(
    error: Exception, logged: bool
) -> None:
    with rendered_logs() as logs:
        outcome, events = await _run(error)

    assert SECRET in str(outcome.message.content)
    assert events[-1]["type"] == "tool_error"
    if logged:
        logs.assert_secret_safe("tool_execution_failed")
    else:
        assert not logs.events("tool_execution_failed")
    assert SECRET not in logs.text
