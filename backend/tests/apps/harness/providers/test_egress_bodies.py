"""Provider response bodies are read up to their limit; error bodies never raise."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from apps.harness.providers.base import ProviderResponseError
from apps.harness.providers.egress import (
    MAX_ERROR_BYTES,
    read_error_text,
    read_error_text_sync,
    read_limited,
    read_limited_sync,
)

TOO_LARGE = r"^Completion response exceeds 10 bytes$"


class _Stream(httpx.SyncByteStream, httpx.AsyncByteStream):
    """Chunks of a body, then optionally a network failure; counts reads."""

    def __init__(self, *chunks: bytes, fail: bool = False) -> None:
        self.chunks = chunks
        self.fail = fail
        self.read = 0

    def _next(self) -> Iterator[bytes]:
        for chunk in self.chunks:
            self.read += 1
            yield chunk
        if self.fail:
            raise httpx.ReadError("connection reset")

    def __iter__(self) -> Iterator[bytes]:
        yield from self._next()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._next():
            yield chunk


def _response(*chunks: bytes, fail: bool = False, **headers: str) -> httpx.Response:
    return httpx.Response(
        200,
        headers={name.replace("_", "-"): value for name, value in headers.items()},
        stream=_Stream(*chunks, fail=fail),
    )


async def _read(response: httpx.Response, limit: int, *, sync: bool) -> bytes:
    if sync:
        return read_limited_sync(response, limit, provider="openai", label="Completion")
    return await read_limited(response, limit, provider="openai", label="Completion")


@pytest.mark.parametrize("sync", [False, True])
async def test_bodies_up_to_the_limit_are_read_whole(sync: bool) -> None:
    body = await _read(
        _response(b"12345", b"67890", content_length="10"), 10, sync=sync
    )

    assert body == b"1234567890"


@pytest.mark.parametrize("sync", [False, True])
@pytest.mark.parametrize(
    "response",
    [
        lambda: _response(b"x", content_length="11"),
        lambda: _response(b"123456", b"78901"),
    ],
    ids=["declared", "streamed"],
)
async def test_bodies_over_the_limit_fail_with_label_limit_and_provider(
    sync: bool, response
) -> None:
    with pytest.raises(ProviderResponseError, match=TOO_LARGE) as raised:
        await _read(response(), 10, sync=sync)

    assert raised.value.provider == "openai"


@pytest.mark.parametrize("sync", [False, True])
async def test_an_unreadable_length_header_falls_back_to_counting(sync: bool) -> None:
    body = await _read(_response(b"small", content_length="many"), 10, sync=sync)

    assert body == b"small"


async def _error_text(response: httpx.Response, limit: int, *, sync: bool) -> str:
    if sync:
        return read_error_text_sync(response, limit)
    return await read_error_text(response, limit)


@pytest.mark.parametrize("sync", [False, True])
@pytest.mark.parametrize(
    ("chunks", "fail", "limit", "text"),
    [
        ((), False, 100, ""),
        ((), True, 100, "<unreadable body>"),
        ((b"rate limited",), True, 100, "rate limited"),
        ((b"rate limited",), True, 4, "rate"),
        ((b"over ", b"quota"), False, 7, "over qu"),
        ((b"bad \xff byte",), False, 100, "bad � byte"),
    ],
)
async def test_error_text_keeps_what_arrived_up_to_its_limit(
    sync: bool, chunks: tuple[bytes, ...], fail: bool, limit: int, text: str
) -> None:
    assert await _error_text(_response(*chunks, fail=fail), limit, sync=sync) == text


@pytest.mark.parametrize("sync", [False, True])
async def test_error_bodies_stop_reading_at_the_cap(sync: bool) -> None:
    stream = _Stream(b"x" * MAX_ERROR_BYTES, b"never read")

    text = await _error_text(httpx.Response(500, stream=stream), 10, sync=sync)

    assert text == "x" * 10
    assert stream.read == 1
