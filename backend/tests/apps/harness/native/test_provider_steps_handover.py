"""A turn that only waits to ask its provider again may leave its worker."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from typing_extensions import override

from apps.harness.contracts.engine import RunOptions, RunResult
from apps.harness.contracts.handover import HANDOVER_FINISH, PauseGate, PauseLevel
from apps.harness.native.provider_steps import ModelBinding
from apps.harness.native.runner import HarnessRunner
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.providers.base import (
    ChatOptions,
    Delta,
    LLMMessage,
    ProviderRateLimitError,
    ToolSchema,
    Usage,
)
from apps.harness.tools import default_tool_registry
from tests.apps.harness.runs.handover_fixtures import office
from tests.apps.harness.support.fakes import (
    FakeAccessor,
    FakeProvider,
    text_step,
    tool_step,
)
from tests.apps.harness.support.helpers import poll_until
from tests.apps.harness.support.workers import (
    TITLE_MODEL,
    Office,
    ScriptedModel,
    subagent,
    transcript,
    work,
)

__all__ = ["office"]

SUMMARY = text_step("## Objective\n- summary")
#: More than the context of :data:`FULL` holds.
MUCH = Usage(500, 500, 1_000)
#: The previous turn filled the context window.
FULL: dict[str, Any] = {
    "context_length": 1_000,
    "max_output_tokens": 100,
    "last_step_prompt_tokens": 500,
    "last_step_completion_tokens": 500,
    "history": [
        LLMMessage(role="user", content="old"),
        LLMMessage(role="assistant", content="prior answer"),
    ],
}


def _come_back(seconds: float) -> ProviderRateLimitError:
    """Return the answer of a provider that takes the next request later."""
    return ProviderRateLimitError(
        "rate limit",
        status_code=429,
        response_headers={"retry-after": str(seconds)},
    )


class BusyProvider(FakeProvider):
    """Breaks off some requests and wants to be asked again later."""

    def __init__(self, steps: list[list[Delta]], refused: dict[int, float]) -> None:
        super().__init__(steps)
        #: Seconds to wait after a request, by its number.
        self.refused = refused
        self.asked = 0

    @override
    async def chat_stream(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions | None = None,
    ) -> AsyncIterator[Delta]:
        self.asked += 1
        if self.asked in self.refused:
            yield Delta(text="broken off ")
            raise _come_back(self.refused[self.asked])
        async for delta in super().chat_stream(model, messages, tools, opts):
            yield delta


class Turn:
    """A turn whose runner is a new one after every pause."""

    def __init__(self, provider: BusyProvider, **options: Any) -> None:
        self.provider, self.options = provider, options
        self.events: list[dict[str, Any]] = []
        self.gate = PauseGate()

    async def _emit(self, event: dict[str, Any]) -> None:
        self.events.append(event)

    def begin(self, resume: Any = None) -> asyncio.Task[RunResult]:
        """Start or continue the turn in a runner of its own."""
        self.gate = PauseGate()
        self.gate.begin()
        runner = HarnessRunner(
            models=ModelBinding(StaticModelResolver(self.provider).resolve),
            tools=default_tool_registry(),
            accessor=FakeAccessor(files={"/workspace/a.txt": b"hi"}),
            emit=self._emit,
        )
        opts = RunOptions(
            auto_approve=True, pause=self.gate, resume=resume, **self.options
        )
        return asyncio.create_task(runner.run("go", "build", "m", "build", opts))

    async def moved(self) -> RunResult:
        """Begin, leave while the provider wants to wait, and end elsewhere."""
        running = self.begin()
        await poll_until(lambda: self.provider.asked in self.provider.refused)
        self.gate.request(PauseLevel.SAFE_POINT)
        paused = await asyncio.wait_for(running, 5)
        assert paused.finish_reason == HANDOVER_FINISH
        return await asyncio.wait_for(
            self.begin(json.loads(json.dumps(paused.handover))), 5
        )

    def count(self, kind: str) -> int:
        """Return how many events of *kind* the turn sent."""
        return sum(event["type"] == kind for event in self.events)


@pytest.mark.parametrize("refused", [1, 2])
async def test_the_next_worker_asks_for_the_step_again(refused: int) -> None:
    steps = [tool_step("read", {"path": "a.txt"}), text_step("all of it")]
    still = Turn(BusyProvider(steps, {}), max_steps=2)
    expected = await still.begin()

    moving = Turn(BusyProvider(steps, {refused: 3600}), max_steps=2)
    # The step counts once, also against the limit, and the model hears the same.
    assert await moving.moved() == expected
    assert expected.steps == 2
    assert moving.provider.asked == 3
    assert moving.provider.messages == still.provider.messages
    for kind in ("tool_completed", "step_finish"):
        assert moving.count(kind) == still.count(kind)


async def test_a_wait_that_is_over_asks_nothing_before_the_turn_leaves() -> None:
    """Another run of the tree still works, so the tree has not left yet."""
    turn = Turn(BusyProvider([], {1: 0.05}))
    running = turn.begin()
    turn.gate.begin()
    await poll_until(lambda: turn.count("retry_scheduled"))
    turn.gate.request(PauseLevel.SAFE_POINT)
    await asyncio.sleep(0.2)
    assert (running.done(), turn.provider.asked) == (False, 1)
    turn.gate.end()
    paused = await asyncio.wait_for(running, 5)
    assert (paused.finish_reason, paused.steps) == (HANDOVER_FINISH, 0)


@pytest.mark.parametrize(
    "steps",
    [
        [SUMMARY],
        [SUMMARY, [Delta(text="cut", usage=MUCH, finish_reason="length")], SUMMARY],
    ],
    ids=["previous turn", "answer cut off"],
)
async def test_what_was_summarized_is_not_summarized_again(
    steps: list[list[Delta]],
) -> None:
    turn = Turn(BusyProvider(steps, {len(steps) + 1: 3600}), **FULL)
    result = await turn.moved()
    assert (result.output, result.steps) == ("done", 1)
    assert turn.count("compaction") == steps.count(SUMMARY)


CUT_OFF = [Delta(text="cut", usage=MUCH, finish_reason="length")]


@pytest.mark.parametrize(
    ("steps", "refused"),
    [([SUMMARY], 1), ([SUMMARY, CUT_OFF, SUMMARY], 3)],
    ids=["previous turn", "answer cut off"],
)
async def test_a_turn_whose_summary_waits_for_the_provider_leaves(
    steps: list[list[Delta]], refused: int
) -> None:
    """The largest request of a turn is the likeliest to be put off for long."""
    turn = Turn(BusyProvider(steps, {refused: 3600}), **FULL)
    result = await turn.moved()
    assert (result.output, result.steps) == ("done", 1)
    assert turn.count("compaction") == steps.count(SUMMARY)


class BusyModel(ScriptedModel):
    """Breaks off some steps once and wants to be asked for them later."""

    def __init__(self, refused: dict[tuple[str, int], float]) -> None:
        super().__init__()
        #: Seconds to wait, by script and step, until the step was refused.
        self.refused = refused

    @override
    async def chat_stream(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions | None = None,
    ) -> AsyncIterator[Delta]:
        if model != TITLE_MODEL:
            name = next(str(m.content) for m in messages if m.role == "user")
            step = sum(message.role == "assistant" for message in messages)
            seconds = self.refused.pop((name, step), None)
            if seconds is not None:
                yield Delta(text="broken off ")
                raise _come_back(seconds)
        async for delta in super().chat_stream(model, messages, tools, opts):
            yield delta


@pytest.mark.django_db(transaction=True)
async def test_the_chat_shows_no_step_twice(office: Office) -> None:
    """It looks like one whose provider was asked again by the same worker."""
    office.model = model = BusyModel({("still", 1): 0, ("moving", 1): 3600})
    old = await office.open()
    still = await office.begin(old, "still", [work("a")])
    expected = await old.finished(still)
    moving = await office.begin(old, "moving", [work("a")])
    await poll_until(lambda: not model.refused)
    new = await office.open()
    await old.send_away()
    await new.handovers.adopt_ready()
    answer = await new.finished(moving)

    assert (answer.finish, answer.tokens) == ("stop", expected.tokens)
    assert await transcript(moving) == [
        (kind, state, output.replace("still", "moving"))
        for kind, state, output in await transcript(still)
    ]


@pytest.mark.django_db(transaction=True)
async def test_a_subagent_that_waits_for_its_provider_moves_with_its_parent(
    office: Office,
) -> None:
    office.model = model = BusyModel({("below", 0): 3600})
    old = await office.open()
    chat = await office.begin(old, "prompt", [subagent("below")])
    await poll_until(lambda: not model.refused)
    new = await office.open()
    await old.send_away()
    await new.handovers.adopt_ready()
    answer = await new.finished(chat)
    assert (answer.finish, answer.content) == ("stop", "step 0. prompt done")
    assert set(model.asked.values()) == {1}
