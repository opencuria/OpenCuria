"""A turn that only waits to ask its provider again may leave its worker."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from typing_extensions import override

from apps.harness.contracts.engine import RunOptions, RunResult
from apps.harness.contracts.handover import HANDOVER_FINISH, PauseGate, PauseLevel
from apps.harness.contracts.steering import SteeringChannel
from apps.harness.native.provider_steps import ModelBinding
from apps.harness.native.runner import HarnessRunner
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.providers.base import (
    ChatOptions,
    Delta,
    LLMMessage,
    ProviderRateLimitError,
    ProviderResponseError,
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
SMALL = {"context_length": 1_000, "max_output_tokens": 100}
#: More than the context of :data:`SMALL` holds.
MUCH = Usage(500, 500, 1_000)
READ = tool_step("read", {"path": "a.txt"})
READ_MUCH = tool_step("read", {"path": "a.txt"}, usage=MUCH)
CUT_OFF = [Delta(text="cut", usage=MUCH, finish_reason="length")]
#: The provider refuses the request for good.
TOO_LONG = text_step("prompt is too long")
#: The previous turn filled the context window.
FULL: dict[str, Any] = {
    **SMALL,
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
        #: What happens as a request arrives, by its number.
        self.meanwhile: dict[int, Callable[[], object]] = {}

    @override
    async def chat_stream(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions | None = None,
    ) -> AsyncIterator[Delta]:
        self.asked += 1
        if self.asked in self.meanwhile:
            self.meanwhile[self.asked]()
        if self.asked in self.refused:
            yield Delta(text="broken off ")
            raise _come_back(self.refused[self.asked])
        async for delta in super().chat_stream(model, messages, tools, opts):
            if delta in TOO_LONG:
                raise ProviderResponseError(delta.text)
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

    async def left(self) -> Any:
        """Begin, leave while the provider wants to wait, and return the state."""
        running = self.begin()
        await poll_until(lambda: self.provider.asked in self.provider.refused)
        self.gate.request(PauseLevel.SAFE_POINT)
        paused = await asyncio.wait_for(running, 5)
        assert paused.finish_reason == HANDOVER_FINISH
        return json.loads(json.dumps(paused.handover))

    async def moved(self) -> RunResult:
        """Leave while the provider wants to wait, and end elsewhere."""
        return await asyncio.wait_for(self.begin(await self.left()), 5)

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
        [SUMMARY, CUT_OFF, SUMMARY],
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


@pytest.mark.parametrize(
    ("steps", "refused", "options"),
    [
        ([SUMMARY], 1, FULL),
        ([SUMMARY, CUT_OFF, SUMMARY], 3, FULL),
        ([READ_MUCH, SUMMARY], 2, SMALL),
        ([READ, CUT_OFF, SUMMARY], 3, SMALL),
        ([READ, TOO_LONG, SUMMARY], 3, SMALL),
    ],
    ids=[
        "previous turn",
        "answer cut off",
        "between two steps",
        "later answer cut off",
        "request too long",
    ],
)
async def test_a_turn_whose_summary_waits_for_the_provider_leaves(
    steps: list[list[Delta]], refused: int, options: dict[str, Any]
) -> None:
    """The largest request of a turn is the likeliest to be put off for long.

    The next worker makes the summary first, so the model hears the same.
    """
    still = Turn(BusyProvider(steps, {}), **options)
    expected = await still.begin()
    assert (expected.output, still.count("compaction")) == (
        "done",
        steps.count(SUMMARY),
    )

    moving = Turn(BusyProvider(steps, {refused: 3600}), **options)
    assert await moving.moved() == expected
    assert moving.provider.messages == still.provider.messages
    for kind in ("tool_completed", "part_updated", "step_finish", "compaction"):
        assert moving.count(kind) == still.count(kind)


async def test_what_the_model_is_told_since_joins_after_the_summary() -> None:
    """A summary keeps only the last user message as it is: the prompt."""
    steering = SteeringChannel(deliver=_ignore)
    turn = Turn(
        BusyProvider([READ_MUCH, SUMMARY], {2: 3600}), steering=steering, **SMALL
    )
    turn.provider.meanwhile[2] = lambda: steering.submit("and b")
    state = await turn.left()
    state["tools"].append("gone_tool")
    await asyncio.wait_for(turn.begin(state), 5)
    *_, summary, prompt, notice, steer = turn.provider.messages[-1]
    assert "- summary" in str(summary.content)
    assert (prompt.content, steer.content) == ("go", "and b")
    assert "gone_tool" in str(notice.content)


@pytest.mark.parametrize("asked", [1, 2], ids=["the answer", "its summary"])
async def test_a_turn_that_is_over_does_not_move(asked: int) -> None:
    """It ends without the summary for the next turn, which then makes it first."""
    turn = Turn(BusyProvider([text_step("the answer", MUCH)], {2: 3600}), **SMALL)
    turn.provider.meanwhile[asked] = lambda: turn.gate.request(PauseLevel.SAFE_POINT)
    result = await asyncio.wait_for(turn.begin(), 5)
    assert (result.finish_reason, result.output) == ("stop", "the answer")
    assert (result.steps, turn.provider.asked) == (1, asked)
    # Its parent would go without it, and the runs of a tree only go together.
    assert not turn.gate.leaving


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


async def _ignore(_entries: object) -> None:
    """Take steers over without a transcript."""
