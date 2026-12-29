"""Tests for decoding compressed bodies of untrusted servers step by step."""

from __future__ import annotations

import gzip
import zlib
from collections.abc import AsyncIterator, Iterator
from contextlib import aclosing, closing

import httpx
import pytest
from typing_extensions import override

from common.http_bodies import STEP_BYTES, decode_in_steps

BODY = b"\0" * (64 * 1024 * 1024)
NESTED = "^The response is compressed more than once$"


class _Body(httpx.SyncByteStream, httpx.AsyncByteStream):
    """One chunk, as a server sends it."""

    def __init__(self, chunk: bytes) -> None:
        self.chunk = chunk
        self.closed = 0

    @override
    def __iter__(self) -> Iterator[bytes]:
        yield self.chunk

    @override
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.chunk

    @override
    def close(self) -> None:
        self.closed += 1

    @override
    async def aclose(self) -> None:
        self.closed += 1


class _SyncBody(httpx.SyncByteStream):
    def __init__(self, body: _Body) -> None:
        self.body = body

    @override
    def __iter__(self) -> Iterator[bytes]:
        return iter(self.body)

    @override
    def close(self) -> None:
        self.body.close()


def _response(
    stream: httpx.SyncByteStream | httpx.AsyncByteStream, coding: str
) -> httpx.Response:
    return decode_in_steps(
        httpx.Response(200, headers={"content-encoding": coding}, stream=stream)
    )


@pytest.mark.parametrize(
    ("coding", "compress"),
    [
        ("gzip", gzip.compress),
        ("deflate", zlib.compress),
        ("identity, GZIP", gzip.compress),
    ],
)
async def test_a_reader_can_stop_long_before_a_bomb_is_decoded(
    coding, compress
) -> None:
    packed = compress(BODY)
    assert len(packed) > 4 * STEP_BYTES
    asynchronous, synchronous = _Body(packed), _Body(packed)

    async with aclosing(_response(asynchronous, coding)) as response:
        first = await anext(response.aiter_bytes())
    with closing(_response(_SyncBody(synchronous), coding)) as response:
        assert next(response.iter_bytes()) == first

    assert 0 < len(first) <= 1100 * STEP_BYTES < len(BODY) / 4
    assert (asynchronous.closed, synchronous.closed) == (1, 1)


async def test_a_whole_body_is_decoded_unchanged() -> None:
    text = b"".join(b"%d " % number for number in range(50_000))
    packed = gzip.compress(text)
    assert len(packed) > STEP_BYTES

    assert await _response(_Body(packed), "gzip").aread() == text
    assert _response(_SyncBody(_Body(packed)), "gzip").read() == text


@pytest.mark.parametrize("coding", ["gzip, gzip", "deflate,gzip", "gzip, br"])
async def test_a_body_compressed_more_than_once_is_refused(coding: str) -> None:
    packed = gzip.compress(gzip.compress(b"text"))
    asynchronous = _response(_Body(packed), coding)
    synchronous = _response(_SyncBody(_Body(packed)), coding)

    assert asynchronous.status_code == synchronous.status_code == 200
    with pytest.raises(httpx.DecodingError, match=NESTED):
        await asynchronous.aread()
    with pytest.raises(httpx.DecodingError, match=NESTED):
        synchronous.read()


@pytest.mark.parametrize(
    "headers",
    [{}, {"content-encoding": "identity"}, {"content-encoding": ""}],
)
def test_uncompressed_bodies_pass_as_they_arrive(headers: dict[str, str]) -> None:
    body = _Body(b"x" * (2 * STEP_BYTES))
    response = httpx.Response(200, headers=headers, stream=body)

    assert decode_in_steps(response) is response
    assert response.stream is body
