"""Hooks that keep a running Codex turn from its next step."""

from __future__ import annotations

from typing import Any

import pytest

from apps.harness.engines.codex import hold as hold_module
from apps.harness.engines.codex.hold import (
    CALL,
    EVERYTHING,
    NOTHING,
    REQUEST,
    REQUESTS,
)
from tests.apps.harness.engines.codex.handover_fixtures import HeldHome


async def test_a_hold_waits_for_its_marker_and_leaves_nothing_behind(tmp_path):
    guest = HeldHome(tmp_path)
    await guest.hold.place(REQUESTS)
    assert (guest.hold.placed, guest.hold.refused) == (REQUESTS, False)
    assert guest.markers() == ["hold-1"]
    assert set(guest.server.settings["hooks"]) == {REQUEST}
    assert guest.hold.age < 60
    await guest.hold.place(EVERYTHING)
    assert guest.markers() == ["hold-2"], "every hold has a marker of its own"
    assert set(guest.server.settings["hooks"]) == {REQUEST, CALL}
    await guest.hold.place(NOTHING)
    assert (guest.hold.placed, guest.markers()) == (NOTHING, [])
    assert guest.server.settings["hooks"] is None


async def test_what_waits_in_front_of_the_hold_is_known(tmp_path):
    guest = HeldHome(tmp_path)
    await guest.hold.place(EVERYTHING)
    guest.report("started", REQUEST, "pre-model-request:0:x")
    guest.report("started", CALL, "pre-tool-use:0:/config.toml:call-7")
    assert guest.hold.holds_request("root")
    assert not guest.hold.holds_request("child")
    assert guest.hold.held_calls() == {"call-7"}
    guest.hold.observe("item/started", {"item": {"id": "x"}})
    guest.report("started", CALL, "other", statusMessage="a hook of the user")
    assert guest.hold.held_calls() == {"call-7"}
    await guest.hold.lift()
    assert not guest.hold.holds_request("root")


async def test_a_hold_that_does_not_wait_is_not_used_again(tmp_path):
    """The guest cannot run it: the step it was in front of went on."""
    guest = HeldHome(tmp_path)
    await guest.hold.place(REQUESTS)
    guest.report("completed", REQUEST, "unknown", status="failed")
    assert not guest.hold.refused
    guest.report("started", REQUEST, "run")
    guest.report("completed", REQUEST, "run", status="failed")
    assert guest.hold.refused
    assert not guest.hold.holds_request("root")


@pytest.mark.parametrize("reason", ["refuses", "trusts"])
async def test_an_app_server_that_does_not_take_a_hold_runs_on(tmp_path, reason):
    guest = HeldHome(tmp_path)
    setattr(guest.server, reason, reason == "refuses")
    await guest.hold.place(REQUESTS)
    assert (guest.hold.placed, guest.hold.refused) == (NOTHING, True)
    assert guest.markers() == []


async def test_a_marker_is_removed_as_soon_as_the_workspace_is_back(
    tmp_path, monkeypatch
):
    """With it the turn would wait for ever."""
    monkeypatch.setattr(hold_module, "_RETRY_SECONDS", 0.01)
    guest = HeldHome(tmp_path)
    await guest.hold.place(REQUESTS)
    exec_wait, failures = guest.accessor.exec_wait, 3

    async def away(command: list[str], **options: Any) -> Any:
        nonlocal failures
        if failures:
            failures -= 1
            raise ConnectionError("The runner is away")
        return await exec_wait(command, **options)

    monkeypatch.setattr(guest.accessor, "exec_wait", away)
    await guest.hold.lift()
    assert (failures, guest.markers()) == (0, [])


async def test_a_hold_that_cannot_be_placed_says_so(tmp_path, monkeypatch):
    guest = HeldHome(tmp_path)

    async def away(*_args: object, **_options: object) -> Any:
        raise ConnectionError("The runner is away")

    monkeypatch.setattr(guest.accessor, "exec_wait", away)
    with pytest.raises(ConnectionError):
        await guest.hold.place(REQUESTS)
    assert (guest.hold.placed, guest.hold.refused) == (NOTHING, False)
