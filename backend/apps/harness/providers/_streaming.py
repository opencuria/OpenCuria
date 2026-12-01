"""Provider-neutral deadlines, HTTP timeouts and timed SSE data framing.

Adapters own authentication, HTTP status handling and wire payload parsing.
This module only controls waits and yields each non-empty SSE data line,
preserving the existing line-oriented framing and DONE-marker behavior.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator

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


def _total_timeout_error(
    *,
    provider: str,
    label: str,
    deadline: float | None,
    total_timeout: float | None,
) -> ProviderTimeoutError | None:
    """Return a provider-labelled timeout only when the total cap has expired."""
    if deadline is not None and (deadline - time.monotonic()) <= 0:
        total = positive_timeout(total_timeout) or 0.0
        return ProviderTimeoutError(
            f"{label} request timed out after {int(total * 1000)}ms",
            provider=provider,
        )
    return None


def header_or_total_timeout(
    *,
    provider: str,
    label: str,
    deadline: float | None,
    total_timeout: float | None,
    waited: float | None,
) -> ProviderTimeoutError:
    """Choose a header or total timeout after a header wait expires."""
    return _total_timeout_error(
        provider=provider,
        label=label,
        deadline=deadline,
        total_timeout=total_timeout,
    ) or ProviderHeaderTimeoutError(
        provider=provider,
        timeout_seconds=waited if waited is not None else 0.0,
    )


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


async def iter_sse_data(
    response: httpx.Response,
    *,
    provider: str,
    label: str,
    chunk_timeout: float | None,
    deadline: float | None,
    total_timeout: float | None,
    max_line_bytes: int = MAX_SSE_LINE_BYTES,
    max_stream_bytes: int = MAX_SSE_STREAM_BYTES,
) -> AsyncIterator[str]:
    """Yield data payloads with idle/deadline enforcement on each line read.

    Comments, empty data, other fields and ``[DONE]`` are skipped. The stream
    ends at EOF; payload interpretation belongs to the calling adapter.
    Cancellation and transport errors propagate to the response owner. A
    line longer than *max_line_bytes* or a stream longer than
    *max_stream_bytes* raises :class:`ProviderResponseError`.
    """
    chunks = response.aiter_bytes()
    lines = _LineSplitter(provider=provider, label=label, max_line=max_line_bytes)
    received = 0
    eof = False
    while True:
        line = lines.pop(eof=eof)
        if line is None:
            if eof:
                return
            # The idle timeout covers the whole next line, as before.
            idle = positive_timeout(chunk_timeout)
            line_deadline = None if idle is None else time.monotonic() + idle
            while line is None and not eof:
                limits = [v for v in (line_deadline, deadline) if v is not None]
                timeout = effective_timeout(None, min(limits)) if limits else None
                try:
                    if timeout is None:
                        chunk = await anext(chunks)
                    else:
                        chunk = await asyncio.wait_for(anext(chunks), timeout=timeout)
                except StopAsyncIteration:
                    eof = True
                except TimeoutError as exc:
                    raise _total_timeout_error(
                        provider=provider,
                        label=label,
                        deadline=deadline,
                        total_timeout=total_timeout,
                    ) or ProviderStreamTimeoutError(provider=provider) from exc
                else:
                    received += len(chunk)
                    if received > max_stream_bytes:
                        raise ProviderResponseError(
                            f"{label} stream exceeds {max_stream_bytes} bytes",
                            provider=provider,
                        )
                    lines.feed(chunk)
                line = lines.pop(eof=eof)
            if line is None:
                return
        stripped = line.strip()
        if not stripped or stripped.startswith(":"):
            continue
        if not stripped.startswith("data:"):
            continue
        data = stripped[len("data:") :].strip()
        if data and data != "[DONE]":
            yield data
