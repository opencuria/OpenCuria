"""Tests for writes that are applied once although the connection breaks."""

from __future__ import annotations

import asyncio

import pytest

from apps.harness.access import stream_calls, stream_input
from apps.harness.access.base import StreamClosedError
from apps.harness.access.stream_calls import StreamCalls
from apps.harness.access.stream_input import StreamWriter
from tests.apps.harness.support.resuming_runner import (
    CLOSE,
    INPUT,
    ResumingRunner,
    RunnerStream,
    fast_reconnects,
    lost,
    refused,
)


@pytest.fixture(autouse=True)
def fast(monkeypatch, settings):
    fast_reconnects(monkeypatch)
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 300


class Writing:
    """A writer and the stream of the runner it writes to."""

    def __init__(self) -> None:
        self.runner = ResumingRunner()
        self.stream = self.runner.streams["one"] = RunnerStream({})
        self.failures: list[str] = []
        self.writer = StreamWriter(
            StreamCalls(
                emit=self.runner.emit,
                call=self.runner.call,
                link=self.runner.link,
                resolve_timeout=lambda given: given or 1.0,
            ),
            {"connection_id": "one", "workspace_id": "ws-1"},
            fail=self.failures.append,
        )

    def sequences(self) -> list[int]:
        return [
            payload["sequence"]
            for event, payload in self.runner.calls
            if event == INPUT
        ]


async def test_writes_are_numbered_in_order():
    one = Writing()
    await asyncio.gather(*(one.writer.write(b"%d;" % i) for i in range(5)))
    assert one.stream.input == b"0;1;2;3;4;"
    assert one.sequences() == [1, 2, 3, 4, 5]
    assert one.writer.acknowledged == 5


async def test_a_write_whose_answer_is_lost_is_applied_once():
    one = Writing()
    one.runner.faults = [lost, refused]
    await one.writer.write(b"first;")
    await one.writer.write(b"second;")
    assert one.stream.input == b"first;second;"
    assert one.sequences() == [1, 1, 1, 2]


async def test_a_write_outlives_a_reconnect():
    one = Writing()
    one.runner.disconnect()
    writing = asyncio.create_task(one.writer.write(b"data"))
    await asyncio.sleep(0.05)
    assert not writing.done()
    one.runner.connect("process-2")
    await asyncio.wait_for(writing, 1)
    assert one.stream.input == b"data"


async def test_the_write_of_a_cancelled_caller_goes_on():
    """Its bytes may be in the process already: the next write follows them."""
    one = Writing()
    one.runner.answering.clear()
    abandoned = asyncio.create_task(one.writer.write(b"first;"))
    await one.runner.called(INPUT)
    abandoned.cancel()
    with pytest.raises(asyncio.CancelledError):
        await abandoned
    second = asyncio.create_task(one.writer.write(b"second;"))
    one.runner.answering.set()
    await asyncio.wait_for(second, 1)
    assert one.stream.input == b"first;second;"


async def test_a_write_with_an_unknown_fate_ends_the_stream(monkeypatch):
    monkeypatch.setattr(stream_input, "WRITE_BUDGET", 0.05)
    one = Writing()
    one.runner.faults = [lost] * 1000
    with pytest.raises(StreamClosedError, match="send failed"):
        await one.writer.write(b"data")
    assert len(one.failures) == 1
    before = len(one.runner.calls)
    with pytest.raises(StreamClosedError, match="send failed"):
        await one.writer.write(b"more")
    assert len(one.runner.calls) == before


async def test_input_of_an_ended_process_only_ends_the_input():
    """Its last output and exit code are still on their way."""
    one = Writing()
    one.runner.streams.clear()
    for _ in range(2):
        with pytest.raises(StreamClosedError, match="send rejected: unknown stream"):
            await one.writer.write(b"data")
    assert one.failures == []
    assert one.sequences() == [1]


async def test_a_stream_that_takes_nothing_refuses_further_writes(monkeypatch):
    monkeypatch.setattr(stream_input, "MAX_PENDING_WRITES", 2)
    one = Writing()
    one.runner.answering.clear()
    waiting = [asyncio.create_task(one.writer.write(b"x")) for _ in range(2)]
    await one.runner.called(INPUT)
    with pytest.raises(StreamClosedError, match="does not take its input"):
        await one.writer.write(b"x")
    one.runner.answering.set()
    await asyncio.wait_for(asyncio.gather(*waiting), 1)
    assert one.stream.input == b"xx"


async def test_the_end_of_the_stream_wakes_its_writers():
    one = Writing()
    one.runner.answering.clear()
    waiting = [asyncio.create_task(one.writer.write(b"x")) for _ in range(2)]
    await one.runner.called(INPUT)
    one.writer.stop()
    outcomes = await asyncio.gather(*waiting, return_exceptions=True)
    assert [type(outcome) for outcome in outcomes] == [StreamClosedError] * 2
    with pytest.raises(StreamClosedError, match="the stream is closed"):
        await one.writer.write(b"x")


async def test_the_end_of_the_input_follows_all_writes():
    one = Writing()
    one.runner.faults = [lost, lost, lost]
    writing = asyncio.create_task(one.writer.write(b"last"))
    await asyncio.sleep(0)
    await one.writer.write_eof()
    await writing
    assert (one.stream.input, one.stream.eof) == (b"last", True)
    assert [event for event, _ in one.runner.calls][-1] == CLOSE
    # The second one has nothing left to do.
    before = len(one.runner.calls)
    await one.writer.write_eof()
    assert len(one.runner.calls) == before
    with pytest.raises(StreamClosedError, match="input of the stream is closed"):
        await one.writer.write(b"more")


async def test_an_end_of_the_input_that_fails_is_only_logged(monkeypatch):
    monkeypatch.setattr(stream_input, "WRITE_BUDGET", 0.05)
    one = Writing()
    one.runner.faults = [refused] * 1000
    await one.writer.write_eof()
    assert one.failures == []


async def test_the_end_of_the_input_does_not_hold_up_its_caller(monkeypatch):
    monkeypatch.setattr(stream_input, "STREAM_CALL_TIMEOUT", 0.02)
    monkeypatch.setattr(stream_calls, "STREAM_CALL_TIMEOUT", 10)
    one = Writing()
    one.runner.answering.clear()
    await asyncio.wait_for(one.writer.write_eof(), 1)
    one.runner.answering.set()
    await one.runner.called(CLOSE)
    await asyncio.sleep(0)
    assert one.stream.eof
