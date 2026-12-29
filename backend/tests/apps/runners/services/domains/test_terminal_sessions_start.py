"""How a terminal starts, and who hears of it."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
from asgiref.sync import sync_to_async

from apps.runners.enums import TaskStatus
from apps.runners.exceptions import (
    RunnerOfflineError,
    WorkspaceNotFoundError,
    WorkspaceStateError,
)
from apps.runners.models.workspaces import Task, Workspace
from apps.runners.services.domains import terminal_sessions
from common import realtime
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.harness.support.helpers import poll_until
from tests.apps.runners.support.terminals import (
    CAPABILITIES,
    address,
    connect_runner,
    disconnect_runner,
    output,
    receives,
    set_runner,
    watch,
)
from tests.support.socketio_clients import SocketIoClient

pytestmark = pytest.mark.django_db(transaction=True)


async def test_the_client_that_asked_receives_the_terminal(
    api, machine, workspace, user
) -> None:
    tab, other_tab = await api.client(user), await api.client(user)
    terminal = await api.start(workspace, user, tab.sid)

    (request,) = machine.events("task:start_terminal")
    # Secrets are already on the workspace disk; a terminal start carries none.
    assert set(request) == {"task_id", "workspace_id", "cols", "rows", "owner"}
    assert request["owner"] == str(user.pk)
    task = await Task.objects.aget(pk=request["task_id"])
    assert task.status == TaskStatus.COMPLETED

    started = {
        **address(workspace, terminal),
        "task_id": request["task_id"],
        "position": 0,
    }
    assert await tab.hears() == ["terminal:started", started]
    # The user's other connections know of it and attach if they asked for it.
    assert await other_tab.hears() == ["terminal:started", started]
    await api.prints(terminal, b"$ ")
    await api.prints(terminal, b"ls\r\n")
    assert output(await tab.hears()) == (0, b"$ ")
    assert output(await tab.hears()) == (2, b"ls\r\n")
    assert await other_tab.hears_nothing()


async def test_a_request_without_a_client_is_for_those_watching_the_workspace(
    api, workspace, user, member
) -> None:
    tab, elsewhere = await api.client(user), await api.client(user)
    stranger = await api.client(member)
    await watch(tab, workspace)
    await watch(stranger, workspace)

    terminal = await api.start(workspace, user)
    await api.prints(terminal, b"$ ")

    assert (await tab.hears())[0] == "terminal:started"
    assert output(await tab.hears()) == (0, b"$ ")
    assert (await elsewhere.hears())[0] == "terminal:started"
    assert await elsewhere.hears_nothing()
    assert await stranger.hears_nothing()


async def test_output_waits_until_the_client_is_attached(
    api, machine, workspace, user, monkeypatch
) -> None:
    """The first prompt may overtake the look-up of who asked for the terminal."""
    tab = await api.client(user)
    task = await api.terminals.start_terminal(
        workspace.id, user_id=user.pk, client_id=tab.sid
    )
    looked_up = asyncio.Event()
    load = terminal_sessions.load_runner_task

    async def slowly(*args: Any) -> Any:
        await looked_up.wait()
        return await load(*args)

    monkeypatch.setattr(terminal_sessions, "load_runner_task", slowly)
    opening = asyncio.create_task(api.opened(task, "t1"))
    await asyncio.sleep(0)
    printing = asyncio.create_task(api.prints("t1", b"$ "))
    assert await tab.hears_nothing()
    looked_up.set()
    await asyncio.gather(opening, printing)

    assert (await tab.hears())[0] == "terminal:started"
    assert output(await tab.hears()) == (0, b"$ ")


async def test_the_client_may_be_connected_to_another_api_process(
    api, workspace, user
) -> None:
    """Two run side by side during an update; the runner is at one of them."""
    other = api.events.server()

    async def connect(sid: str, _environ: object, _auth: object) -> None:
        await other.enter_room(sid, realtime.user_room(str(user.pk)), "/frontend")

    other.on("connect", connect, namespace="/frontend")
    tab, here = SocketIoClient(other, "/frontend"), await api.client(user)
    await tab.start()
    await here.hears_nothing()

    terminal = await api.start(workspace, user, tab.sid)
    await api.prints(terminal, b"$ ")

    assert (await tab.hears())[0] == "terminal:started"
    assert output(await tab.hears()) == (0, b"$ ")
    await api.terminals.handle_terminal_closed(
        api.runner.id, {**address(workspace, terminal), "reason": "exited"}
    )
    assert (await tab.hears())[0] == "terminal:closed"
    await api.prints(terminal, b"late")
    assert await tab.hears_nothing()


async def test_nobody_else_s_connection_can_be_named(
    api, workspace, user, member
) -> None:
    tab, stranger = await api.client(user), await api.client(member)
    terminal = await api.start(workspace, user, stranger.sid)
    await api.prints(terminal, b"$ ")

    assert (await tab.hears())[0] == "terminal:started"
    assert await tab.hears_nothing()
    assert await stranger.hears_nothing()


async def test_a_terminal_of_nobody_ends_at_once(api, machine, workspace, user) -> None:
    """Its requester was deleted meanwhile, or is not on record."""
    tab = await api.client(user)
    await watch(tab, workspace)
    task = await api.terminals.start_terminal(workspace.id, user_id=user.pk)
    await Task.objects.filter(pk=task.pk).aupdate(requested_by=None)
    terminal = await api.opened(task)

    assert machine.events("terminal:close") == [address(workspace, terminal)]
    event, data = await tab.hears()
    assert (event, data["task_id"]) == ("workspace:error", str(task.pk))


@pytest.mark.parametrize(
    "forgery", ["unknown-task", "foreign-runner", "other-workspace"]
)
async def test_forged_terminal_started_is_ignored(
    api, machine, workspace, user, forgery
) -> None:
    """A runner only announces terminals for its own start task there."""
    tab = await api.client(user)
    task = await api.terminals.start_terminal(
        workspace.id, user_id=user.pk, client_id=tab.sid
    )
    started = {**address(workspace, "t1"), "task_id": str(task.pk)}
    runner_id = machine.id
    if forgery == "unknown-task":
        started["task_id"] = str(uuid.uuid4())
    elif forgery == "foreign-runner":
        runner_id = str(uuid.uuid4())
    else:
        started["workspace_id"] = str(uuid.uuid4())

    await api.terminals.handle_terminal_started(runner_id, started)

    assert await tab.hears_nothing()
    assert not realtime.frontend_rooms("terminal:")
    assert not machine.events("terminal:close")
    await task.arefresh_from_db()
    assert task.status == TaskStatus.IN_PROGRESS


async def test_a_terminal_waits_for_a_runner_that_restarts(
    api, machine, runner, workspace, user
) -> None:
    await disconnect_runner(runner)
    start = asyncio.create_task(api.start(workspace, user))
    await asyncio.sleep(0.1)
    assert not start.done()
    await connect_runner(runner, *CAPABILITIES)
    api.service.runner_links.refresh()
    assert await start
    assert machine.events("task:start_terminal")


async def test_a_terminal_that_cannot_start_leaves_nothing(
    api, machine, runner, workspace, user
) -> None:
    await disconnect_runner(runner)
    with pytest.raises(RunnerOfflineError):
        await api.terminals.start_terminal(workspace.id, user_id=user.pk)
    await Workspace.objects.filter(pk=workspace.pk).aupdate(
        status=WorkspaceStatus.STOPPED
    )
    with pytest.raises(WorkspaceStateError):
        await api.terminals.start_terminal(workspace.id, user_id=user.pk)
    with pytest.raises(WorkspaceNotFoundError):
        await api.terminals.start_terminal(uuid.uuid4(), user_id=user.pk)
    assert not await Task.objects.aexists()
    assert not machine.received


async def test_a_start_the_runner_did_not_survive_is_repeated(
    api, machine, runner, workspace, user
) -> None:
    """The next process of the runner is asked for the same terminal."""
    tab = await api.client(user)
    task = await api.terminals.start_terminal(
        workspace.id, user_id=user.pk, client_id=tab.sid
    )
    [request] = await receives(machine, "task:start_terminal")
    await set_runner(runner, process_epoch="process-2", sid="next-sid")
    api.service.runner_links.refresh()

    starts = await receives(machine, "task:start_terminal", count=2)
    assert starts == [request, request]
    terminal = await api.opened(task)

    assert (await tab.hears())[1]["terminal_id"] == terminal
    await task.arefresh_from_db()
    assert task.status == TaskStatus.COMPLETED
    # Nobody asks for it any more, and what is announced once more is known.
    await set_runner(runner, process_epoch="process-3", sid="third-sid")
    api.service.runner_links.refresh()
    await api.opened(task, terminal)
    assert await tab.hears_nothing()
    assert len(machine.events("task:start_terminal")) == 2
    assert not machine.events("terminal:close")


async def test_a_start_without_an_answer_fails_and_leaves_no_terminal(
    api, machine, workspace, user, monkeypatch
) -> None:
    monkeypatch.setattr(terminal_sessions, "START_SECONDS", 0.2)
    tab = await api.client(user)
    await watch(tab, workspace)
    task = await api.terminals.start_terminal(
        workspace.id, user_id=user.pk, client_id=tab.sid
    )

    event, data = await tab.hears()

    assert (event, data["task_id"]) == ("workspace:error", str(task.pk))
    assert "in time" in data["error"]
    await task.arefresh_from_db()
    assert (task.status, task.error) == (TaskStatus.FAILED, data["error"])
    # Its user was told that there is none.
    late = await api.opened(task)
    assert machine.events("terminal:close") == [address(workspace, late)]
    assert await tab.hears_nothing()


async def test_a_runner_that_cannot_open_it_is_not_asked_again(
    api, machine, runner, workspace, user
) -> None:
    task = await api.terminals.start_terminal(workspace.id, user_id=user.pk)
    await receives(machine, "task:start_terminal")
    results = api.service.workspace_results
    await sync_to_async(results.handle_workspace_error)(
        str(task.pk), "no shell", runner_id=machine.id
    )
    await poll_until(lambda: not api.service.runner_links.watch()._watched)

    await set_runner(runner, process_epoch="process-2", sid="next-sid")
    api.service.runner_links.refresh()

    await task.arefresh_from_db()
    assert (task.status, task.error) == (TaskStatus.FAILED, "no shell")
    assert len(machine.events("task:start_terminal")) == 1


async def test_a_terminal_is_announced_again_if_its_user_did_not_hear_of_it(
    api, machine, workspace, user, monkeypatch
) -> None:
    """Redis was away, or this process ended in the middle of it."""
    tab = await api.client(user)
    task = await api.terminals.start_terminal(
        workspace.id, user_id=user.pk, client_id=tab.sid
    )
    with monkeypatch.context() as outage:
        outage.setattr(
            realtime, "emit_to_rooms", AsyncMock(side_effect=ConnectionError)
        )
        with pytest.raises(ConnectionError):
            await api.opened(task, "t1")
    await task.arefresh_from_db()
    assert task.status == TaskStatus.IN_PROGRESS

    await api.opened(task, "t1")

    assert (await tab.hears())[0] == "terminal:started"
    await task.arefresh_from_db()
    assert task.status == TaskStatus.COMPLETED
