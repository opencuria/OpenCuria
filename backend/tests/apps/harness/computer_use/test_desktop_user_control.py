"""A user taking control pauses agent desktop input; it never stops the agent."""

from __future__ import annotations

import asyncio

import pytest

from apps.harness.computer_use import desktop as desktop_module
from apps.harness.computer_use.desktop import (
    DesktopBusyError,
    DesktopUserControlError,
)
from tests.apps.harness.computer_use.lease_fixtures import DesktopWorld

VIEWER = {
    "lease_id": "viewer",
    "owner_id": "7",
    "kind": "viewer",
    "epoch": "epoch",
    "revision": 1,
}


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop_module, "_USER_CONTROL_POLL_SECONDS", 0.01)


async def take(world: DesktopWorld) -> None:
    await world.accessor.desktop_action("hold", VIEWER)
    assert (await world.accessor.desktop_action("input_acquire", VIEWER))["ok"]


async def give_back(world: DesktopWorld) -> None:
    await world.accessor.desktop_action("input_release", VIEWER)


async def test_agent_input_waits_while_a_user_controls_the_desktop(
    desktop_workspace: DesktopWorld,
) -> None:
    world = desktop_workspace
    agent = await world.agent()
    await take(world)

    waiting = asyncio.create_task(agent.wait_while_user_controls())
    await asyncio.sleep(0.05)
    assert not waiting.done()
    await give_back(world)
    await asyncio.wait_for(waiting, 1)

    async with agent.operation(exclusive_input=True) as turn:
        assert agent.lease is not None
        assert world.runner.input_owner == agent.lease.lease_id
    assert not turn.preempted


async def test_a_user_who_keeps_control_is_reported_after_the_wait(
    desktop_workspace: DesktopWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(desktop_module, "USER_CONTROL_WAIT_SECONDS", 0.05)
    world = desktop_workspace
    agent = await world.agent()
    await take(world)

    with pytest.raises(DesktopUserControlError, match="user has control"):
        await agent.wait_while_user_controls()
    with pytest.raises(DesktopUserControlError):
        async with agent.operation(exclusive_input=True):
            pytest.fail("ran while the user had control")
    assert world.runner.input_owner == "viewer"


async def test_another_agent_is_still_busy_not_a_user(
    desktop_workspace: DesktopWorld,
) -> None:
    world = desktop_workspace
    first, second = await world.agent(), await world.agent()
    async with first.operation(exclusive_input=True):
        with pytest.raises(DesktopBusyError) as busy:
            async with second.operation(exclusive_input=True):
                pytest.fail("two agents held input")
    assert not isinstance(busy.value, DesktopUserControlError)


async def test_turns_tell_of_a_takeover_during_and_since_the_last_operation(
    desktop_workspace: DesktopWorld,
) -> None:
    world = desktop_workspace
    agent = await world.agent()
    async with agent.operation(exclusive_input=True) as first:
        pass
    assert (first.user_operated, first.preempted) == (False, False)

    async with agent.operation(exclusive_input=True) as during:
        await take(world)
    assert during.preempted
    await give_back(world)

    async with agent.operation(exclusive_input=True) as after:
        pass
    assert after.user_operated
    async with agent.operation(exclusive_input=True) as later:
        pass
    assert not later.user_operated


async def test_awaiting_the_user_ends_once_they_took_over_and_gave_back(
    desktop_workspace: DesktopWorld,
) -> None:
    world = desktop_workspace
    agent = await world.agent()

    waiting = asyncio.create_task(agent.await_user_turn())
    await asyncio.sleep(0.05)
    assert not waiting.done()
    assert world.runner.display_active
    await take(world)
    await asyncio.sleep(0.05)
    assert not waiting.done()
    await give_back(world)
    await asyncio.wait_for(waiting, 1)

    # The answer already told the agent to observe again: no second note.
    async with agent.operation(exclusive_input=True) as turn:
        pass
    assert not turn.user_operated
