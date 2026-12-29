"""Tests for acknowledged stream calls over a connection that may break."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from django.db import InterfaceError, OperationalError

from apps.harness.access import stream_calls
from apps.harness.access.base import RunnerAccessorError
from apps.harness.access.stream_calls import StreamCalls, confirmed_or_closed
from common.generated import realtime_runner as runner_events
from tests.apps.harness.support.resuming_runner import (
    CLOSE,
    ResumingRunner,
    fast_reconnects,
    lost,
    refused,
)

EVENT = runner_events.WORKSPACE_STREAM_CLOSE
PAYLOAD: runner_events.StreamClose = {"connection_id": "one", "workspace_id": "ws-1"}


@pytest.fixture(autouse=True)
def fast(monkeypatch, settings):
    fast_reconnects(monkeypatch)
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 300


def _calls(runner: ResumingRunner, **options: Any) -> StreamCalls:
    collaborators: dict[str, Any] = {
        "emit": runner.emit,
        "call": runner.call,
        "link": runner.link,
        "resolve_timeout": lambda given: given or 1.0,
    }
    return StreamCalls(**{**collaborators, **options})


async def test_an_answer_names_the_connection_that_gave_it():
    runner = ResumingRunner()
    answer = await _calls(runner).repeated(EVENT, PAYLOAD, budget=1)
    assert answer.ack["closed"] is True
    assert answer.connection.sid == runner.row.sid
    assert runner.calls == [(CLOSE, PAYLOAD)]


async def test_a_lost_acknowledgement_repeats_the_call(monkeypatch):
    runner = ResumingRunner()
    runner.faults = [lost]
    answer = await _calls(runner).repeated(EVENT, PAYLOAD, budget=1)
    assert answer.ack["closed"] is True
    assert len(runner.calls) == 2


async def test_an_unanswered_call_ends_with_its_window(monkeypatch):
    """The event may be lost without any sign."""
    monkeypatch.setattr(stream_calls, "STREAM_CALL_TIMEOUT", 0.03)
    runner = ResumingRunner()
    runner.answering.clear()
    waiting = asyncio.create_task(_calls(runner).repeated(EVENT, PAYLOAD, budget=1))
    await runner.called(CLOSE, 2)
    runner.answering.set()
    assert (await asyncio.wait_for(waiting, 1)).ack["closed"] is True


async def test_an_unsettled_answer_repeats_the_call():
    runner = ResumingRunner()
    runner.faults = [refused, refused]
    answer = await _calls(runner).repeated(
        EVENT, PAYLOAD, budget=1, settled=confirmed_or_closed
    )
    assert answer.ack["closed"] is True
    assert len(runner.calls) == 3


async def test_a_call_waits_for_a_runner_that_is_away():
    runner = ResumingRunner()
    runner.disconnect()
    waiting = asyncio.create_task(_calls(runner).repeated(EVENT, PAYLOAD, budget=0.05))
    # Its budget only counts while the runner is connected.
    await asyncio.sleep(0.15)
    assert runner.calls == []
    runner.connect("process-2")
    answer = await asyncio.wait_for(waiting, 1)
    assert answer.connection.process_epoch == "process-2"


async def test_a_call_under_way_is_repeated_on_the_next_connection():
    runner = ResumingRunner()
    runner.answering.clear()
    waiting = asyncio.create_task(_calls(runner).repeated(EVENT, PAYLOAD, budget=1))
    await runner.called(CLOSE)
    runner.disconnect()
    await asyncio.sleep(0.05)
    runner.answering.set()
    runner.connect("process-2")
    answer = await asyncio.wait_for(waiting, 1)
    assert answer.connection.process_epoch == "process-2"
    assert len(runner.calls) == 2


@pytest.mark.parametrize(
    "outage",
    [OperationalError("no database"), InterfaceError("connection closed")],
)
async def test_an_outage_in_between_does_not_use_up_the_budget(outage):
    runner = ResumingRunner()
    until = asyncio.get_running_loop().time() + 0.15
    answer = runner.call

    async def call(*args: Any) -> Any:
        if asyncio.get_running_loop().time() < until:
            raise outage
        return await answer(*args)

    done = await _calls(runner, call=call).repeated(EVENT, PAYLOAD, budget=0.05)
    assert done.ack["closed"] is True


async def test_an_outage_ends_a_call_after_the_grace(settings):
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 0.05
    runner = ResumingRunner()

    async def call(*_args: Any) -> Any:
        raise OperationalError("no database")

    with pytest.raises(TimeoutError, match="no answer"):
        await _calls(runner, call=call).repeated(EVENT, PAYLOAD, budget=60)


async def test_refusals_end_a_call_after_its_budget():
    runner = ResumingRunner()
    runner.faults = [refused] * 1000
    with pytest.raises(TimeoutError, match="busy"):
        await _calls(runner).repeated(
            EVENT, PAYLOAD, budget=0.05, settled=confirmed_or_closed
        )


async def test_a_runner_that_is_gone_ends_a_call():
    runner = ResumingRunner()
    runner.disconnect(seconds_ago=400)
    with pytest.raises(RunnerAccessorError, match="offline"):
        await _calls(runner).repeated(EVENT, PAYLOAD, budget=1)
    assert runner.calls == []


async def test_other_failures_are_not_repeated():
    runner = ResumingRunner()

    async def call(*_args: Any) -> Any:
        raise RunnerAccessorError("the workspace is stopped")

    with pytest.raises(RunnerAccessorError, match="stopped"):
        await _calls(runner, call=call).repeated(EVENT, PAYLOAD, budget=1)


async def test_a_runner_that_returned_as_an_older_version_is_called_once():
    runner = ResumingRunner()
    runner.disconnect()
    runner.link.observe(runner.read())
    waiting = asyncio.create_task(_calls(runner).repeated(EVENT, PAYLOAD, budget=1))
    await asyncio.sleep(0)
    runner.row.capabilities = []
    runner.connect("process-2")
    runner.faults = [refused]
    answer = await asyncio.wait_for(waiting, 1)
    assert answer.ack == {"ok": False, "error": "busy"}
    assert not answer.connection.resumes


async def test_calls_without_a_link_or_a_transport_fail():
    runner = ResumingRunner()
    unlinked = _calls(runner, link=None)
    assert unlinked.resuming is None
    with pytest.raises(RunnerAccessorError, match="no runner connection"):
        await unlinked.repeated(EVENT, PAYLOAD, budget=1)
    silent = _calls(runner, call=None)
    with pytest.raises(RunnerAccessorError, match="no acknowledgement transport"):
        await silent.repeated(EVENT, PAYLOAD, budget=1)
    with pytest.raises(RunnerAccessorError, match="no acknowledgement transport"):
        await silent.once(EVENT, PAYLOAD)


async def test_only_a_runner_that_resumes_its_streams_gets_copies():
    resuming, older = ResumingRunner(), ResumingRunner(resumes=False)
    assert _calls(resuming).resuming is resuming.link
    assert _calls(older).resuming is None
    older.disconnect()
    with pytest.raises(RunnerAccessorError, match="offline"):
        await _calls(older).once(EVENT, PAYLOAD)


async def test_a_single_call_is_bounded_by_its_deadline():
    runner = ResumingRunner()
    runner.answering.clear()
    with pytest.raises(TimeoutError, match=r"timed out after 0\.0s"):
        await _calls(runner).once(EVENT, PAYLOAD, 0.01)
