"""Tests for the size limit on the messages of an MCP server over HTTP."""

from __future__ import annotations

import gzip
from collections.abc import AsyncIterator

import httpx
import pytest

from apps.harness.mcp_client import http_messages
from apps.harness.mcp_client.http_messages import limit_messages

TOO_LARGE = r"^The MCP server's message is too large$"


@pytest.fixture(autouse=True)
def small_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http_messages, "MAX_MESSAGE_BYTES", 20)


def _response(
    chunks: list[bytes], media_type: str, coding: str = "identity"
) -> httpx.Response:
    async def body() -> AsyncIterator[bytes]:
        for chunk in chunks:
            yield chunk

    return limit_messages(
        httpx.Response(
            201,
            headers={"content-type": media_type, "content-encoding": coding},
            content=body(),
            extensions={"http_version": b"HTTP/1.1"},
        )
    )


async def test_a_body_may_have_the_limit_and_no_byte_more() -> None:
    response = _response([b"x" * 12, b"y" * 8], "application/json")

    assert await response.aread() == b"x" * 12 + b"y" * 8
    assert response.status_code == 201
    assert response.http_version == "HTTP/1.1"
    with pytest.raises(httpx.ReadError, match=TOO_LARGE):
        await _response([b"x" * 12, b"y" * 9], "application/json").aread()


async def test_the_limit_counts_decompressed_bytes() -> None:
    packed = gzip.compress(b"\0" * 1000)

    with pytest.raises(httpx.ReadError, match=TOO_LARGE):
        await _response([packed], "application/json", "gzip").aread()


@pytest.mark.parametrize("line_end", [b"\n", b"\r\n", b"\r"])
@pytest.mark.parametrize("size", [1, 2, 3, 7, 1000])
async def test_an_endless_stream_of_small_events_is_read(
    line_end: bytes, size: int
) -> None:
    """Only the open event counts, wherever the server cuts its chunks."""
    text = (b"data: 0123456789" + line_end * 2) * 10
    chunks = [text[start : start + size] for start in range(0, len(text), size)]

    response = _response(chunks, "text/event-stream; charset=utf-8")

    assert await response.aread() == text


@pytest.mark.parametrize("line_end", [b"\n", b"\r\n", b"\r"])
async def test_an_event_that_never_ends_is_refused(line_end: bytes) -> None:
    lines = [b"data: 1" + line_end] * 4

    with pytest.raises(httpx.ReadError, match=TOO_LARGE):
        await _response(lines, "Text/Event-Stream").aread()


async def test_a_body_that_only_looks_like_events_counts_as_a_whole() -> None:
    with pytest.raises(httpx.ReadError, match=TOO_LARGE):
        await _response([b"x\n\n"] * 7, "application/json").aread()
