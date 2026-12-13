"""Tests for the backend-owned desktop lifecycle tool."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import pytest
from pydantic import ValidationError

from apps.harness.access.guest import WINDOWS_GUEST
from apps.harness.computer_use.desktop import AgentDesktop
from apps.harness.tools.base import ToolContext, ToolError
from apps.harness.tools.desktop import DesktopArgs, DesktopTool
from tests.apps.harness.computer_use.lease_fixtures import (
    DesktopWorld,
    FakeDesktopRunner,
    LedgerAccessor,
)


@pytest.fixture
async def world() -> AsyncIterator[DesktopWorld]:
    world = DesktopWorld.create()
    yield world
    await world.aclose()


def _context(world: DesktopWorld) -> ToolContext:
    return ToolContext(
        session_id="session", workspace_id=str(world.workspace), accessor=world.accessor
    )


async def test_tool_validation_and_run_bound_identity(world: DesktopWorld) -> None:
    desktop = await world.agent()
    tool = DesktopTool(desktop)
    ctx = _context(world)
    assert not json.loads((await tool.execute({"action": "status"}, ctx)).output)[
        "own_claim"
    ]
    invalid: tuple[dict[str, object], ...] = (
        {"action": "toggle"},
        {"action": "start", "lease_id": "someone-else"},
    )
    for args in invalid:
        with pytest.raises(ValidationError):
            await tool.execute(args, ctx)
    assert json.loads((await tool.execute({"action": "start"}, ctx)).output)[
        "own_claim"
    ]


async def test_result_is_the_output_and_the_metadata(world: DesktopWorld) -> None:
    tool = DesktopTool(await world.agent())
    result = await tool.execute(DesktopArgs(action="start"), _context(world))
    assert json.loads(result.output) == result.metadata
    assert result.metadata["active"] is True
    stopped = await tool.execute({"action": "stop"}, _context(world))
    assert stopped.metadata["own_claim"] is False


async def test_desktop_failures_become_tool_errors(world: DesktopWorld) -> None:
    desktop = await world.agent()
    tool = DesktopTool(desktop)
    await desktop.aclose()
    with pytest.raises(ToolError, match="Agent desktop is closed") as failure:
        await tool.execute({"action": "status"}, _context(world))
    assert failure.value.tool == DesktopTool.name


async def test_description_tells_how_shell_gui_programs_reach_the_display() -> None:
    linux = DesktopTool(AgentDesktop(DesktopWorld.create().accessor, "owner"))
    assert "DISPLAY and XAUTHORITY are already configured" in linux.description
    windows_accessor = LedgerAccessor(FakeDesktopRunner("w"), guest=WINDOWS_GUEST)
    windows = DesktopTool(AgentDesktop(windows_accessor, "owner"))
    assert "run outside the desktop session" in windows.description
    assert "DISPLAY" not in windows.description
    for tool in (linux, windows):
        assert tool.description.startswith("Manage this agent's workspace desktop")
        assert tool.description.endswith("when this agent run finishes.")


def test_title_names_the_action() -> None:
    tool = DesktopTool(AgentDesktop(DesktopWorld.create().accessor, "owner"))
    assert tool.title(DesktopArgs(action="stop")) == "Desktop: stop"
