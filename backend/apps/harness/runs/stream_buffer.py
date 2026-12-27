"""Join the text deltas of a streaming answer into fewer, larger writes.

A model sends a delta per token, up to a few hundred per second. Storing each
of them alone rewrites the growing answer, commits and publishes per token, and
all runs of a worker share one database thread. A :class:`StreamBuffer` stores
the first delta at once and joins those that follow it within
:data:`WRITE_INTERVAL`, so the cost of a run depends on time, not on tokens.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import structlog

if TYPE_CHECKING:
    from apps.harness.models.sessions import HarnessMessage, HarnessSession

log = structlog.get_logger(__name__)

#: Least pause in seconds between two writes of one answer. Text appears in the
#: chat this often while it streams; a worker crash loses at most this much.
WRITE_INTERVAL = 0.05

#: The two kinds of streamed text, named like their key in a ``delta``.
StreamKind = Literal["text", "reasoning"]


def storable_text(text: str) -> str:
    """Return *text* without what no database takes, and split emoji joined.

    Some providers cut an emoji into two deltas of half a character each, and a
    model may write NUL. What stays unusable becomes U+FFFD: a write that can
    never succeed would hold up every later event of the run.
    """
    try:
        text.encode()
    except UnicodeEncodeError:
        text = text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return text.replace("\x00", "\ufffd")


def utf16_length(text: str) -> int:
    """Return the length of *text* as the clients count it."""
    return len(text.encode("utf-16-le")) // 2


@dataclass
class StreamChunk:
    """Text of one kind and step that is stored and published together.

    ``offset`` is where the stored text starts in its part, as clients count.
    """

    session: HarnessSession
    assistant: HarnessMessage
    kind: StreamKind
    step: Any
    text: str
    offset: int = 0

    def join(self, later: StreamChunk) -> bool:
        """Append *later* when it continues this chunk; else return ``False``."""
        if (later.kind, later.step) != (self.kind, self.step):
            return False
        if later.assistant is not self.assistant:
            return False
        self.text += later.text
        return True


class StreamBuffer:
    """Holds one run's text until its next write, keeping the order of arrival.

    ``store`` persists a chunk and returns its part id; ``publish`` then sends
    it to clients, so a client never sees text a reload would not show.
    """

    def __init__(
        self,
        store: Callable[[StreamChunk], Awaitable[str]],
        publish: Callable[[StreamChunk, str], Awaitable[None]],
    ) -> None:
        """Bind how a chunk is stored and published."""
        self._store = store
        self._publish = publish
        self._chunks: deque[StreamChunk] = deque()
        self._lock = asyncio.Lock()
        self._timer: asyncio.Task[None] | None = None
        self._written_at = -math.inf

    async def add(self, chunk: StreamChunk) -> None:
        """Take one delta: write it now, or with the ones that follow shortly.

        Raises what ``store`` raises, also for text whose delayed write failed.
        """
        if not self._chunks or not self._chunks[-1].join(chunk):
            self._chunks.append(chunk)
        if self._timer is not None:
            return
        if self._pause() > 0:
            self._timer = asyncio.create_task(self._write_later())
        else:
            await self._write()

    async def flush(self) -> None:
        """Write what is held, and the next delta without a pause."""
        await self._write()
        self._stop_timer()
        self._written_at = -math.inf

    def discard(self) -> None:
        """Forget what is held; nothing is written any more."""
        self._chunks.clear()
        self._stop_timer()

    def _stop_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _pause(self) -> float:
        return self._written_at + WRITE_INTERVAL - time.monotonic()

    async def _write(self) -> None:
        """Store and publish the chunks held at this moment, in order."""
        async with self._lock:
            for _ in range(len(self._chunks)):
                chunk = self._chunks.popleft()
                chunk.text = storable_text(chunk.text)
                storing = asyncio.ensure_future(self._store(chunk))
                try:
                    part_id = await asyncio.shield(storing)
                except BaseException:
                    # A stop must not cut a store short: nobody could tell
                    # whether its text is saved.
                    await asyncio.wait({storing})
                    if storing.cancelled() or storing.exception() is not None:
                        self._chunks.appendleft(chunk)
                    raise
                await self._publish(chunk, part_id)
                self._written_at = time.monotonic()

    async def _write_later(self) -> None:
        try:
            while self._chunks:
                await asyncio.sleep(self._pause())
                await self._write()
        except Exception:
            # The run's next event writes the text again and gets the error.
            self._written_at = -math.inf
            log.warning("harness_stream_write_failed", exc_info=True, secret_safe=True)
        finally:
            if self._timer is asyncio.current_task():
                self._timer = None
