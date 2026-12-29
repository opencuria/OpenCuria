"""The DevTools client reaches the browser only through workspace TCP streams."""

from __future__ import annotations

from typing import Any

import pytest

from apps.harness.browser import cdp
from apps.harness.browser.cdp import CdpConnection, CdpError
from tests.apps.harness.browser.devtools_fixtures import (
    BROWSER_PATH,
    DevToolsError,
    FakeDevTools,
)


def answer(method: str, params: dict[str, Any], session: str | None) -> dict[str, Any]:
    if method == "Fail.now":
        raise DevToolsError("No such frame")
    return {"method": method, "params": params, "session": session}


async def test_connects_over_loopback_and_routes_answers() -> None:
    devtools = FakeDevTools(answer)
    accessor = devtools.accessor()

    connection = await CdpConnection.open(accessor)
    try:
        first = await connection.call("Target.getTargets")
        second = await connection.call(
            "Runtime.evaluate", {"expression": "1"}, session_id="s-1"
        )
    finally:
        await connection.aclose()

    assert accessor.tcp == [("127.0.0.1", 39222), ("127.0.0.1", 39222)]
    assert devtools.paths == [BROWSER_PATH]
    assert first == {"method": "Target.getTargets", "params": {}, "session": None}
    assert second["session"] == "s-1"
    assert all(stream.closed for stream in devtools.streams)


async def test_errors_and_closed_connections_raise() -> None:
    devtools = FakeDevTools(answer)
    connection = await CdpConnection.open(devtools.accessor())

    with pytest.raises(CdpError, match="No such frame"):
        await connection.call("Fail.now")
    await connection.aclose()
    with pytest.raises(CdpError, match="closed"):
        await connection.call("Target.getTargets")


async def test_a_browser_that_does_not_run_or_answer_fails_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    down = FakeDevTools(answer, down=True)
    with pytest.raises(CdpError, match="not running"):
        await CdpConnection.open(down.accessor())

    monkeypatch.setattr(cdp, "_TIMEOUT", 0.05)
    hung = FakeDevTools(answer, silent=True)
    connection = await CdpConnection.open(hung.accessor())
    try:
        with pytest.raises(CdpError, match="timed out"):
            await connection.call("Target.getTargets")
    finally:
        await connection.aclose()


async def test_events_pings_and_split_messages_reach_the_right_caller() -> None:
    devtools = FakeDevTools(answer, chatty=True)
    connection = await CdpConnection.open(devtools.accessor())
    try:
        assert (await connection.call("Page.enable"))["method"] == "Page.enable"
        assert (await connection.call("Page.reload"))["method"] == "Page.reload"
    finally:
        await connection.aclose()


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"http_status": 404}, "not running"),
        ({"content_length": False, "http_status": 500}, "not running"),
        ({"upgrade": "reject"}, "refused DevTools"),
        ({"upgrade": "drop"}, "closed DevTools"),
    ],
)
async def test_a_browser_without_devtools_fails_cleanly(
    options: dict[str, Any], message: str
) -> None:
    devtools = FakeDevTools(answer, **options)

    with pytest.raises(CdpError, match=message):
        await CdpConnection.open(devtools.accessor())

    assert all(stream.closed for stream in devtools.streams)


async def test_an_answer_without_content_length_is_read_to_its_end() -> None:
    connection = await CdpConnection.open(
        FakeDevTools(answer, content_length=False).accessor()
    )
    await connection.aclose()


@pytest.mark.parametrize("options", [{"oversized": True}, {}])
async def test_a_closing_or_flooding_browser_fails_waiting_calls(
    options: dict[str, Any],
) -> None:
    connection = await CdpConnection.open(FakeDevTools(answer, **options).accessor())
    try:
        with pytest.raises(CdpError, match="closed"):
            await connection.call("Page.enable" if options else "Browser.close")
        with pytest.raises(CdpError, match="closed"):
            await connection.call("Target.getTargets")
    finally:
        await connection.aclose()
