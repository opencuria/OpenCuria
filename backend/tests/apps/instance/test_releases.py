"""The question for the newest release: what is sent, and every bad answer."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator

import pytest
from pytest_django import Settings

from apps.instance import releases
from apps.instance.releases import NoPointerError, channel_of, newest_release
from common.versions import Version
from tests.apps.instance.release_server_fixtures import (
    ReleaseServer,
    http_answer,
    pointer,
    release_server,
)


@pytest.fixture
async def server(settings: Settings) -> AsyncIterator[ReleaseServer]:
    async with release_server() as running:
        settings.OPENCURIA_RELEASE_POINTERS = running.address
        yield running


async def test_the_pointer_names_the_newest_release(server: ReleaseServer) -> None:
    server.answer = http_answer(pointer("1.44", withdrawn=["1.43"], later={"a": 1}))

    assert await newest_release("main") == Version(1, 44)


async def test_the_request_tells_nothing_about_the_installation(
    server: ReleaseServer, settings: Settings
) -> None:
    settings.OPENCURIA_VERSION = "1.43"
    server.answer = http_answer(pointer("1.44-dev.3"))

    await newest_release("dev")

    (request,) = server.requests
    line, *headers = request.strip().split("\r\n")
    assert line == "GET /dev.json HTTP/1.1"
    assert dict(header.split(": ", 1) for header in headers) == {
        "Host": server.address.removeprefix("http://"),
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "User-Agent": "OpenCuria",
    }


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (http_answer(b"", status="404 Not Found"), "http_404"),
        (http_answer(b"", status="500 Oops"), "http_500"),
        (
            http_answer(b"", status="302 Found", headers="Location: /other\r\n"),
            "http_302",
        ),
        (http_answer(b"<html>"), "not_json"),
        (http_answer(b"[" * 60_000), "not_json"),
        (http_answer(b"[]"), "unknown_format"),
        (http_answer(pointer("1.44", schema=2)), "unknown_format"),
        (http_answer(pointer(None)), "no_release_of_channel"),
        (http_answer(pointer(["1.44"])), "no_release_of_channel"),
        (http_answer(pointer("0.0-local")), "no_release_of_channel"),
        (http_answer(pointer("1.44; rm -rf /")), "no_release_of_channel"),
        (http_answer(pointer("1.44-dev.3")), "no_release_of_channel"),
        (http_answer(b" " * (releases.MAX_POINTER_BYTES + 1)), "too_long"),
        (b"nonsense\r\n\r\n", "RemoteProtocolError"),
        (b"", "RemoteProtocolError"),
    ],
)
async def test_a_bad_answer_is_none(
    server: ReleaseServer, answer: bytes, code: str
) -> None:
    server.answer = answer

    with pytest.raises(NoPointerError) as refused:
        await newest_release("main")

    assert refused.value.code == code
    assert len(server.requests) == 1


async def test_a_server_that_only_drips_does_not_hold_the_request(
    server: ReleaseServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(releases, "REQUEST_SECONDS", 0.3)

    async def drip(writer: asyncio.StreamWriter) -> None:
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n")
        for _ in range(1000):
            writer.write(b" ")
            await writer.drain()
            await asyncio.sleep(0.02)

    server.answer = drip
    started = time.monotonic()

    with pytest.raises(NoPointerError, match="TimeoutError"):
        await newest_release("main")

    assert time.monotonic() - started < 2


@pytest.mark.parametrize(
    "address", ["http://127.0.0.1:9", "file:///srv/pointers", "http://[", "nowhere"]
)
async def test_an_unusable_address_is_no_answer(
    settings: Settings, address: str
) -> None:
    settings.OPENCURIA_RELEASE_POINTERS = address

    with pytest.raises(NoPointerError):
        await newest_release("main")


def test_previews_are_the_channel_dev() -> None:
    assert channel_of(Version.parse("1.44")) == "main"
    assert channel_of(Version.parse("1.44-dev.3")) == "dev"
