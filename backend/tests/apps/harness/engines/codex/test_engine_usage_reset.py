"""How a turn that reached the usage limit learns when the limit resets."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from django.utils import timezone

from apps.harness.contracts.handover import PauseGate
from apps.harness.engines.codex.departure import TurnDeparture
from apps.harness.engines.codex.errors import CodexTurnError, FailureReason
from apps.harness.engines.codex.protocol import CodexProtocol
from apps.harness.engines.codex.steers import SteerFeed
from apps.harness.engines.codex.turn import CodexSession
from apps.harness.tools.base import ToolRegistry
from tests.apps.harness.engines.codex.codex_fixtures import (
    QueueStream,
    auth,
    codex_engine,
    no_server_requests,
)

SOON = int((timezone.now() + timedelta(hours=5)).timestamp())
USED_UP = {"primary": {"usedPercent": 100, "resetsAt": SOON}}


class FailedTurn:
    """A turn that ends with an error; the test plays the app-server."""

    def __init__(self, provider: str = "chatgpt") -> None:
        self.stream = QueueStream()
        self.rpc = CodexProtocol(self.stream, no_server_requests)
        self.engine = codex_engine(ToolRegistry(), session=CodexSession(auth(provider)))
        self.engine.thread_id, self.engine.turn_id = "thread", "turn"

    async def sends(self, *messages: dict[str, Any]) -> None:
        """Let the app-server send *messages*."""
        for message in messages:
            await self.stream.input.put(json.dumps(message).encode() + b"\n")

    async def end(self, *before: object, kind: str = "usageLimitExceeded"):
        """Follow the turn, which fails after the limits in *before*; return why."""
        updates = [
            {"method": "account/rateLimits/updated", "params": {"rateLimits": limits}}
            for limits in before
        ]
        turn = {"id": "turn", "status": "failed", "error": {"codexErrorInfo": kind}}
        params = {"threadId": "thread", "turn": turn}
        await self.sends(*updates, {"method": "turn/completed", "params": params})
        point = SimpleNamespace(observe=lambda *_: None)
        departure = cast(TurnDeparture, SimpleNamespace(point=point))
        steers = SteerFeed(PauseGate(), None, cast(Any, None))
        with pytest.raises(CodexTurnError) as failure:
            await self.engine._follow(self.rpc, departure, steers)
        return failure.value


@pytest.fixture
async def turn():
    failed = FailedTurn()
    yield failed
    await failed.rpc.close()


async def test_codex_is_asked_for_the_limit_that_was_reached(turn):
    # The refusal names the limit but not its reset.
    ending = asyncio.create_task(turn.end({"limitId": "codex_other", "primary": None}))
    asked = await asyncio.wait_for(turn.stream.output.get(), 5)
    assert asked["method"] == "account/rateLimits/read"
    by_id = {"codex": {"primary": None}, "codex_other": USED_UP}
    result = {"rateLimits": by_id["codex"], "rateLimitsByLimitId": by_id}
    await turn.sends({"id": asked["id"], "result": result})
    failure = await ending
    assert failure.reason is FailureReason.USAGE_LIMIT
    assert failure.retry_at == datetime.fromtimestamp(SOON, UTC)


async def test_nothing_is_asked_when_the_refusal_says_it(turn):
    failure = await turn.end({"limitId": "codex", **USED_UP})
    assert failure.retry_at == datetime.fromtimestamp(SOON, UTC)
    assert turn.stream.output.empty()


@pytest.mark.parametrize("answered", [True, False])
async def test_without_an_answer_the_time_stays_open(turn, answered, monkeypatch):
    """The end of the turn is known: a missing time must not leave it uncertain."""
    monkeypatch.setattr(
        CodexProtocol, "REPLY_TIMEOUTS", {"account/rateLimits/read": 0.5}
    )
    ending = asyncio.create_task(turn.end("not even an object"))
    asked = await asyncio.wait_for(turn.stream.output.get(), 5)
    if answered:
        refusal = {"code": -32603, "message": "failed to fetch codex rate limits"}
        await turn.sends({"id": asked["id"], "error": refusal})
    failure = await ending
    assert failure.retry_at is None
    assert turn.rpc.failure is None


async def test_only_a_reached_chatgpt_limit_has_a_reset(turn):
    failure = await turn.end(USED_UP, kind="serverOverloaded")
    assert failure.retry_at is None
    other = FailedTurn("openrouter")
    try:
        failure = await other.end()
        assert failure.retry_at is None
        assert other.stream.output.empty()
    finally:
        await other.rpc.close()
    assert turn.stream.output.empty()
