"""Question tool, patch parts, compaction and MCP mark-read."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from apps.harness.contracts.engine import RunOptions
from apps.harness.models.interactions import QuestionRequest
from apps.harness.native.provider_steps import ModelBinding
from apps.harness.native.runner import HarnessRunner
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.providers.base import (
    Delta,
    Usage,
)
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.harness.services import HarnessService
from apps.harness.tools import default_tool_registry
from tests.apps.harness.support.fakes import FakeProvider, tool_step


async def test_question_tool_pauses_until_resolve() -> None:
    """Question tool waits on on_question and resumes with answers."""
    gate = asyncio.Event()
    answers_box: list[list[Any]] = []

    async def on_question(**kwargs: Any) -> list[Any]:
        answers_box.append(list(kwargs.get("questions") or []))
        await gate.wait()
        return ["blue"]

    provider = FakeProvider(
        [
            tool_step(
                "question",
                {
                    "questions": [
                        {
                            "question": "Pick a color",
                            "options": [{"label": "blue"}],
                        }
                    ]
                },
            ),
            [Delta(text="thanks", usage=Usage(1, 1, 2))],
        ]
    )
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=default_tool_registry(),
        emit=emit,
    )
    task = asyncio.create_task(
        runner.run(
            "go",
            "build",
            "model",
            "build",
            RunOptions(on_question=on_question, auto_approve=True),
        )
    )
    await asyncio.sleep(0.05)
    assert not task.done()
    gate.set()
    result = await asyncio.wait_for(task, timeout=2.0)
    assert result.output == "thanks"
    assert answers_box
    assert events[-1]["type"] != "tool_error"


async def test_question_timeout_is_tool_error() -> None:
    """Question tool fails when on_question never resolves."""

    async def on_question(**kwargs: Any) -> list[Any]:
        await asyncio.sleep(1.0)
        return []

    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    provider = FakeProvider(
        [tool_step("question", {"questions": [{"question": "Hi?"}]})]
    )
    runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=default_tool_registry(),
        emit=emit,
    )
    await runner.run(
        "go",
        "build",
        "model",
        "build",
        RunOptions(on_question=on_question, question_timeout=0.05, auto_approve=True),
    )
    errors = [event for event in events if event.get("type") == "tool_error"]
    assert errors
    assert "timed out" in str(errors[0].get("error", "")).lower()


@pytest.mark.django_db(transaction=True)
async def test_resolve_question_decodes_multi_select_answers(
    harness_workspace,
) -> None:
    """NUL-joined multi-select answers are stored and resumed as readable text.

    PostgreSQL rejects NUL in JSON, so the raw wire value made answering fail.
    """
    from asgiref.sync import sync_to_async

    service = HarnessService()
    session = await sync_to_async(service.create_session)(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
        prompt="hi",
    )
    request = await sync_to_async(QuestionRequestRepository.create)(
        organization_id=session.organization_id,
        session_id=session.id,
        workspace_id=harness_workspace.id,
        questions=[
            {"question": "Languages?", "multiple": True},
            {"question": "Name?"},
        ],
    )
    future: asyncio.Future[list[Any]] = asyncio.get_running_loop().create_future()
    service.interactions._pending_questions[str(request.id)] = future

    await service.interactions.resolve_question(
        session=session,
        question_id=request.id,
        answers=["Python\x00Go\x00my own", "Ada"],
    )

    assert future.result() == ["Python, Go, my own", "Ada"]
    stored = await sync_to_async(QuestionRequest.objects.get)(id=request.id)
    assert stored.answers == ["Python, Go, my own", "Ada"]
