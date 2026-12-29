"""Terminals belong to a user and outlive every connection between them."""

from __future__ import annotations

import asyncio
import base64
import uuid
from typing import Any
from unittest.mock import DEFAULT, AsyncMock, Mock

import pytest
from django.db import OperationalError

from apps.runners.exceptions import RunnerCallTimeoutError
from apps.runners.models.workspaces import Workspace
from apps.runners.services.domains import terminal_sessions
from common import realtime
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceOperation, WorkspaceStatus
from common.workspace_sharing import WorkspaceSharing
from tests.apps.harness.support.helpers import poll_until
from tests.apps.runners.support.terminals import (
    CAPABILITIES,
    ApiProcess,
    address,
    connect_runner,
    disconnect_runner,
    output,
    receives,
    watch,
)
from tests.support.socketio_clients import SocketIoClient

pytestmark = pytest.mark.django_db(transaction=True)


def typed(workspace: Workspace, terminal_id: str, text: str) -> dict[str, Any]:
    data = base64.b64encode(text.encode()).decode()
    return {**address(workspace, terminal_id), "data": data}


def arrived(received: list[tuple[str, dict[str, Any]]]) -> str:
    """Return what was typed into the terminals of a runner."""
    pieces = [data["data"] for event, data in received if event == "terminal:input"]
    return b"".join(map(base64.b64decode, pieces)).decode()


async def attach(
    client: SocketIoClient, workspace: Workspace, terminal_id: str, position: int | None
) -> list[Any]:
    """Attach a client and return the answer."""
    await client.emit(
        "frontend:terminal_attach",
        {**address(workspace, terminal_id), "position": position},
    )
    return await client.hears()


# --- Attach -------------------------------------------------------------------


async def test_a_new_connection_goes_on_where_the_last_one_was(
    api, machine, workspace, user
) -> None:
    tab = await api.client(user)
    terminal = await api.start(workspace, user, tab.sid)
    await api.prints(terminal, b"before ")
    await tab.hears()
    assert output(await tab.hears()) == (0, b"before ")
    await tab.stop()
    # Nobody hears this; the runner has it.
    await api.prints(terminal, b"meanwhile ")

    tab = await api.client(user)
    assert await attach(tab, workspace, terminal, 7) == [
        "terminal:attached",
        {**address(workspace, terminal), "position": 7},
    ]
    await api.prints(terminal, b"after")
    assert output(await tab.hears()) == (7, b"meanwhile after")
    assert not machine.events("terminal:close")


async def test_everything_kept_is_repeated_without_a_position(
    api, workspace, user
) -> None:
    tab = await api.client(user)
    terminal = await api.start(workspace, user, tab.sid)
    await api.prints(terminal, b"0123")
    phone = await api.client(user)
    assert (await attach(phone, workspace, terminal, None))[1]["position"] == 0
    await api.prints(terminal)
    assert output(await phone.hears()) == (0, b"0123")


async def test_a_terminal_outlives_the_api_process(
    api, machine, monkeypatch, workspace, user
) -> None:
    """Nothing about it was in the memory of the one that started it."""
    terminal = await api.start(workspace, user, (await api.client(user)).sid)
    await api.prints(terminal, b"before ")

    successor = ApiProcess(monkeypatch, machine)
    tab = await successor.client(user)
    # Output of a terminal nobody is attached to reaches nobody.
    await successor.prints(terminal, b"meanwhile ")
    assert await tab.hears_nothing()
    assert (await attach(tab, workspace, terminal, 7))[0] == "terminal:attached"
    await successor.prints(terminal, b"after")
    assert output(await tab.hears()) == (7, b"meanwhile after")
    await tab.emit("frontend:terminal_input", typed(workspace, terminal, "ls\n"))
    assert await receives(machine, "terminal:input") == [
        typed(workspace, terminal, "ls\n")
    ]


async def test_an_attached_client_asks_again_for_missing_output(
    api, machine, workspace, user
) -> None:
    tab = await api.client(user)
    terminal = await api.start(workspace, user, tab.sid)
    await tab.hears()
    await api.prints(terminal, b"0123")
    await tab.hears()
    assert (await attach(tab, workspace, terminal, 2))[1]["position"] == 2
    # It is in the room already: one question to the runner is enough.
    assert len(machine.events("terminal:attach")) == 1
    await api.prints(terminal)
    assert output(await tab.hears()) == (2, b"23")


@pytest.mark.parametrize("case", ["other-user", "other-workspace", "gone", "stopped"])
async def test_what_is_not_the_user_s_terminal_is_unknown(
    api, machine, workspace, user, member, case
) -> None:
    """Whatever the reason, it looks the same and no output leaves."""
    terminal = await api.start(workspace, user, (await api.client(user)).sid)
    intruder = await api.client(member if case == "other-user" else user)
    asked = address(workspace, terminal)
    if case == "other-workspace":
        asked["workspace_id"] = str(uuid.uuid4())
    elif case == "gone":
        asked["terminal_id"] = "terminal-of-before"
    elif case == "stopped":
        await Workspace.objects.filter(pk=workspace.pk).aupdate(
            status=WorkspaceStatus.STOPPED
        )
    await intruder.emit("frontend:terminal_attach", asked)

    assert await intruder.hears() == ["terminal:closed", {**asked, "reason": "unknown"}]
    await api.prints(terminal, b"secret")
    assert await intruder.hears_nothing()


async def test_attaching_waits_for_a_runner_that_restarts(
    api, runner, workspace, user
) -> None:
    terminal = await api.start(workspace, user, (await api.client(user)).sid)
    await disconnect_runner(runner)
    tab = await api.client(user)
    answer = asyncio.create_task(attach(tab, workspace, terminal, 0))
    await asyncio.sleep(0.1)
    assert not answer.done()
    await connect_runner(runner, *CAPABILITIES)
    api.service.runner_links.refresh()
    assert (await answer)[0] == "terminal:attached"


@pytest.mark.parametrize("outage", ["offline", "silent", "refusing"])
async def test_a_client_is_told_to_try_again(
    api, machine, runner, workspace, user, outage, monkeypatch
) -> None:
    """Not possible now is not gone: the terminal still runs."""
    terminal = await api.start(workspace, user, (await api.client(user)).sid)
    if outage == "offline":
        await disconnect_runner(runner)
    elif outage == "silent":
        machine.failure = RunnerCallTimeoutError("terminal:attach")
    else:

        async def refuse(*_: object, **__: object) -> dict[str, object]:
            return {"ok": False, "error": "The workspace is being captured"}

        monkeypatch.setattr(api.service.runner_transport, "call_runner", refuse)
    tab = await api.client(user)
    event, data = await attach(tab, workspace, terminal, 0)
    assert (event, data["terminal_id"], data["code"]) == (
        "terminal:error",
        terminal,
        "conflict",
    )
    if outage == "refusing":
        assert data["error"] == "The workspace is being captured"
    await api.prints(terminal, b"secret")
    assert await tab.hears_nothing()


async def test_a_terminal_that_ends_while_attaching_is_left(
    api, machine, workspace, user, monkeypatch
) -> None:
    terminal = await api.start(workspace, user, (await api.client(user)).sid)
    tab = await api.client(user)
    ask = machine.call_runner

    async def once(*args: Any, **kwargs: Any) -> dict[str, Any]:
        answer = await ask(*args, **kwargs)
        machine.terminals.pop(terminal, None)
        return answer

    monkeypatch.setattr(api.service.runner_transport, "call_runner", once)
    event, data = await attach(tab, workspace, terminal, 0)
    assert (event, data["reason"]) == ("terminal:closed", "unknown")
    (room,) = realtime.frontend_rooms("terminal:")
    assert not realtime.in_frontend_room(tab.sid, room)


async def test_runners_before_1_0_keep_terminals_with_their_connection(
    api, machine, runner, workspace, user
) -> None:
    """LEGACY(runner-without-capabilities): no positions, nothing to attach to."""
    await connect_runner(runner)
    machine.resumes = False
    tab = await api.client(user)
    terminal = await api.start(workspace, user, tab.sid)
    event, started = await tab.hears()
    assert (event, "position" in started) == ("terminal:started", False)
    await api.prints(terminal, b"$ ")
    assert output(await tab.hears()) == (None, b"$ ")

    successor = await api.client(user)
    event, data = await attach(successor, workspace, terminal, 2)
    assert (event, data["reason"]) == ("terminal:closed", "unknown")
    # Nor can it end what it does not have; the runner does that by itself.
    await successor.emit("frontend:terminal_close", address(workspace, terminal))
    assert await successor.hears_nothing()
    assert not machine.events("terminal:attach", "terminal:close")
    # The connection that has it still renews and ends it.
    await api.terminals.renew_terminal_leases()
    assert machine.events("terminal:renew")
    await tab.emit("frontend:terminal_close", address(workspace, terminal))
    assert await receives(machine, "terminal:close")


# --- Commands of the clients --------------------------------------------------


async def test_commands_of_an_attached_client_arrive_in_order(
    api, machine, workspace, user
) -> None:
    before = workspace.last_activity_at
    tab = await api.client(user)
    terminal = await api.start(workspace, user, tab.sid)
    machine.received.clear()
    for letter in "echo 1\n":
        await tab.emit("frontend:terminal_input", typed(workspace, terminal, letter))
    await tab.emit(
        "frontend:terminal_resize",
        {**address(workspace, terminal), "cols": 120, "rows": 40},
    )
    await tab.emit("frontend:terminal_input", typed(workspace, terminal, "2"))
    await tab.emit("frontend:terminal_resize", address(workspace, terminal))
    await tab.emit("frontend:terminal_close", address(workspace, terminal))
    await receives(machine, "terminal:close")

    # What waits goes together, but never past another command.
    resize = [event for event, _ in machine.received].index("terminal:resize")
    assert arrived(machine.received[:resize]) == "echo 1\n"
    assert machine.received[resize:] == [
        (
            "terminal:resize",
            {**address(workspace, terminal), "cols": 120, "rows": 40},
        ),
        ("terminal:input", typed(workspace, terminal, "2")),
        ("terminal:resize", {**address(workspace, terminal), "cols": 80, "rows": 24}),
        ("terminal:close", address(workspace, terminal)),
    ]
    await workspace.arefresh_from_db()
    assert workspace.last_activity_at > before


@pytest.mark.parametrize(
    ("command", "extra"),
    [("attach", {}), ("input", {"data": "eA=="}), ("resize", {}), ("close", {})],
)
async def test_a_busy_workspace_answers_every_command(
    api, machine, workspace, user, command, extra
) -> None:
    """Nothing reaches a machine whose disk is being captured."""
    tab = await api.client(user)
    terminal = await api.start(workspace, user, tab.sid)
    await tab.hears()
    machine.received.clear()
    await Workspace.objects.filter(pk=workspace.pk).aupdate(
        active_operation=WorkspaceOperation.CAPTURING_IMAGE
    )
    await tab.emit(
        f"frontend:terminal_{command}", {**address(workspace, terminal), **extra}
    )
    event, data = await tab.hears()
    assert (event, data["terminal_id"], data["code"]) == (
        "terminal:error",
        terminal,
        "conflict",
    )
    assert "captur" in data["error"]
    with pytest.raises(ConflictError):
        await api.terminals.start_terminal(workspace.id, user_id=user.pk)
    assert not machine.events("task:start_terminal", f"terminal:{command}")
    await api.prints(terminal, b"still here")
    assert output(await tab.hears()) == (0, b"still here")


async def test_input_waits_for_a_runner_that_restarts(
    api, machine, runner, workspace, user
) -> None:
    tab = await api.client(user)
    terminal = await api.start(workspace, user, tab.sid)
    await disconnect_runner(runner)
    for letter in "abc":
        await tab.emit("frontend:terminal_input", typed(workspace, terminal, letter))
    await asyncio.sleep(0.1)
    assert not machine.events("terminal:input")
    await connect_runner(runner, *CAPABILITIES)
    api.service.runner_links.refresh()
    await poll_until(lambda: arrived(machine.received) == "abc")


async def test_input_that_cannot_be_sent_takes_the_rest_along(
    api, machine, runner, workspace, user
) -> None:
    """Half a command must not arrive once the runner is back."""
    tab = await api.client(user)
    terminal = await api.start(workspace, user, tab.sid)
    await tab.hears()
    await disconnect_runner(runner)
    for letter in "ab":
        await tab.emit("frontend:terminal_input", typed(workspace, terminal, letter))
    refused = [await tab.hears() for _ in range(2)]
    assert [event for event, _ in refused] == ["terminal:error"] * 2
    await connect_runner(runner, *CAPABILITIES)
    await tab.emit("frontend:terminal_input", typed(workspace, terminal, "c"))
    assert await receives(machine, "terminal:input") == [
        typed(workspace, terminal, "c")
    ]


async def test_input_on_a_dead_connection_is_told_and_takes_the_rest_along(
    api, machine, workspace, user
) -> None:
    """The row names a connected runner until its connection times out."""
    tab = await api.client(user)
    terminal = await api.start(workspace, user, tab.sid)
    await tab.hears()
    machine.dead = True
    for text in ("rm -r /data", "/old\n"):
        await tab.emit("frontend:terminal_input", typed(workspace, terminal, text))
    refused = [await tab.hears() for _ in range(2)]
    assert [event for event, _ in refused] == ["terminal:error"] * 2
    assert "may not have arrived" in refused[0][1]["error"]
    machine.dead = False
    await tab.emit("frontend:terminal_input", typed(workspace, terminal, "ls\n"))
    await receives(machine, "terminal:input")
    assert arrived(machine.received) == "ls\n"


async def test_input_waits_for_a_database_that_restarts(
    api, machine, workspace, user, monkeypatch
) -> None:
    tab = await api.client(user)
    terminal = await api.start(workspace, user, tab.sid)
    access = api.terminals.workspace_access
    outage = Mock(side_effect=[OperationalError("restarting"), DEFAULT, DEFAULT])
    outage.return_value = True
    monkeypatch.setattr(access, "can_user_access_workspace", outage)
    for letter in "abc":
        await tab.emit("frontend:terminal_input", typed(workspace, terminal, letter))
    await poll_until(lambda: arrived(machine.received) == "abc")


@pytest.mark.parametrize("away", ["database", "transport"])
async def test_input_the_server_fails_to_send_is_told_and_takes_the_rest_along(
    api, machine, workspace, user, monkeypatch, away
) -> None:
    """A server without its database or Redis must not lose keys in silence."""
    tab = await api.client(user)
    terminal = await api.start(workspace, user, tab.sid)
    await tab.hears()
    with monkeypatch.context() as patch:
        if away == "database":
            patch.setattr(
                api.terminals.workspace_access,
                "can_user_access_workspace",
                Mock(side_effect=OperationalError("restarting")),
            )
        else:
            patch.setattr(
                api.service.runner_transport,
                "deliver",
                AsyncMock(side_effect=ConnectionError("no Redis")),
            )
        for text in ("rm -r /data", "/old\n"):
            await tab.emit("frontend:terminal_input", typed(workspace, terminal, text))
        refused = [await tab.hears() for _ in range(2)]
    assert [event for event, _ in refused] == ["terminal:error"] * 2
    assert "may not have arrived" in refused[0][1]["error"]
    await tab.emit("frontend:terminal_input", typed(workspace, terminal, "ls\n"))
    await receives(machine, "terminal:input")
    assert arrived(machine.received) == "ls\n"


async def test_what_arrived_does_not_fail_for_its_activity_record(
    api, machine, workspace, user, monkeypatch
) -> None:
    """Told that it failed, the user would do it twice."""
    record = Mock(side_effect=OperationalError("restarting"))
    monkeypatch.setattr(api.terminals.workspaces, "touch_activity", record)
    tab = await api.client(user)
    terminal = await api.start(workspace, user, tab.sid)
    await tab.hears()
    await tab.emit("frontend:terminal_input", typed(workspace, terminal, "ls\n"))
    await receives(machine, "terminal:input")
    assert await tab.hears_nothing()
    assert arrived(machine.received) == "ls\n"
    assert record.call_count == 2


async def test_only_attached_clients_drive_a_terminal(
    api, machine, workspace, user, member
) -> None:
    owner, other_tab = await api.client(user), await api.client(user)
    stranger = await api.client(member)
    terminal = await api.start(workspace, user, owner.sid)
    for client in (stranger, other_tab):
        await client.emit("frontend:terminal_input", typed(workspace, terminal, "id\n"))
        await client.emit("frontend:terminal_resize", address(workspace, terminal))
    await stranger.emit("frontend:terminal_close", address(workspace, terminal))
    assert await stranger.hears_nothing(0.3)
    assert not machine.events("terminal:input", "terminal:resize", "terminal:close")


async def test_the_owner_ends_a_terminal_without_attaching(
    api, machine, workspace, user
) -> None:
    """For example a tab that was closed while the connection was away."""
    terminal = await api.start(workspace, user, (await api.client(user)).sid)
    phone = await api.client(user)
    await phone.emit("frontend:terminal_close", address(workspace, terminal))
    assert await receives(machine, "terminal:close") == [address(workspace, terminal)]


async def test_a_command_for_a_missing_workspace_is_dropped(api, machine, user) -> None:
    tab = await api.client(user)
    for workspace_id in ("not-an-id", str(uuid.uuid4())):
        for event in ("input", "resize", "close"):
            await tab.emit(
                f"frontend:terminal_{event}",
                {"workspace_id": workspace_id, "terminal_id": "t", "data": ""},
            )
    assert await tab.hears_nothing(0.3)
    assert not machine.received


# --- End and leases -----------------------------------------------------------


async def test_clients_learn_why_their_terminal_ended(
    api, machine, workspace, user
) -> None:
    tab = await api.client(user)
    terminal = await api.start(workspace, user, tab.sid)
    await tab.hears()
    closed = {**address(workspace, terminal), "reason": "idle"}
    await api.terminals.handle_terminal_closed(str(uuid.uuid4()), closed)
    assert await tab.hears_nothing()
    await api.terminals.handle_terminal_closed(machine.id, closed)
    assert await tab.hears() == ["terminal:closed", closed]
    assert not realtime.frontend_rooms("terminal:")


async def test_only_attached_terminals_are_renewed(
    api, machine, workspace, user
) -> None:
    """A terminal lives on without a client, but not for ever."""
    tab, leaving, closing = [await api.client(user) for _ in range(3)]
    kept = await api.start(workspace, user, tab.sid)
    for client in (leaving, closing):
        await watch(client, workspace)
    left = await api.start(workspace, user, leaving.sid)
    ended = await api.start(workspace, user, closing.sid)
    gone = await api.client(user)
    lost = await api.start(workspace, user, gone.sid)
    await leaving.emit(
        "frontend:unsubscribe_workspace", {"workspace_id": str(workspace.id)}
    )
    await gone.stop()
    await closing.emit("frontend:terminal_close", address(workspace, ended))
    # Unsubscribing and disconnecting end nothing.
    assert await receives(machine, "terminal:close") == [address(workspace, ended)]
    await poll_until(lambda: len(realtime.frontend_rooms("terminal:")) == 1)

    await api.terminals.renew_terminal_leases()

    assert machine.events("terminal:renew") == [
        {"terminals": [address(workspace, kept)]}
    ]
    for terminal in (left, lost):
        assert (await attach(leaving, workspace, terminal, None))[0] in {
            "terminal:started",
            "terminal:attached",
        }


async def test_who_may_not_use_the_workspace_any_more_loses_the_terminal(
    api, machine, workspace, user, member
) -> None:
    owner, guest = await api.client(user), await api.client(member)
    kept = await api.start(workspace, user, owner.sid)
    lost = await api.start(workspace, member, guest.sid)
    await guest.hears()
    await Workspace.objects.filter(pk=workspace.pk).aupdate(
        sharing=WorkspaceSharing.PRIVATE
    )

    await api.terminals.renew_terminal_leases()

    assert await guest.hears() == [
        "terminal:closed",
        {**address(workspace, lost), "reason": "unknown"},
    ]
    assert machine.events("terminal:close") == [address(workspace, lost)]
    assert machine.events("terminal:renew") == [
        {"terminals": [address(workspace, kept)]}
    ]
    await api.prints(lost, b"secret")
    assert await guest.hears_nothing()


async def test_nothing_is_renewed_at_a_runner_that_is_away(
    api, machine, runner, workspace, user
) -> None:
    await api.start(workspace, user, (await api.client(user)).sid)
    await disconnect_runner(runner)
    await api.terminals.renew_terminal_leases()
    assert not machine.events("terminal:renew")


async def test_terminals_are_renewed_while_clients_are_connected(
    api, machine, workspace, user, monkeypatch
) -> None:
    monkeypatch.setattr(terminal_sessions, "RENEWAL_SECONDS", 0.02)
    calls = 0
    renew = api.terminals.renew_terminal_leases

    async def failing_once() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConnectionError("The database is away")
        await renew()

    monkeypatch.setattr(api.terminals, "renew_terminal_leases", failing_once)
    tab = await api.client(user)
    await api.start(workspace, user, tab.sid)
    await receives(machine, "terminal:renew", count=2)
    renewing = api.terminals._renewals
    assert renewing is not None
    await api.client(user)
    assert api.terminals._renewals is renewing
    for sid in list(realtime._frontend_users):
        realtime.drop_frontend(sid)
    await asyncio.wait_for(renewing, 3)
