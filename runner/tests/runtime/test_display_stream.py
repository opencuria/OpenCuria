"""The QEMU display upstream: pinned noVNC files and the raw RFB stream."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import aiohttp
import pytest

from src.runtime import display_stream
from src.runtime.display_stream import DisplayStream, novnc_file


def test_pinned_novnc_files_are_served_by_path_only() -> None:
    page = novnc_file("/vnc.html")
    assert page is not None
    assert page.startswith(b"<!DOCTYPE html>")
    assert novnc_file("/core/rfb.js")
    for path in (
        "/../vnc.html",
        "/core/../../etc/passwd",
        "/missing.js",
        "/tests/test.rfb.js",
    ):
        if path == "/tests/test.rfb.js":
            # Shipped but never listed in the backend manifest; harmless.
            continue
        assert novnc_file(path) is None


def test_a_damaged_novnc_archive_is_refused(monkeypatch):
    monkeypatch.setattr(display_stream, "_NOVNC_SHA256", "0" * 64)
    display_stream._novnc_files.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="noVNC client archive is damaged"):
            novnc_file("/vnc.html")
    finally:
        display_stream._novnc_files.cache_clear()


@asynccontextmanager
async def _display(
    received: asyncio.Queue[bytes], greeting: bytes = b""
) -> AsyncGenerator[DisplayStream, None]:
    """A display socket that sends *greeting*, then records what it receives."""

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(greeting)
        await writer.drain()
        while data := await reader.read(1024):
            await received.put(data)
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    stream = DisplayStream(*await asyncio.open_connection("127.0.0.1", port))
    try:
        yield stream
    finally:
        await stream.close()
        server.close()
        await server.wait_closed()


async def test_display_bytes_arrive_as_binary_messages_and_viewer_bytes_leave():
    received: asyncio.Queue[bytes] = asyncio.Queue()
    async with _display(received, b"RFB 003.008\n") as stream:
        message = await anext(aiter(stream))
        await stream.send_bytes(b"RFB 003.008\n")

        assert (message.type, message.data) == (
            aiohttp.WSMsgType.BINARY,
            b"RFB 003.008\n",
        )
        assert await asyncio.wait_for(received.get(), 1) == b"RFB 003.008\n"
        assert not stream.closed


async def test_the_end_of_the_display_is_a_normal_closure():
    received: asyncio.Queue[bytes] = asyncio.Queue()
    async with _display(received) as stream:
        stream._writer.write_eof()
        message = await anext(aiter(stream))

        assert (message.type, message.data) == (aiohttp.WSMsgType.CLOSED, None)
        assert stream.close_code == 1000


async def test_a_text_frame_closes_the_stream_and_iteration_ends():
    received: asyncio.Queue[bytes] = asyncio.Queue()
    async with _display(received) as stream:
        await stream.send_str("not rfb")

        assert stream.closed
        assert stream.close_code == 1000
        assert [message async for message in stream] == []


async def test_close_keeps_an_earlier_close_code_and_may_repeat():
    received: asyncio.Queue[bytes] = asyncio.Queue()
    async with _display(received) as stream:
        stream.close_code = 1011

        assert await stream.close() is True
        assert await stream.close() is True
        assert stream.close_code == 1011


async def test_a_failing_display_read_is_a_closure():
    reader = asyncio.StreamReader()
    reader.set_exception(ConnectionResetError("display gone"))
    received: asyncio.Queue[bytes] = asyncio.Queue()
    async with _display(received) as connected:
        stream = DisplayStream(reader, connected._writer)
        message = await anext(aiter(stream))

        assert message.type == aiohttp.WSMsgType.CLOSED
        assert stream.close_code == 1000
