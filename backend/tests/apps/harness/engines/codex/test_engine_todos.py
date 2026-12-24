"""The pinned Codex runtime keeps the chat's todo list with its own update_plan.

Chats that started with OpenCuria's todo tool keep that one instead.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from apps.harness.engines.codex import tools as codex_tools
from apps.harness.models.sessions import HarnessPart, HarnessSession
from common.generated import realtime_frontend as frontend_events
from tests.apps.harness.engines.codex.codex_fixtures import fixture_run
from tests.apps.harness.engines.codex.service_fixtures import (
    Responses,
    assert_settled,
    cold_service,
    finish,
    native_delegation,
    new_session,
)
from tests.apps.harness.support.helpers import stored_todos


def _plan(*steps: tuple[str, str]) -> dict[str, Any]:
    """Return a model's update_plan call."""
    plan = [{"step": step, "status": status} for step, status in steps]
    return Responses.tool("update_plan", plan=plan)


def _offered(request: dict[str, Any]) -> set[str]:
    return {str(tool.get("name")) for tool in request["body"]["tools"]}


def _published(data, session: HarnessSession) -> list[list[tuple[str, str]]]:
    """Return the todo lists clients of *session* received."""
    return [
        [(todo["content"], todo["status"]) for todo in payload["todos"]]
        for name, payload in data.events
        if name == frontend_events.HARNESS_TODO_UPDATED
        and payload["session_id"] == str(session.id)
    ]


@pytest.mark.django_db(transaction=True)
async def test_a_new_chat_keeps_its_list_with_the_native_plan(runtime) -> None:
    data = runtime
    data.provider.script = [
        _plan(("Read", "completed"), ("Rotate local-secret-key", "in_progress")),
        Responses.text(),
        _plan(("Edit", "completed"), ("Test", "pending")),
        Responses.text("Changed."),
        _plan(),
        Responses.text("Cleared."),
    ]
    session = new_session(data)
    assistant = await finish(data, session)
    assert_settled(data, session, assistant)
    first = [("Read", "completed"), ("Rotate [redacted]", "in_progress")]
    assert stored_todos(session) == first
    assert _published(data, session) == [first]
    # The plan is the list itself, not a tool row in the timeline.
    assert not HarnessPart.objects.filter(message=assistant, type="tool").exists()

    # A later turn of the resumed thread still has the plan and changes it.
    cold_service(data)
    session = HarnessSession.objects.get(id=session.id)
    await finish(data, session, "Continue")
    second = [("Edit", "completed"), ("Test", "pending")]
    assert stored_todos(session) == second
    await finish(data, session, "Clear the plan")
    assert stored_todos(session) == []
    assert _published(data, session) == [first, second, []]

    for request in data.provider.requests:
        assert "update_plan" in _offered(request)
        assert "todowrite" not in _offered(request)
    assert "todowrite" not in session.engine_state["codex_dynamic_tools"]


@pytest.mark.django_db(transaction=True)
async def test_an_existing_chat_keeps_the_todo_tool_it_started_with(
    runtime, monkeypatch
) -> None:
    data = runtime
    todos = [{"content": "Read", "status": "in_progress"}]
    data.provider.script = [
        Responses.text("Started before update_plan was offered."),
        Responses.tool("todowrite", todos=todos),
        Responses.text(),
    ]
    session = new_session(data)
    with monkeypatch.context() as before:
        before.setattr(codex_tools, "_keeps_todo_tool", lambda *_, **__: True)
        await finish(data, session)
    assert "todowrite" in session.engine_state["codex_dynamic_tools"]

    cold_service(data)
    session = HarnessSession.objects.get(id=session.id)
    await finish(data, session, "Continue")
    assert stored_todos(session) == [("Read", "in_progress")]
    assert _published(data, session) == [[("Read", "in_progress")]]
    for request in data.provider.requests:
        assert "todowrite" in _offered(request)
        assert "update_plan" not in _offered(request)


@pytest.mark.django_db(transaction=True)
async def test_a_subagent_plan_does_not_change_the_list(runtime) -> None:
    data = runtime
    data.provider.script = [_plan(("Delegate", "in_progress")), Responses.text()]
    session = new_session(data)
    await finish(data, session)

    native_delegation(data.provider, child_call=_plan(("Child step", "pending")))
    session = HarnessSession.objects.get(id=session.id)
    await finish(data, session, "Delegate")
    child = HarnessSession.objects.get(parent=session)
    outputs = [
        item["output"]
        for request in data.provider.requests
        if "NATIVE_CHILD_PROMPT" in json.dumps(request["body"]["input"][:4])
        for item in request["body"]["input"]
        if item.get("type") == "function_call_output"
    ]
    assert outputs == ["Plan updated"]
    assert stored_todos(session) == [("Delegate", "in_progress")]
    assert stored_todos(child) == []
    assert _published(data, session) == [[("Delegate", "in_progress")]]
    assert _published(data, child) == []


@pytest.mark.parametrize(
    "options",
    [
        {
            "tool": "update_plan",
            "args": {"plan": [{"step": "Read", "status": "in_progress"}]},
            "agent": "plan",
            "mode": "plan",
        },
        {
            "tool": "exec",
            "code": (
                "await tools.update_plan("
                '{plan:[{step:"Read",status:"in_progress"}]}); text("ok");'
            ),
        },
    ],
    ids=["plan-mode", "code-mode-model"],
)
async def test_the_native_plan_reaches_the_todo_list(tmp_path, options) -> None:
    result, events, *_ = await fixture_run(tmp_path, **options)
    assert result.output == "Local done."
    assert [event for event in events if event["type"] == "todo_updated"] == [
        {
            "type": "todo_updated",
            "step": 1,
            "native": True,
            "todos": [{"content": "Read", "status": "in_progress"}],
        }
    ]
