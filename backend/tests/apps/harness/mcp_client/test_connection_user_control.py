"""Desktop MCP calls wait for a user in control and start the shared browser."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import pytest
from mcp.types import CallToolResult, ImageContent, TextContent

from apps.harness.browser.shared import SharedBrowserError
from apps.harness.computer_use import desktop as desktop_module
from apps.harness.mcp_client import connection as connection_module
from apps.harness.tools.base import ToolError
from tests.apps.harness.computer_use.desktop_fixtures import connection
from tests.apps.harness.computer_use.lease_fixtures import DesktopWorld

VIEWER = {
    "lease_id": "viewer",
    "owner_id": "7",
    "kind": "viewer",
    "epoch": "epoch",
    "revision": 1,
}


@pytest.fixture
async def desktop_workspace() -> AsyncIterator[DesktopWorld]:
    world = DesktopWorld.create()
    yield world
    await world.aclose()


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop_module, "_USER_CONTROL_POLL_SECONDS", 0.01)


@pytest.fixture
def browser(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    ensure = AsyncMock()
    monkeypatch.setattr(connection_module, "ensure_shared_browser", ensure)
    return ensure


async def _playwright(world: DesktopWorld):
    conn = connection(await world.agent(), "playwright")
    conn.tool_policy = {"exclusive_input": True, "shared_browser": True}
    return conn


async def test_playwright_calls_start_the_shared_browser_on_the_desktop(
    desktop_workspace: DesktopWorld, browser: AsyncMock
) -> None:
    conn = await _playwright(desktop_workspace)

    await conn.call_tool("browser_navigate", {"url": "https://example.com"})

    browser.assert_awaited_once()
    assert browser.await_args is not None
    assert browser.await_args.args[1] == {
        "DISPLAY": ":1",
        "XAUTHORITY": "/root/.Xauthority",
    }
    browser.side_effect = SharedBrowserError("did not start")
    with pytest.raises(ToolError, match="did not start"):
        await conn.call_tool("browser_navigate", {"url": "https://example.com"})


async def test_waiting_for_the_user_does_not_eat_the_call_budget(
    desktop_workspace: DesktopWorld, browser: AsyncMock
) -> None:
    world = desktop_workspace
    conn = await _playwright(world)
    conn.request_timeout_seconds = 0.2
    await world.accessor.desktop_action("hold", VIEWER)
    await world.accessor.desktop_action("input_acquire", VIEWER)

    call = asyncio.create_task(conn.call_tool("browser_snapshot", {}))
    await asyncio.sleep(0.4)
    assert not call.done()
    await world.accessor.desktop_action("input_release", VIEWER)
    result = await asyncio.wait_for(call, 1)

    assert result.output.startswith("[The user operated the desktop")


async def test_an_observation_made_while_the_user_took_over_is_withheld(
    desktop_workspace: DesktopWorld, browser: AsyncMock
) -> None:
    world = desktop_workspace
    conn = await _playwright(world)
    await world.accessor.desktop_action("hold", VIEWER)

    async def taken_over(*_args: object, **_kwargs: object) -> CallToolResult:
        await world.accessor.desktop_action("input_acquire", VIEWER)
        return CallToolResult(
            content=[
                TextContent(type="text", text='textbox "Password": typed'),
                ImageContent(type="image", data="AAAA", mimeType="image/png"),
            ]
        )

    session = conn._session
    assert isinstance(session, AsyncMock)
    session.call_tool.side_effect = taken_over

    result = await conn.call_tool("browser_take_screenshot", {})

    assert "observation was withheld" in result.output
    assert "typed" not in result.output
    assert (result.attachments, result.content) == ([], None)
    assert world.runner.input_owner == "viewer"
