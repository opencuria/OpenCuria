"""The real pinned Claude CLI asks the agents of a workflow for structured answers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from apps.harness.tools import default_tool_registry
from tests.apps.harness.engines.claude.claude_fixtures import require_pinned_cli
from tests.apps.harness.engines.claude.cli_fixtures import (
    api_final_message,
    api_tool_message,
    run_local_cli_fixture,
)

_SCRIPT = """export const meta = { name: 'count-notes', description: 'Count notes' }
const answer = await agent('COUNTING-AGENT', {
  schema: {
    type: 'object', properties: { count: { type: 'integer' } }, required: ['count'],
  },
})
return `counted ${answer.count} notes`
"""


def _model(payload: dict[str, Any], index: int) -> bytes:
    """Launch the workflow; its agent answers with the CLI's tool for that."""
    messages = json.dumps(payload["messages"])
    tools = {str(tool.get("name")) for tool in payload.get("tools") or []}
    answered = '"tool_result"' in messages
    if "COUNTING-AGENT" in json.dumps(payload["messages"][:1]) and not answered:
        assert "StructuredOutput" in tools
        return api_tool_message("StructuredOutput", "answer", {"count": 7})
    if "Workflow" in tools and not answered:
        return api_tool_message("Workflow", "workflow-call", {"script": _SCRIPT})
    return api_final_message(f"final-{index}")


@pytest.mark.parametrize("mode", ["build", "plan"])
async def test_an_agent_of_a_workflow_returns_its_structured_answer(
    tmp_path: Path, mode: str
) -> None:
    await require_pinned_cli()
    child_events: list[tuple[str, dict[str, Any]]] = []
    run = await run_local_cli_fixture(
        tmp_path,
        tool_name="",
        tool_arguments={},
        tools=default_tool_registry(),
        prompt="Count the notes.",
        mode=mode,
        effort="ultracode",
        responder=_model,
        child_events=child_events,
    )
    assert run.permissions == []
    shown = [
        event["type"]
        for _agent, event in child_events
        if event.get("call_id") == "answer"
    ]
    assert shown == ["tool_queued", "tool_started", "tool_completed"]
    assert "counted 7 notes" in json.dumps(run.requests[-1]["messages"])
