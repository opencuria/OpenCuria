"""Tests for joining streamed text into fewer writes without losing any."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from structlog.testing import capture_logs

from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.runs import stream_buffer
from apps.harness.runs.stream_buffer import StreamBuffer, StreamChunk, StreamKind

#: Longer than any test: only an explicit flush can end the pause. A test that
#: wants the delayed write sets ``OVER`` next, before anything lets the timer run,
#: so no outcome depends on how fast the machine is.
NEVER = 3600.0
OVER = 0.0


class Store:
    """Records what is stored and published, and can fail or block."""

    def __init__(self) -> None:
        self.stored: list[tuple[str, Any, str]] = []
        self.published: list[tuple[str, str]] = []
        self._changed = asyncio.Condition()
        self.failures: list[Exception] = []
        self.gate = asyncio.Event()
        self.gate.set()
        self.entered = asyncio.Event()
        self.buffer = StreamBuffer(self._store, self._publish)
        self._session = HarnessSession()
        self._assistant = HarnessMessage()

    async def _store(self, chunk: StreamChunk) -> str:
        self.entered.set()
        await self.gate.wait()
        if self.failures:
            raise self.failures.pop()
        self.stored.append((chunk.kind, chunk.step, chunk.text))
        return f"part-{len(self.stored)}"

    async def _publish(self, chunk: StreamChunk, part_id: str) -> None:
        async with self._changed:
            self.published.append((part_id, chunk.text))
            self._changed.notify_all()

    async def wait_published(self, count: int) -> None:
        async with asyncio.timeout(5), self._changed:
            await self._changed.wait_for(lambda: len(self.published) >= count)

    async def add(self, text: str, kind: StreamKind = "text", step: int = 1) -> None:
        await self.buffer.add(
            StreamChunk(self._session, self._assistant, kind, step, text)
        )


@pytest.fixture
def pause(monkeypatch: pytest.MonkeyPatch) -> Callable[[float], None]:
    """Set the pause between two writes."""
    return lambda seconds: monkeypatch.setattr(stream_buffer, "WRITE_INTERVAL", seconds)


async def test_deltas_after_the_first_share_one_write(
    pause: Callable[[float], None],
) -> None:
    """The first delta appears at once; the ones that follow come together."""
    pause(NEVER)
    store = Store()

    await store.add("a")
    assert store.published == [("part-1", "a")]
    for text in "bcdef":
        await store.add(text)
    assert len(store.stored) == 1
    pause(OVER)
    await store.wait_published(2)

    assert store.stored == [("text", 1, "a"), ("text", 1, "bcdef")]
    assert store.published[1] == ("part-2", "bcdef")


async def test_kinds_and_steps_never_merge_and_keep_their_order(
    pause: Callable[[float], None],
) -> None:
    """Text and reasoning, and two steps, stay separate chunks in order."""
    pause(NEVER)
    store = Store()
    await store.add("first")

    await store.add("a")
    await store.add("think", "reasoning")
    await store.add("b")
    await store.add("c", step=2)
    await store.buffer.flush()

    assert store.stored[1:] == [
        ("text", 1, "a"),
        ("reasoning", 1, "think"),
        ("text", 1, "b"),
        ("text", 2, "c"),
    ]
    assert [text for _, text in store.published[1:]] == ["a", "think", "b", "c"]


async def test_a_flush_ends_the_pause(pause: Callable[[float], None]) -> None:
    """Text after another event appears at once, like the very first delta."""
    pause(NEVER)
    store = Store()
    await store.add("a")
    await store.add("b")
    await store.buffer.flush()

    await store.add("c")

    assert [text for _, _, text in store.stored] == ["a", "b", "c"]


async def test_deltas_during_a_write_do_not_wait_for_it(
    pause: Callable[[float], None],
) -> None:
    """A slow store delays the text, never the model's stream."""
    pause(NEVER)
    store = Store()
    await store.add("a")
    store.gate.clear()
    store.entered.clear()
    await store.add("b")
    pause(OVER)
    await store.entered.wait()

    await store.add("c")
    await store.add("d")
    store.gate.set()
    await store.wait_published(3)

    assert [text for _, _, text in store.stored] == ["a", "b", "cd"]


async def test_a_flush_waits_for_the_write_in_progress(
    pause: Callable[[float], None],
) -> None:
    """The rest follows the running write, so nothing overtakes it."""
    pause(NEVER)
    store = Store()
    await store.add("a")
    store.gate.clear()
    store.entered.clear()
    await store.add("b")
    pause(OVER)
    await store.entered.wait()
    await store.add("c")

    flush = asyncio.create_task(store.buffer.flush())
    await asyncio.sleep(0)
    assert not flush.done()
    store.gate.set()
    await flush

    assert [text for _, text in store.published] == ["a", "b", "c"]


async def test_a_failed_delayed_write_reaches_the_run_with_its_text(
    pause: Callable[[float], None],
) -> None:
    """The next delta retries the text and raises; nothing is lost or doubled."""
    pause(NEVER)
    store = Store()
    await store.add("a")
    store.failures = [RuntimeError("still locked"), RuntimeError("locked")]
    with capture_logs() as logs:
        await store.add("b")
        pause(OVER)
        delayed = store.buffer._timer
        assert delayed is not None
        await asyncio.wait_for(delayed, 5)
    assert logs[0]["event"] == "harness_stream_write_failed"

    with pytest.raises(RuntimeError, match="still locked"):
        await store.add("c")
    await store.buffer.flush()

    assert [text for _, _, text in store.stored] == ["a", "bc"]


@pytest.mark.parametrize("fails", [False, True])
async def test_a_stop_during_a_write_neither_loses_nor_doubles_its_text(
    pause: Callable[[float], None], fails: bool
) -> None:
    """The write in progress ends first; what it could not store is kept."""
    pause(NEVER)
    store = Store()
    await store.add("a")
    await store.add("b")
    store.failures = [RuntimeError("locked")] if fails else []
    store.gate.clear()
    store.entered.clear()
    writing = asyncio.create_task(store.buffer.flush())
    await store.entered.wait()

    writing.cancel()
    await asyncio.sleep(0)
    store.gate.set()
    with pytest.raises(asyncio.CancelledError):
        await writing
    assert [text for _, _, text in store.stored] == (["a"] if fails else ["a", "b"])
    await store.buffer.flush()

    assert [text for _, _, text in store.stored] == ["a", "b"]


async def test_discarded_text_is_never_written(
    pause: Callable[[float], None],
) -> None:
    """After a run ended, no timer writes into its finished answer."""
    pause(NEVER)
    store = Store()
    await store.add("a")
    await store.add("b")
    pause(OVER)

    store.buffer.discard()
    await asyncio.sleep(0.01)

    assert [text for _, _, text in store.stored] == ["a"]
