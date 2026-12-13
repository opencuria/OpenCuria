"""Provider-neutral deadlines, HTTP timeouts and timed SSE data framing.

Adapters own authentication, HTTP status handling and wire payload parsing.
This module only controls waits and yields each non-empty SSE data line,
preserving the existing line-oriented framing and DONE-marker behavior.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass

import httpx

from .base import (
    ChatOptions,
    ProviderHeaderTimeoutError,
    ProviderResponseError,
    ProviderStreamTimeoutError,
    ProviderTimeoutError,
)
from .egress import MAX_SSE_LINE_BYTES, MAX_SSE_STREAM_BYTES

HTTPX_POOL_TIMEOUT_SECONDS = 5.0


def positive_timeout(value: float | None) -> float | None:
    """Return *value* when it is a positive timeout, otherwise ``None``."""
    if value is None or value <= 0:
        return None
    return value


def httpx_stream_timeout(opts: ChatOptions) -> httpx.Timeout:
    """Use the header timeout for connect/write and disable httpx read timeouts.

    Header and SSE idle waits are enforced with ``asyncio.wait_for`` so
    httpx does not treat a long reasoning pause as a read timeout.
    """
    header = positive_timeout(opts.header_timeout_seconds)
    return httpx.Timeout(
        None,
        connect=header,
        read=None,
        write=header,
        pool=HTTPX_POOL_TIMEOUT_SECONDS,
    )


def effective_timeout(
    phase_seconds: float | None,
    deadline: float | None,
) -> float | None:
    """Combine a phase timeout with an optional wall-clock deadline."""
    phase = positive_timeout(phase_seconds)
    if deadline is None:
        return phase
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return 0.0
    if phase is None:
        return remaining
    return min(phase, remaining)


def stream_deadline(opts: ChatOptions) -> float | None:
    """Return a monotonic deadline when a total timeout is configured."""
    total = positive_timeout(opts.timeout_seconds)
    if total is None:
        return None
    return time.monotonic() + total


@dataclass(frozen=True)
class StreamContext:
    """One provider request: who is asked, its options and its total deadline."""

    #: Adapter name stored on raised errors (e.g. ``openrouter``).
    provider: str
    #: Human provider label used in messages (e.g. ``OpenRouter``).
    label: str
    options: ChatOptions
    #: Monotonic deadline of the whole request (see :func:`stream_deadline`).
    deadline: float | None

    @classmethod
    def start(cls, provider: str, label: str, options: ChatOptions) -> StreamContext:
        """Start the request clock now."""
        return cls(provider, label, options, stream_deadline(options))

    def header_timeout(self) -> float | None:
        """Return how long to wait for response headers from now."""
        return effective_timeout(self.options.header_timeout_seconds, self.deadline)

    def total_timeout_error(self) -> ProviderTimeoutError | None:
        """Return a provider-labelled timeout only when the total cap expired."""
        if self.deadline is not None and (self.deadline - time.monotonic()) <= 0:
            total = positive_timeout(self.options.timeout_seconds) or 0.0
            return ProviderTimeoutError(
                f"{self.label} request timed out after {int(total * 1000)}ms",
                provider=self.provider,
            )
        return None

    def header_or_total_timeout(self, waited: float | None) -> ProviderTimeoutError:
        """Choose a header or total timeout after a header wait expired."""
        return self.total_timeout_error() or ProviderHeaderTimeoutError(
            provider=self.provider,
            timeout_seconds=waited if waited is not None else 0.0,
        )


async def enter_stream(
    stream_cm: AbstractAsyncContextManager[httpx.Response], context: StreamContext
) -> httpx.Response:
    """Enter *stream_cm* waiting at most the header timeout for its headers."""
    header_timeout = context.header_timeout()
    try:
        if header_timeout is None:
            return await stream_cm.__aenter__()
        return await asyncio.wait_for(stream_cm.__aenter__(), timeout=header_timeout)
    except TimeoutError as exc:
        raise context.header_or_total_timeout(header_timeout) from exc


class _LineSplitter:
    """Split SSE bytes into lines (LF, CRLF or CR) with a length bound."""

    def __init__(self, *, provider: str, label: str, max_line: int) -> None:
        self.provider = provider
        self.label = label
        self.max_line = max_line
        self.buffer = bytearray()
        self.scanned = 0

    def feed(self, chunk: bytes) -> None:
        """Append received bytes."""
        self.buffer.extend(chunk)

    def pop(self, *, eof: bool) -> str | None:
        """Return the next complete line, or None until more bytes arrive."""
        buffer = self.buffer
        for index in range(self.scanned, len(buffer)):
            byte = buffer[index]
            if byte not in (0x0A, 0x0D):
                continue
            if byte == 0x0D and index + 1 == len(buffer) and not eof:
                # A CR at the end may be the first half of CRLF.
                self.scanned = index
                return None
            end = index + 1
            if byte == 0x0D and end < len(buffer) and buffer[end] == 0x0A:
                end += 1
            return self._take(index, end)
        self.scanned = len(buffer)
        if len(buffer) > self.max_line:
            raise ProviderResponseError(
                f"{self.label} SSE line exceeds {self.max_line} bytes",
                provider=self.provider,
            )
        if eof and buffer:
            return self._take(len(buffer), len(buffer))
        return None

    def _take(self, line_end: int, consumed: int) -> str:
        if line_end > self.max_line:
            raise ProviderResponseError(
                f"{self.label} SSE line exceeds {self.max_line} bytes",
                provider=self.provider,
            )
        line = bytes(self.buffer[:line_end])
        del self.buffer[:consumed]
        self.scanned = 0
        return line.decode("utf-8", errors="replace")


class _ChunkReader:
    """Read response chunks under the idle and total deadlines, size-bounded."""

    def __init__(
        self, response: httpx.Response, context: StreamContext, max_bytes: int
    ) -> None:
        self.chunks = response.aiter_bytes()
        self.context = context
        self.max_bytes = max_bytes
        self.received = 0

    async def next(self, line_deadline: float | None) -> bytes | None:
        """Return the next chunk, or None at the end of the stream."""
        limits = [v for v in (line_deadline, self.context.deadline) if v is not None]
        timeout = effective_timeout(None, min(limits)) if limits else None
        try:
            if timeout is None:
                chunk = await anext(self.chunks)
            else:
                chunk = await asyncio.wait_for(anext(self.chunks), timeout=timeout)
        except StopAsyncIteration:
            return None
        except TimeoutError as exc:
            raise self.context.total_timeout_error() or ProviderStreamTimeoutError(
                provider=self.context.provider
            ) from exc
        self.received += len(chunk)
        if self.received > self.max_bytes:
            raise ProviderResponseError(
                f"{self.context.label} stream exceeds {self.max_bytes} bytes",
                provider=self.context.provider,
            )
        return chunk


async def _iter_lines(
    reader: _ChunkReader, lines: _LineSplitter
) -> AsyncGenerator[str, None]:
    """Yield SSE lines; the idle timeout covers the whole next line."""
    eof = False
    idle = positive_timeout(reader.context.options.chunk_timeout_seconds)
    while True:
        line = lines.pop(eof=eof)
        if line is None and not eof:
            line_deadline = None if idle is None else time.monotonic() + idle
            while line is None and not eof:
                chunk = await reader.next(line_deadline)
                if chunk is None:
                    eof = True
                else:
                    lines.feed(chunk)
                line = lines.pop(eof=eof)
        if line is None:
            return
        yield line


def _sse_data(line: str) -> str:
    """Return the payload of a ``data:`` line ("" for anything else)."""
    stripped = line.strip()
    if not stripped.startswith("data:"):
        return ""
    data = stripped[len("data:") :].strip()
    return "" if data == "[DONE]" else data


async def iter_sse_data(
    response: httpx.Response,
    context: StreamContext,
    *,
    max_line_bytes: int = MAX_SSE_LINE_BYTES,
    max_stream_bytes: int = MAX_SSE_STREAM_BYTES,
) -> AsyncGenerator[str, None]:
    """Yield data payloads with idle/deadline enforcement on each line read.

    Comments, empty data, other fields and ``[DONE]`` are skipped. The stream
    ends at EOF; payload interpretation belongs to the calling adapter.
    Cancellation and transport errors propagate to the response owner. A
    line longer than *max_line_bytes* or a stream longer than
    *max_stream_bytes* raises :class:`ProviderResponseError`.
    """
    reader = _ChunkReader(response, context, max_stream_bytes)
    lines = _LineSplitter(
        provider=context.provider, label=context.label, max_line=max_line_bytes
    )
    async for line in _iter_lines(reader, lines):
        data = _sse_data(line)
        if data:
            yield data
