"""The real pinned Claude CLI keeps the chat's todo list with its own TodoWrite.

A CLI release that drops or renames the tool fails here.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from apps.harness.media.tool_media import ToolMediaStore
from apps.harness.models.sessions import HarnessSession
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.runs.timeline import RunTimeline
from apps.harness.tools import default_tool_registry
from common.generated import realtime_frontend as frontend_events
from tests.apps.harness.engines.claude.claude_fixtures import (
    FixtureSessionStore,
    require_pinned_cli,
)
from tests.apps.harness.engines.claude.cli_fixtures import (
    CliFixtureOptions,
    CliRun,
    run_local_cli_fixture,
)
from tests.apps.harness.support.fakes import FakeAccessor
from tests.apps.harness.support.helpers import stored_todos

pytestmark = pytest.mark.django_db(transaction=True)

#: The credential the CLI fixture authenticates with.
_API_KEY = "sk-ant-test-fixture-only"


def _todo(content: str, status: str) -> dict[str, str]:
    return {"content": content, "status": status, "activeForm": f"{content}…"}


async def _write_todos(
    tmp_path: Path, todos: list[dict[str, str]], options: CliFixtureOptions
) -> CliRun:
    """Run one turn in which the model calls TodoWrite with *todos*."""
    await require_pinned_cli()
    run = await run_local_cli_fixture(
        tmp_path,
        tool_name="TodoWrite",
        tool_arguments={"todos": todos},
        tools=default_tool_registry(),
        **options,
    )
    assert run.result.output == "fixture answer"
    assert run.permissions == []
    return run


def _offered(run: CliRun) -> set[str]:
    return {
        str(tool.get("name")) for request in run.requests for tool in request["tools"]
    }


def _tool_output(run: CliRun) -> dict[str, Any]:
    """Return the CLI's own result of the turn's TodoWrite call."""
    (output,) = [
        event["output"]
        for event in run.events
        if event["type"] == "tool_completed" and event["tool"] == "todowrite"
    ]
    return json.loads(output)


async def _record(session: HarnessSession, run: CliRun) -> list[dict[str, Any]]:
    """Persist the run's events; return the todo events clients received."""
    published: list[dict[str, Any]] = []

    async def emit(event: str, data: dict[str, Any], workspace_id: str) -> None:
        if event == frontend_events.HARNESS_TODO_UPDATED:
            published.append(data)

    timeline = RunTimeline(
        messages=HarnessMessageRepository,
        parts=HarnessPartRepository,
        run_context=lambda key: {},
        emit=emit,
        media=ToolMediaStore(lambda _workspace_id: FakeAccessor()),
    )
    assistant = HarnessMessageRepository.create(
        session_id=session.id, role="assistant", content=""
    )
    for event in run.events:
        await timeline.record(session, assistant, event)
    return published


@pytest.mark.parametrize("mode", ["build", "plan"])
async def test_real_cli_stores_and_publishes_its_own_todo_list(
    tmp_path: Path, harness_session: HarnessSession, mode: str
) -> None:
    todos = [_todo("Read", "completed"), _todo(f"Rotate {_API_KEY}", "in_progress")]
    run = await _write_todos(tmp_path, todos, {"mode": mode})

    offered = _offered(run)
    assert "TodoWrite" in offered
    assert "mcp__opencuria__question" in offered
    assert "mcp__opencuria__todowrite" not in offered
    assert {"TaskCreate", "TaskUpdate", "TaskList", "TaskGet"}.isdisjoint(offered)

    (update,) = await _record(harness_session, run)
    stored = [("Read", "completed"), ("Rotate [redacted]", "in_progress")]
    assert stored_todos(harness_session) == stored
    assert [(todo["content"], todo["status"]) for todo in update["todos"]] == stored
    assert _API_KEY not in json.dumps(run.events)


async def test_real_cli_restores_its_todo_list_on_resume(
    tmp_path: Path, harness_session: HarnessSession
) -> None:
    store = FixtureSessionStore()
    options: CliFixtureOptions = {"store": store, "session_id": str(harness_session.id)}
    first = [_todo("Read", "completed"), _todo("Edit", "in_progress")]
    run = await _write_todos(tmp_path, first, options)
    assert _tool_output(run)["oldTodos"] == []
    await _record(harness_session, run)

    second = [_todo("Edit", "completed"), _todo("Test", "pending")]
    external_id = str(run.result.metadata["external_session_id"])
    resumed = await _write_todos(
        tmp_path, second, {**options, "external_session_id": external_id}
    )
    # The CLI itself still knows the list of the previous turn.
    assert _tool_output(resumed)["oldTodos"] == first
    await _record(harness_session, resumed)
    assert stored_todos(harness_session) == [("Edit", "completed"), ("Test", "pending")]
