"""Streams of an accessor whose runner disconnects, returns or restarts."""

from __future__ import annotations

import asyncio

import pytest

from apps.harness.access import stream_calls
from apps.harness.access.base import RunnerAccessorError, StreamClosedError
from apps.harness.access.process_launch import ProcessStreamLaunch
from common.runner_reply_relay import ReplyDelivery
from tests.apps.harness.support.resuming_runner import (
    CLOSE,
    INPUT,
    START,
    ResumingRunner,
    fast_reconnects,
    lost,
)


@pytest.fixture(autouse=True)
def fast(monkeypatch, settings):
    fast_reconnects(monkeypatch)
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 300


LAUNCH = ProcessStreamLaunch(["server"])
MANAGED = ProcessStreamLaunch(["server"], owner={"lease_id": "lease", "epoch": "e"})


async def _received(stream, size: int) -> bytes:
    data = b""
    async with asyncio.timeout(2):
        while len(data) < size:
            data += await stream.receive()
    return data


async def test_a_stream_goes_on_after_a_reconnect():
    runner = ResumingRunner()
    stream = await runner.accessor().open_process(LAUNCH)
    connection = stream.connection_id
    await stream.send(b"question;")
    assert await runner.output(connection, b"first ") is ReplyDelivery.ACCEPTED

    runner.disconnect()
    writing = asyncio.create_task(stream.send(b"more"))
    await asyncio.sleep(0.05)
    assert not writing.done()
    runner.connect("process-2")
    # The runner does not know that the backend has the first output.
    repeated = await runner.output_at(connection, b"first second", 0)
    assert repeated is ReplyDelivery.ACCEPTED
    await asyncio.wait_for(writing, 1)

    assert await _received(stream, 12) == b"first second"
    assert runner.streams[connection].input == b"question;more"
    assert await runner.end(connection, 3) is ReplyDelivery.ACCEPTED
    assert await stream.wait_closed() == 3
    await stream.aclose()


async def test_a_start_whose_answer_is_lost_starts_once():
    runner = ResumingRunner()
    runner.faults = [lost]
    stream = await runner.accessor().open_process(LAUNCH)
    assert [event for event, _ in runner.calls] == [START, START]
    assert list(runner.streams) == [stream.connection_id]
    await stream.aclose()
    assert runner.streams == {}


async def test_a_start_waits_for_a_runner_that_is_away():
    runner = ResumingRunner()
    runner.disconnect()
    opening = asyncio.create_task(runner.accessor().open_process(LAUNCH))
    await asyncio.sleep(0.05)
    assert runner.calls == []
    runner.connect("process-2")
    stream = await asyncio.wait_for(opening, 1)
    await stream.aclose()


async def test_a_start_ends_with_its_own_deadline():
    runner = ResumingRunner()
    runner.disconnect()
    launch = ProcessStreamLaunch(["server"], timeout=0.05)
    with pytest.raises(TimeoutError, match="timed out after"):
        await runner.accessor().open_process(launch)
    # What may have been started is closed as soon as the runner returned.
    runner.connect()
    await runner.called(CLOSE)
    assert runner.streams == {}


async def test_a_start_at_a_runner_that_is_gone_fails():
    runner = ResumingRunner()
    runner.disconnect(seconds_ago=400)
    with pytest.raises(RunnerAccessorError, match="offline"):
        await runner.accessor().open_process(LAUNCH)


async def test_a_refused_start_fails():
    runner = ResumingRunner()
    runner.faults = [lambda _ack: {"ok": False, "error": "no such command"}]
    with pytest.raises(StreamClosedError, match="open rejected: no such command"):
        await runner.accessor().open_process(LAUNCH)
    await runner.called(CLOSE)
    await asyncio.sleep(0)
    assert runner.streams == {}


async def test_a_restarted_runner_that_lost_the_process_ends_the_stream():
    runner = ResumingRunner()
    stream = await runner.accessor().open_process(LAUNCH)
    await runner.output(stream.connection_id, b"last words")
    runner.restart(keep=False)
    assert await _received(stream, 10) == b"last words"
    with pytest.raises(StreamClosedError, match="lost the stream"):
        await asyncio.wait_for(stream.receive(), 1)
    with pytest.raises(StreamClosedError):
        await stream.send(b"x")
    await stream.aclose()


async def test_a_restarted_runner_that_kept_the_process_goes_on():
    runner = ResumingRunner()
    stream = await runner.accessor().open_process(LAUNCH)
    await stream.send(b"a")
    runner.restart(keep=True)
    await stream.send(b"b")
    await runner.output(stream.connection_id, b"answer")
    assert await _received(stream, 6) == b"answer"
    assert runner.streams[stream.connection_id].input == b"ab"
    await stream.aclose()


async def test_missing_output_ends_the_stream_and_closes_the_process():
    runner = ResumingRunner()
    stream = await runner.accessor().open_process(LAUNCH)
    connection = stream.connection_id
    assert await runner.output_at(connection, b"x", 5) is ReplyDelivery.CLOSED
    with pytest.raises(StreamClosedError, match="output is missing"):
        await stream.receive()
    await runner.called(CLOSE)
    await stream.aclose()


async def test_closing_does_not_wait_for_a_runner_that_is_away():
    runner = ResumingRunner()
    stream = await runner.accessor().open_process(LAUNCH)
    connection = stream.connection_id
    runner.disconnect()
    runner.link.observe(runner.read())
    await asyncio.wait_for(stream.aclose(), 0.5)
    assert connection in runner.streams
    # Its output reaches nobody, and the process ends after the return.
    assert await runner.output(connection, b"late") is ReplyDelivery.CLOSED
    runner.connect("process-2")
    await runner.called(CLOSE)
    await asyncio.sleep(0)
    assert runner.streams == {}


async def test_a_lost_close_is_repeated():
    runner = ResumingRunner()
    stream = await runner.accessor().open_process(LAUNCH)
    runner.faults = [lost]
    await stream.aclose()
    assert [event for event, _ in runner.calls] == [START, CLOSE, CLOSE]
    assert runner.streams == {}


async def test_the_close_of_a_managed_process_waits_for_its_confirmation():
    runner = ResumingRunner()
    stream = await runner.accessor().open_process(MANAGED)
    runner.disconnect()
    closing = asyncio.create_task(stream.aclose())
    await asyncio.sleep(0.05)
    assert not closing.done()
    runner.connect("process-2")
    await asyncio.wait_for(closing, 1)
    assert runner.streams == {}


async def test_an_unconfirmed_close_of_a_managed_process_can_be_repeated():
    runner = ResumingRunner()
    accessor = runner.accessor(default_timeout=0.05)
    stream = await accessor.open_process(MANAGED)
    runner.disconnect()
    with pytest.raises(TimeoutError):
        await stream.aclose()
    runner.connect()
    await stream.aclose()
    assert runner.streams == {}


async def test_the_end_of_the_input_reaches_the_process_once_after_all_writes():
    runner = ResumingRunner()
    stream = await runner.accessor().open_process(LAUNCH)
    await stream.send(b"all")
    runner.faults = [lost]
    await stream.send_eof()
    remote = runner.streams[stream.connection_id]
    assert (remote.input, remote.eof) == (b"all", True)
    with pytest.raises(StreamClosedError):
        await stream.send(b"more")
    await stream.aclose()


async def test_the_runner_asks_whether_a_stream_still_has_an_owner():
    """Output without bytes at the current position is that question."""
    runner = ResumingRunner()
    stream = await runner.accessor().open_process(LAUNCH)
    connection = stream.connection_id
    await runner.output(connection, b"12345")
    assert await runner.output_at(connection, b"", 5) is ReplyDelivery.ACCEPTED
    await stream.aclose()
    assert await runner.output_at(connection, b"", 5) is ReplyDelivery.CLOSED


async def test_a_tcp_start_that_spans_a_restart_never_mixes_two_connections(
    monkeypatch,
):
    # Only the restart leads to the second call, never the time that passes.
    monkeypatch.setattr(stream_calls, "_RETRY_SECONDS", 60)
    runner = ResumingRunner()
    accessor = runner.accessor()
    runner.faults = [lost]
    opening = asyncio.create_task(accessor.open_tcp("localhost", 80))
    await runner.called(START)
    [connection] = runner.streams
    await runner.output(connection, b"banner")
    runner.restart(keep=False)
    with pytest.raises(StreamClosedError, match="restarted during the start"):
        await asyncio.wait_for(opening, 1)


async def test_older_runners_get_every_message_once():
    runner = ResumingRunner(resumes=False)
    stream = await runner.accessor().open_process(LAUNCH)
    runner.faults = [lost]
    with pytest.raises(StreamClosedError, match="send failed"):
        # It has no number: the runner would apply a copy again.
        await stream.send(b"x")
    assert [event for event, _ in runner.calls] == [START, INPUT]
    assert "sequence" not in runner.calls[1][1]
    await stream.send_eof()
    await stream.aclose()
    assert [event for event, _ in runner.calls] == [START, INPUT, CLOSE, CLOSE]
