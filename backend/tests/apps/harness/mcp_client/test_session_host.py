"""Tests for the Computer Use host a chat keeps across its runs (REPL and lease)."""

import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from apps.harness.access.base import RunnerAccessorError, WorkspaceByteStream
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.computer_use import desktop_leases
from apps.harness.mcp_client import session_host
from apps.harness.mcp_client.runtime import McpRuntime, RunScope
from apps.harness.mcp_client.session_host import (
    DEFAULT_IDLE_SECONDS,
    KEPT_IDLE_PER_WORKSPACE,
    ComputerUseSessionHost,
    HostAttachment,
    HostRequest,
    connection_fingerprint,
    idle_timeout_seconds,
    session_hosts,
)
from apps.harness.tools.base import ToolContext, ToolError, ToolRegistry
from apps.harness.tools.desktop import DesktopTool
from apps.plugins.bundled.computer_use import PLUGIN_ID, TOOL_POLICY
from apps.plugins.services.runtime_snapshot import (
    DesktopResourceSnapshot,
    EffectivePluginSnapshot,
    PluginMcpServerSnapshot,
    PluginResourcesSnapshot,
    PreparedPluginRuntime,
    WorkspacePluginSnapshot,
)
from tests.apps.harness.computer_use.lease_fixtures import (
    DesktopWorld,
    FakeDesktopRunner,
    LedgerAccessor,
)
from tests.support.rendered_logs import SECRET, rendered_logs

JS = "mcp_computer-use_cua_repl_js"
SERVER_ID = uuid4()


class ReplProcess(WorkspaceByteStream):
    """Stdio Computer Use server: keeps variables, fences stopped turns."""

    def __init__(self) -> None:
        super().__init__("workspace", f"repl-{uuid4()}")
        self.replies: asyncio.Queue[bytes] = asyncio.Queue()
        self.calls: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
        self.variables: dict[str, str] = {}
        self.fenced: set[str] = set()
        self.release = asyncio.Event()
        self.release.set()
        self.close_count = 0
        self.closed_in: asyncio.Task[object] | None = None
        self._calls: set[asyncio.Task[None]] = set()

    async def receive(self) -> bytes:
        return await self.replies.get()

    async def send(self, data: bytes) -> None:
        request = json.loads(data)
        if "id" not in request:
            return
        method = request["method"]
        if method == "initialize":
            result = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "cua", "version": "1"},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {"name": name, "inputSchema": {"type": "object"}}
                    for name in ("js", "js_reset", "turn_ended")
                ]
            }
        elif method == "tools/call":
            task = asyncio.create_task(self._call(request))
            self._calls.add(task)
            task.add_done_callback(self._calls.discard)
            return
        else:
            assert method == "ping"
            result = {}
        await self._reply(request["id"], result)

    async def _call(self, request: dict[str, Any]) -> None:
        params = request["params"]
        name, args = params["name"], params.get("arguments") or {}
        meta = (params.get("_meta") or {}).get("opencuria/context", {})
        self.calls.append((name, args, meta))
        if name == "turn_ended":
            if args["hook_event_name"] == "Stop":
                self.fenced.add(args["turn_id"])
            text = "ok"
        elif meta.get("turn_id") in self.fenced:
            await self._reply(
                request["id"],
                {"content": [{"type": "text", "text": "fenced"}], "isError": True},
            )
            return
        else:
            await self.release.wait()
            code = args["code"]
            if "=" in code:
                key, value = (part.strip() for part in code.split("=", 1))
                self.variables[key] = value
                text = value
            else:
                text = self.variables.get(code, "undefined")
        await self._reply(request["id"], {"content": [{"type": "text", "text": text}]})

    async def _reply(self, request_id: int, result: dict[str, Any]) -> None:
        message = {"jsonrpc": "2.0", "id": request_id, "result": result}
        await self.replies.put(json.dumps(message).encode() + b"\n")

    def turn_events(self) -> list[tuple[str, str]]:
        return [
            (args["turn_id"], args["hook_event_name"])
            for name, args, _ in self.calls
            if name == "turn_ended"
        ]

    async def send_eof(self) -> None:
        await asyncio.sleep(0)

    async def aclose(self) -> None:
        await asyncio.sleep(0)
        self.close_count += 1
        self.closed_in = asyncio.current_task()

    async def wait_closed(self) -> int | None:
        return None


def prepared(
    world: "HostWorld", *, version: str = "v1", plugins: bool = True
) -> PreparedPluginRuntime:
    server = PluginMcpServerSnapshot(
        id=SERVER_ID,
        name="CUA",
        slug="cua_repl",
        transport="stdio",
        command="cua",
        tool_policy=dict(TOOL_POLICY),
        resources=PluginResourcesSnapshot(
            desktop=DesktopResourceSnapshot(activation="first_tool")
        ),
        updated_at=version,
    )
    plugin = EffectivePluginSnapshot(
        id=PLUGIN_ID,
        name="Computer Use",
        slug="computer-use",
        description="",
        organization_id=None,
        is_global=True,
        mcp_servers=(server,),
    )
    return PreparedPluginRuntime(
        WorkspacePluginSnapshot(
            workspace_id=world.workspace,
            organization_id=uuid4(),
            plugins=(plugin,) if plugins else (),
        )
    )


@dataclass
class HostWorld:
    """The desktop world plus the REPL processes the accessor opened."""

    desktop: DesktopWorld
    processes: list[ReplProcess]

    @property
    def workspace(self) -> UUID:
        return self.desktop.workspace

    @property
    def runner(self) -> FakeDesktopRunner:
        return self.desktop.runner

    @property
    def accessor(self) -> LedgerAccessor:
        return self.desktop.accessor


@pytest.fixture
async def world() -> AsyncIterator[HostWorld]:
    desktop_workspace = DesktopWorld.create()
    processes: list[ReplProcess] = []

    async def open_process(launch: ProcessStreamLaunch) -> ReplProcess:
        process = ReplProcess()
        processes.append(process)
        return process

    desktop_workspace.accessor.opener = open_process
    yield HostWorld(desktop_workspace, processes)
    await session_hosts.close_all(reason="test")
    await desktop_workspace.aclose()


def rows(world: HostWorld) -> list[tuple[str, str, bool]]:
    return [
        (row.lease_id, row.state, row.activated) for row in world.runner.unfinished()
    ]


def host_of(chat: str = "chat") -> ComputerUseSessionHost:
    host = session_hosts.get(chat)
    assert host is not None
    return host


def lease_of(host: ComputerUseSessionHost) -> str:
    lease = host.desktop.lease
    assert lease is not None
    return lease.lease_id


def run(world, *, chat="chat", turn="turn-1", plan=None, options=None, version="v1"):
    """One run like the engines: setup, tools, finish, then aclose in finally."""

    async def body():
        runtime = McpRuntime()
        registry = ToolRegistry()
        ctx = ToolContext(
            session_id=chat, workspace_id=str(world.workspace), accessor=world.accessor
        )

        async def js(code):
            return (await registry.get(JS).execute({"code": code}, ctx)).output

        async def desktop(action):
            tool = registry.get(DesktopTool.name)
            return json.loads((await tool.execute({"action": action}, ctx)).output)

        try:
            await runtime.setup(
                prepared(world, version=version),
                world.accessor,
                RunScope(
                    session_id=chat,
                    turn_id=turn,
                    runtime_options=dict(options or {}),
                    owner_id=turn,
                ),
            )
            runtime.register_tools(registry)
            result = SimpleNamespace(runtime=runtime, js=js, desktop=desktop)
            result.connection = next(
                c for c in runtime.connections if c.plugin_slug == "computer-use"
            )
            result.value = await plan(result) if plan else None
            result.recordings = await runtime.finish()
            return result
        finally:
            await runtime.aclose()

    return asyncio.create_task(body())


async def test_runs_of_one_chat_share_state_process_and_reserved_lease(world):
    first = await run(world, plan=lambda r: r.js("x = 41"))
    host = host_of()
    assert not host.attached
    assert not host.closing
    lease_id = lease_of(host)
    # Run end: turn stopped, display claim released, reservation kept.
    assert [
        (lease_id_, state, activated) for lease_id_, state, activated in rows(world)
    ] == [(lease_id, "reserved", False)]
    assert world.runner.actions("unhold")[-1]["lease_id"] == lease_id

    second = await run(world, turn="turn-2", plan=lambda r: r.js("x"))
    assert second.value == "41"
    assert first.connection is second.connection is host.connection
    assert session_hosts.get("chat") is host
    [process] = world.processes
    js_turns = [meta["turn_id"] for name, _, meta in process.calls if name == "js"]
    assert js_turns == ["turn-1", "turn-2"]
    assert process.turn_events() == [("turn-1", "Stop"), ("turn-2", "Stop")]
    assert [row[0] for row in rows(world)] == [lease_id]
    assert process.close_count == 0

    await session_hosts.close_sessions(["chat"], reason="chat_deleted")
    # SDK scopes close in the actor task that opened them; no lease remains.
    assert process.close_count == 1
    assert process.closed_in is host._task
    assert host.closed
    assert session_hosts.get("chat") is None
    assert not rows(world)


async def test_chats_never_share_a_host(world):
    await run(world, chat="chat-a", plan=lambda r: r.js("x = a"))
    second = await run(world, chat="chat-b", plan=lambda r: r.js("x"))
    assert second.value == "undefined"
    assert len(world.processes) == 2
    assert session_hosts.get("chat-a") is not session_hosts.get("chat-b")
    assert len(rows(world)) == 2


async def test_server_change_and_removal_replace_the_host(world):
    await run(world, plan=lambda r: r.js("x = 1"))
    old = host_of()
    old_lease = lease_of(old)
    changed = await run(world, turn="turn-2", version="v2", plan=lambda r: r.js("x"))
    assert changed.value == "undefined"
    assert old.closed
    assert old.close_reason == "configuration_changed"
    assert world.processes[0].close_count == 1
    assert len(world.processes) == 2
    assert world.runner.leases[old_lease].state == "released"

    current = host_of()
    runtime = McpRuntime()
    try:
        await runtime.setup(
            prepared(world, plugins=False),
            world.accessor,
            RunScope(session_id="chat", turn_id="turn-3"),
        )
    finally:
        await runtime.aclose()
    assert current.closed
    assert current.close_reason == "server_removed"
    assert not rows(world)


async def test_unhealthy_lease_or_new_runner_epoch_starts_a_fresh_host(world):
    await run(world, plan=lambda r: r.js("x = 1"))
    old = host_of()
    world.runner.leases[lease_of(old)].expired = True
    await run(world, turn="turn-2", plan=lambda r: r.js("x"))
    assert old.closed
    assert old.close_reason == "unhealthy"
    renewed = host_of()
    assert renewed is not old
    assert len(world.processes) == 2

    world.runner.epoch = "restarted"
    await run(world, turn="turn-3", plan=lambda r: r.js("x"))
    assert renewed.closed
    assert session_hosts.get("chat") is not renewed
    assert len(world.processes) == 3


async def test_startup_failure_is_skipped_and_leaves_no_host_or_lease(world):
    async def broken(launch: ProcessStreamLaunch) -> WorkspaceByteStream:
        raise RuntimeError("spawn failed")

    world.accessor.opener = broken
    runtime = McpRuntime()
    try:
        await runtime.setup(
            prepared(world),
            world.accessor,
            RunScope(session_id="chat", turn_id="turn-1"),
        )
        assert [skip["server"] for skip in runtime.skipped] == ["cua_repl"]
        assert runtime.connections == []
        assert runtime.desktop is None
    finally:
        await runtime.aclose()
    assert session_hosts.get("chat") is None
    assert not rows(world)


async def test_only_the_newest_idle_hosts_of_a_workspace_are_kept(world):
    chats = [f"chat-{number}" for number in range(KEPT_IDLE_PER_WORKSPACE + 1)]
    for chat in chats:
        await run(world, chat=chat, plan=lambda r: r.js("x = 1"))
    # The first chat goes on: now the second one has waited longest.
    await run(world, chat=chats[0], turn="turn-2", plan=lambda r: r.js("x"))
    oldest = host_of(chats[1])

    await run(world, chat="another", plan=lambda r: r.js("x = 1"))

    assert oldest._task is not None
    await asyncio.wait_for(asyncio.shield(oldest._task), 5)
    assert oldest.close_reason == "too_many_idle"
    kept = [chat for chat in chats if session_hosts.get(chat) is not None]
    assert kept == [chats[0], *chats[2:]]


async def test_idle_timeout_closes_connection_and_releases_lease(world, settings):
    settings.COMPUTER_USE_SESSION_IDLE_SECONDS = 0.05
    await run(world, plan=lambda r: r.js("x = 1"))
    host = host_of()
    lease_id = lease_of(host)
    assert host._task is not None
    await asyncio.wait_for(asyncio.shield(host._task), 5)
    assert host.close_reason == "idle"
    assert world.processes[0].close_count == 1
    assert world.runner.leases[lease_id].state == "released"
    assert session_hosts.get("chat") is None


async def test_lease_failure_cancels_the_attached_run_and_closes_the_host(world):
    async def plan(result):
        await result.js("x = 1")
        lease = result.runtime.desktop.lease
        # Exactly what a rejected renewal does (DesktopLease._renew).
        lease.healthy = False
        lease._on_failure()
        await asyncio.sleep(30)
        pytest.fail("the attached run was not interrupted")

    task = run(world, plan=plan)
    with pytest.raises(asyncio.CancelledError):
        await task
    [process] = world.processes
    assert process.close_count == 1
    assert session_hosts.get("chat") is None
    assert not rows(world)


async def test_desktop_stop_only_interrupts_and_the_repl_continues(world):
    async def plan(result):
        await result.js("x = 7")
        assert not (await result.desktop("stop"))["own_claim"]
        assert (await result.desktop("start"))["own_claim"]
        return await result.js("x")

    finished = await run(world, plan=plan)
    assert finished.value == "7"
    assert world.processes[0].turn_events() == [
        ("turn-1", "DesktopStop"),
        ("turn-1", "Stop"),
    ]
    assert session_hosts.get("chat") is not None


async def test_concurrent_second_run_of_a_chat_gets_its_own_connection(world):
    attached, proceed = asyncio.Event(), asyncio.Event()

    async def hold(result):
        await result.js("x = first")
        attached.set()
        await proceed.wait()

    first = run(world, plan=hold)
    await attached.wait()
    host = host_of()
    second = await run(world, turn="turn-2", plan=lambda r: r.js("x"))
    assert second.value == "undefined"
    assert len(world.processes) == 2
    assert world.processes[1].close_count == 1
    assert host.attached
    assert session_hosts.get("chat") is host
    proceed.set()
    await first
    assert not host.attached
    assert world.processes[0].close_count == 0
    assert [row[0] for row in rows(world)] == [lease_of(host)]


@pytest.mark.django_db(transaction=True)
async def test_chat_deletion_closes_hosts_of_the_chat_and_its_subagents(
    harness_workspace, monkeypatch
):
    from asgiref.sync import sync_to_async

    from apps.harness.models.sessions import HarnessSession
    from apps.harness.services import HarnessService

    def create(parent=None):
        return HarnessSession.objects.create(
            workspace=harness_workspace,
            organization_id=harness_workspace.organization_id,
            created_by=harness_workspace.created_by,
            parent=parent,
        )

    root = await sync_to_async(create)()
    child = await sync_to_async(create)(root)
    closed = []

    async def close_sessions(session_ids, *, reason):
        closed.append(({str(value) for value in session_ids}, reason))

    async def emit(event, data):
        return None

    monkeypatch.setattr(session_hosts, "close_sessions", close_sessions)
    await HarnessService(emit=emit).delete_session(root.id)
    assert closed == [({str(root.id), str(child.id)}, "chat_deleted")]


async def test_the_fingerprint_follows_the_server_setup(world):
    first = await run(world, plan=lambda r: r.js("x = 1"))
    connection = first.connection

    def digest(**changes: Any) -> str:
        options: dict[str, Any] = {"server_version": "v1", "runtime_artifact": {}}
        options.update(changes)
        return connection_fingerprint(connection, **options)

    baseline = digest()
    assert baseline == digest()
    assert len(baseline) == 64
    assert digest(server_version="v2") != baseline
    assert digest(runtime_artifact={"sha256": "abc"}) != baseline
    connection.env = {**connection.env, "EXTRA": "1"}
    assert digest() != baseline


def test_the_idle_timeout_comes_from_the_settings(settings):
    settings.COMPUTER_USE_SESSION_IDLE_SECONDS = 42
    assert idle_timeout_seconds() == 42.0
    del settings.COMPUTER_USE_SESSION_IDLE_SECONDS
    assert idle_timeout_seconds() == DEFAULT_IDLE_SECONDS


async def test_closing_an_idle_chat_spares_an_attached_run(world):
    attached, proceed = asyncio.Event(), asyncio.Event()

    async def hold(result):
        await result.js("x = 1")
        attached.set()
        await proceed.wait()

    running = run(world, plan=hold)
    await attached.wait()
    host = host_of()

    await session_hosts.close_idle("chat", reason="chat_settings_changed")
    assert not host.closing
    proceed.set()
    await running

    await session_hosts.close_idle("chat", reason="chat_settings_changed")
    assert host.closed
    assert host.close_reason == "chat_settings_changed"
    assert not rows(world)


async def test_workspace_matches_close_hosts_from_another_thread(world):
    await run(world, plan=lambda r: r.js("x = 1"))
    host = host_of()

    await asyncio.to_thread(
        session_hosts.close_workspaces, lambda _ws: False, reason="other"
    )
    assert not host.closing
    await asyncio.to_thread(
        session_hosts.close_workspaces,
        lambda workspace: workspace == str(world.workspace),
        reason="workspace_stopped",
    )

    assert host._task is not None
    await asyncio.wait_for(asyncio.shield(host._task), 5)
    assert host.close_reason == "workspace_stopped"
    assert session_hosts.get("chat") is None


async def test_an_unconfirmed_run_end_closes_the_host(world):
    async def break_connection(result):
        await result.js("x = 1")
        result.connection.healthy = False

    await run(world, plan=break_connection)

    assert session_hosts.get("chat") is None
    assert world.processes[0].close_count == 1
    assert not rows(world)


async def test_a_dead_mcp_server_is_replaced_on_the_next_run(world, monkeypatch):
    await run(world, plan=lambda r: r.js("x = 1"))
    old = host_of()

    async def dead(_wait_seconds: float = 5.0) -> bool:
        return False

    monkeypatch.setattr(old.connection, "check_alive", dead)
    second = await run(world, turn="turn-2", plan=lambda r: r.js("x"))

    assert old.close_reason == "unhealthy"
    assert second.value == "undefined"
    assert host_of() is not old


async def test_a_lease_status_the_runner_refuses_makes_the_host_unhealthy(world):
    await run(world, plan=lambda r: r.js("x = 1"))
    old = host_of()

    world.runner.fail_next("lease_status", "unknown lease")

    assert await old.healthy() is False
    assert await old.healthy() is True


async def test_a_run_waits_for_a_runner_that_restarts_and_keeps_the_host(
    world, monkeypatch
):
    await run(world, plan=lambda r: r.js("x = 1"))
    old, ask = host_of(), world.accessor.desktop_action
    monkeypatch.setattr(session_host, "PING_SECONDS", 0.05)

    async def back_after_a_moment(action, *args):
        if action == "lease_status":
            await asyncio.sleep(0.1)
        return await ask(action, *args)

    monkeypatch.setattr(world.accessor, "desktop_action", back_after_a_moment)
    second = await run(world, turn="turn-2", plan=lambda r: r.js("x"))

    assert second.value == "1"
    assert host_of() is old


async def test_a_start_without_the_runner_outlasts_the_hosts_probe(world, monkeypatch):
    await run(world, plan=lambda r: r.js("x = 1"))
    old, ask, clock = host_of(), world.accessor.desktop_action, time.monotonic
    monkeypatch.setattr(desktop_leases, "PROBE_SECONDS", 0.01)
    back = clock() + 0.1

    async def once_back(*args):
        await asyncio.sleep(back - clock())
        return await ask(*args)

    monkeypatch.setattr(world.accessor, "desktop_action", once_back)
    assert (await run(world, turn="turn-2", plan=lambda r: r.js("x"))).value == "1"
    assert host_of() is old


def restart_runner(world, monkeypatch) -> None:
    """Take the runner away; whoever asks about the lease waits until it is back."""
    session = host_of().connection._session
    assert session is not None
    runner = SimpleNamespace(away=True)
    ask, call = world.accessor.desktop_action, session.call_tool

    async def back_after_a_moment(action, *args):
        if action == "lease_status" and runner.away:
            await asyncio.sleep(0.05)
            runner.away = False
        return await ask(action, *args)

    async def call_there(*args, **kwargs):
        if runner.away:
            raise TimeoutError("the restart takes longer than the server may")
        return await call(*args, **kwargs)

    monkeypatch.setattr(world.accessor, "desktop_action", back_after_a_moment)
    monkeypatch.setattr(session, "call_tool", call_there)


@pytest.mark.parametrize("ending", ["Stop", "DesktopStop", "Interrupt"])
async def test_a_turn_that_ends_while_the_runner_restarts_keeps_the_host(
    world, monkeypatch, ending
):
    """Without the runner nobody can tell the server that the turn is over."""
    await run(world, plan=lambda r: r.js("x = 1"))
    old, [process] = host_of(), world.processes

    async def end(result):
        restart_runner(world, monkeypatch)
        if ending == "Interrupt":
            with pytest.raises(ToolError, match="timed out"):
                await result.js("x")
            return await result.js("x")
        if ending == "DesktopStop":
            assert (await result.desktop("stop"))["own_claim"] is False
            return await result.js("x")
        return "1"

    second = await run(world, turn="turn-2", plan=end)
    third = await run(world, turn="turn-3", plan=lambda r: r.js("x"))
    assert (second.value, third.value) == ("1", "1")
    assert host_of() is old
    told = [reason for turn, reason in process.turn_events() if turn == "turn-2"]
    assert told == list(dict.fromkeys([ending, "Stop"]))


async def test_a_runner_that_stays_away_does_not_hold_a_run(world, monkeypatch):
    await run(world, plan=lambda r: r.js("x = 1"))
    monkeypatch.setattr(desktop_leases, "PROBE_SECONDS", 0.01)

    async def silent(*_args):
        await asyncio.Event().wait()

    with monkeypatch.context() as away:
        away.setattr(world.accessor, "desktop_action", silent)
        assert await host_of().healthy() is False


async def test_only_the_attached_run_binds_the_host(world):
    attached, proceed = asyncio.Event(), asyncio.Event()

    async def hold(result):
        await result.js("x = 1")
        attached.set()
        await proceed.wait()

    running = run(world, plan=hold)
    await attached.wait()
    host = host_of()
    stranger = HostAttachment(host, None)
    request = HostRequest(
        session_id="chat",
        workspace_id=str(world.workspace),
        connection=host.connection,
        fingerprint=host.fingerprint,
        accessor=world.accessor,
        open_connection=lambda _connection: asyncio.sleep(0),
        run_context={},
        recording_owner="turn-x",
        task=None,
    )

    with pytest.raises(RuntimeError, match="Only the attached run"):
        host.bind(stranger, request)
    assert host.try_attach(None) is None
    proceed.set()
    await running


async def test_a_closed_host_is_forgotten_by_the_registry(world):
    await run(world, plan=lambda r: r.js("x = 1"))
    host = host_of()
    await host.aclose("test")

    session_hosts._hosts["chat"] = host

    assert session_hosts.get("chat") is None
    assert "chat" not in session_hosts._hosts


async def test_a_lease_reported_for_another_runner_epoch_is_unhealthy(world):
    await run(world, plan=lambda r: r.js("x = 1"))
    host = host_of()
    assert await host.healthy() is True

    # Even a live lease row of the restarted runner is not the reserved lease.
    world.runner.epoch = "restarted"
    world.runner.leases[lease_of(host)].epoch = "restarted"

    assert await host.healthy() is False


async def test_closes_from_other_threads_run_on_the_hosts_loop(world, monkeypatch):
    await run(world, plan=lambda r: r.js("x = 1"))
    host = host_of()
    loop_thread = threading.get_ident()
    seen: list[int] = []
    request_close = host.request_close

    def recording(reason: str) -> None:
        seen.append(threading.get_ident())
        request_close(reason)

    monkeypatch.setattr(host, "request_close", recording)

    await asyncio.to_thread(host.request_close_threadsafe, "runner_restarted")
    host.request_close_threadsafe("again")
    assert host._task is not None
    await asyncio.wait_for(asyncio.shield(host._task), 5)

    assert seen == [loop_thread, loop_thread]
    assert host.close_reason == "runner_restarted"


async def test_a_failed_desktop_release_is_logged_without_text(world, monkeypatch):
    await run(world, plan=lambda r: r.js("x = 1"))
    host = host_of()

    async def refuse() -> None:
        raise RunnerAccessorError(f"runner quoted {SECRET}")

    monkeypatch.setattr(host.desktop, "aclose", refuse)
    with rendered_logs() as logs:
        await host._release_desktop()
    monkeypatch.undo()

    logs.assert_secret_safe(
        "computer_use_host_release_failed", error="RunnerAccessorError"
    )
