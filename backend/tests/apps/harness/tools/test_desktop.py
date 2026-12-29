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
        assert "request_user_control asks the user to take over" in tool.description


def test_title_names_the_action() -> None:
    tool = DesktopTool(AgentDesktop(DesktopWorld.create().accessor, "owner"))
    assert tool.title(DesktopArgs(action="stop")) == "Desktop: stop"


def test_a_request_for_the_user_names_itself_in_the_timeline() -> None:
    tool = DesktopTool(AgentDesktop(DesktopWorld.create().accessor, "owner"))
    args = DesktopArgs(action="request_user_control", reason="Solve the captcha")
    assert tool.title(args) == "Desktop: waiting for you to take over"


async def test_requesting_control_waits_until_the_user_gave_it_back(
    world: DesktopWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from apps.harness.computer_use import desktop as desktop_module

    monkeypatch.setattr(desktop_module, "_USER_CONTROL_POLL_SECONDS", 0.01)
    tool = DesktopTool(await world.agent())
    viewer = {
        "lease_id": "viewer",
        "owner_id": "7",
        "kind": "viewer",
        "epoch": "epoch",
        "revision": 1,
    }
    call = asyncio.create_task(
        tool.execute(
            {"action": "request_user_control", "reason": "Enter the SMS code"},
            _context(world),
        )
    )
    await asyncio.sleep(0.05)
    await world.accessor.desktop_action("hold", viewer)
    await world.accessor.desktop_action("input_acquire", viewer)
    await asyncio.sleep(0.05)
    assert not call.done()
    await world.accessor.desktop_action("input_release", viewer)

    result = await asyncio.wait_for(call, 1)

    assert "The user gave control back" in result.output
    assert result.metadata == {
        "user_control": "returned",
        "reason": "Enter the SMS code",
    }


async def test_a_request_the_user_never_answers_times_out(world: DesktopWorld) -> None:
    from dataclasses import replace

    tool = DesktopTool(await world.agent())
    ctx = replace(_context(world), question_timeout=0.05)

    with pytest.raises(ToolError, match="did not take over the desktop in time"):
        await tool.execute({"action": "request_user_control"}, ctx)


async def test_a_runner_that_is_away_is_not_a_user_who_does_not_answer(
    world: DesktopWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    desktop = await world.agent()
    tool = DesktopTool(desktop)
    request: dict[str, object] = {"action": "request_user_control"}
    reachable = world.accessor.desktop_action

    async def away(*_args: object) -> dict[str, object]:
        raise TimeoutError("the runner restarts for an update")

    monkeypatch.setattr(world.accessor, "desktop_action", away)
    with pytest.raises(ToolError, match="the runner restarts for an update"):
        await tool.execute(request, _context(world))

    # The run goes on, and so does its desktop once the runner is back.
    monkeypatch.setattr(world.accessor, "desktop_action", reachable)
    started = await tool.execute({"action": "start"}, _context(world))
    assert started.metadata["own_claim"] is True


def test_observations_respect_what_users_did_around_an_action() -> None:
    from apps.harness.computer_use.desktop import InputTurn
    from apps.harness.tools.base import ToolResult
    from apps.harness.tools.desktop import observed_through

    def shot() -> ToolResult:
        return ToolResult(
            output="clicked",
            metadata={"computer_use": {"code": "x"}},
            attachments=[{"type": "file", "url": "data:image/png;base64,AA"}],
            content=[{"type": "image_url", "image_url": {"url": "data:,"}}],
        )

    unchanged = shot()
    assert observed_through(unchanged, None) is unchanged
    assert observed_through(unchanged, InputTurn()) is unchanged
    withheld = observed_through(shot(), InputTurn(preempted=True))
    assert "took control of the desktop during this action" in withheld.output
    assert (withheld.attachments, withheld.content) == ([], None)
    assert withheld.metadata == {"computer_use": {"code": "x"}}
    noted = observed_through(shot(), InputTurn(user_operated=True))
    assert noted.output.startswith("[The user operated the desktop")
    assert noted.content is not None
    assert noted.content[0]["text"].startswith("[The user operated the desktop")
    assert noted.content[1]["type"] == "image_url"
