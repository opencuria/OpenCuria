"""Compressed HTTP bodies of servers nobody vouches for, decoded in small steps.

httpx decodes a received chunk at once, and only then a reader can count it
against its limit. A compressed chunk grows up to a thousandfold, and with every
further coding a thousandfold again: a few hundred bytes become gigabytes.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import httpx
from typing_extensions import override

#: Compressed bytes decoded at once; at most 8 MiB come out.
STEP_BYTES = 8 * 1024


def _steps(chunk: bytes) -> Iterator[bytes]:
    for start in range(0, len(chunk), STEP_BYTES):
        yield chunk[start : start + STEP_BYTES]


def _refuse_nesting(codings: int) -> None:
    if codings > 1:
        raise httpx.DecodingError("The response is compressed more than once")


class _SteppedStream(httpx.SyncByteStream):
    def __init__(self, inner: httpx.SyncByteStream, codings: int) -> None:
        self._inner = inner
        self._codings = codings

    @override
    def __iter__(self) -> Iterator[bytes]:
        _refuse_nesting(self._codings)
        for chunk in self._inner:
            yield from _steps(chunk)

    @override
    def close(self) -> None:
        self._inner.close()


class _AsyncSteppedStream(httpx.AsyncByteStream):
    def __init__(self, inner: httpx.AsyncByteStream, codings: int) -> None:
        self._inner = inner
        self._codings = codings

    @override
    async def __aiter__(self) -> AsyncIterator[bytes]:
        _refuse_nesting(self._codings)
        async for chunk in self._inner:
            for step in _steps(chunk):
                yield step

    @override
    async def aclose(self) -> None:
        await self._inner.aclose()


def decode_in_steps(response: httpx.Response) -> httpx.Response:
    """Return a transport's *response* so that limits on its body hold.

    Reading a body with more than one coding raises ``httpx.DecodingError``;
    status and headers stay readable.
    """
    named = response.headers.get_list("content-encoding", split_commas=True)
    codings = sum(name.strip().lower() not in {"", "identity"} for name in named)
    if codings:
        stream = response.stream
        if isinstance(stream, httpx.AsyncByteStream):
            response.stream = _AsyncSteppedStream(stream, codings)
        else:
            response.stream = _SteppedStream(stream, codings)
    return response
