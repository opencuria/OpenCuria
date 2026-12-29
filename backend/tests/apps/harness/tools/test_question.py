"""The question tool: asks, waits for the answers or times out."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from pydantic import ValidationError

from apps.harness.contracts.engine import RunOptions
from apps.harness.native.provider_steps import ModelBinding
from apps.harness.native.runner import HarnessRunner
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.providers.base import (
    Delta,
    Usage,
)
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import ToolContext, ToolError
from apps.harness.tools.question import QuestionArgs, QuestionItem, QuestionTool
from tests.apps.harness.support.fakes import FakeAccessor, FakeProvider, tool_step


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


def _context(on_question: Any = None, timeout: float | None = None) -> ToolContext:
    return ToolContext(
        session_id="s",
        workspace_id="w",
        accessor=FakeAccessor(),
        call_id="call-7",
        on_question=on_question,
        question_timeout=timeout,
    )


QUESTIONS = {
    "questions": [
        {"question": "Languages?", "options": [{"label": "Go"}], "multiple": True},
        {"question": "Name?", "header": "You"},
    ]
}


async def test_the_answers_return_with_the_questions_asked() -> None:
    asked: list[dict[str, Any]] = []

    async def on_question(**kwargs: Any) -> list[Any]:
        asked.append(kwargs)
        return ["Go, Rust", "Ada"]

    result = await QuestionTool().execute(QUESTIONS, _context(on_question))

    payload = [
        {
            "header": "",
            "question": "Languages?",
            "options": [{"label": "Go", "description": ""}],
            "multiple": True,
        },
        {"header": "You", "question": "Name?", "options": [], "multiple": False},
    ]
    assert asked == [{"questions": payload, "call_id": "call-7", "repeated": False}]
    assert json.loads(result.output) == {"answers": ["Go, Rust", "Ada"]}
    assert result.metadata == {"answers": ["Go, Rust", "Ada"], "questions": payload}


async def test_without_a_question_handler_the_tool_fails() -> None:
    with pytest.raises(ToolError, match="Question handler not configured"):
        await QuestionTool().execute(QUESTIONS, _context())


@pytest.mark.parametrize("limit", [None, 0])
async def test_without_a_positive_timeout_the_tool_waits_for_the_answer(
    limit: float | None,
) -> None:
    async def on_question(**_kwargs: Any) -> list[Any]:
        await asyncio.sleep(0.05)
        return ["late"]

    result = await QuestionTool().execute(QUESTIONS, _context(on_question, limit))

    assert json.loads(result.output) == {"answers": ["late"]}


async def test_a_timed_out_question_names_the_timeout() -> None:
    async def on_question(**_kwargs: Any) -> list[Any]:
        await asyncio.sleep(1)
        return []

    with pytest.raises(ToolError, match=r"^Question timed out after 0s$"):
        await QuestionTool().execute(QUESTIONS, _context(on_question, 0.01))


def test_questions_need_at_least_one_item_and_title_the_first() -> None:
    tool = QuestionTool()

    assert tool.title(QuestionArgs.model_validate(QUESTIONS)) == "Languages?"
    long = QuestionArgs(questions=[QuestionItem(question="x" * 200)])
    assert tool.title(long) == "x" * 120
    with pytest.raises(ValidationError):
        QuestionArgs.model_validate({"questions": []})
