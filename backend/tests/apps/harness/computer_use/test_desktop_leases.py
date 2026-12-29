"""Managed desktop ownership and cancellation fences."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock

import pytest
from django.db import OperationalError
from typing_extensions import override

from apps.harness.access.base import RunnerAccessorError
from apps.harness.computer_use import desktop_leases
from apps.harness.computer_use.desktop_leases import DesktopLease
from apps.harness.mcp_client.connection import McpServerConnection
from tests.apps.harness.computer_use.desktop_fixtures import PLUGIN_ID, SERVER_ID
from tests.apps.harness.support.fakes import FakeAccessor

Reply = dict[str, Any]
Handler = Callable[[str, dict[str, Any]], Awaitable[Reply]]


class Accessor(FakeAccessor):
    """Records lease RPCs; a test may route them through its own ``handler``."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.handler: Handler | None = None

    @override
    async def desktop_action(
        self,
        action: str,
        args: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Reply:
        if self.handler is not None:
            return await self.handler(action, args or {})
        return await self.answer(action, args or {})

    async def answer(self, action: str, args: dict[str, Any]) -> Reply:
        self.calls.append((action, args))
        return {
            "ok": True,
            "epoch": "epoch",
            "display": ":1",
            "xauthority": "/root/.Xauthority",
            "lease_state": {
                "reserve": "reserved",
                "hold": "held",
                "renew": "held",
                "release": "released",
            }.get(action),
        }


async def test_reserve_idle_and_fresh_ownership():
    accessor = Accessor()
    lease = DesktopLease(accessor, kind="mcp")
    other = DesktopLease(accessor, kind="mcp")
    assert lease.owner_id != other.owner_id
    assert lease.lease_id != other.lease_id
    await lease.reserve()
    assert [a for a, _ in accessor.calls] == ["binding", "reserve"]
    assert lease._renew_task is not None
    await lease.hold()
    await lease.hold()
    await lease.aclose()
    assert [a for a, _ in accessor.calls] == ["binding", "reserve", "hold", "release"]
    with pytest.raises(RuntimeError):
        await lease.reserve()


async def test_cancelled_reserve_compensated():
    accessor = Accessor()
    original = accessor.answer

    async def action(name, args):
        result = await original(name, args)
        if name == "reserve":
            raise asyncio.CancelledError()
        return result

    accessor.handler = action
    lease = DesktopLease(accessor, kind="mcp")
    with pytest.raises(asyncio.CancelledError):
        await lease.reserve()
    assert [a for a, _ in accessor.calls] == ["binding", "reserve", "release"]


class Renewals:
    """A reserved lease whose renewals a test answers, on a fast clock."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, ttl: float) -> None:
        monkeypatch.setattr(desktop_leases, "RENEW_SECONDS", 0.02)
        monkeypatch.setattr(desktop_leases, "RETRY_SECONDS", 0.005)
        self.accessor = Accessor()
        self.accessor.handler = self._handle
        self.ttl = ttl
        #: Answers of the next renewals; afterwards they succeed.
        self.renewals: list[Reply | Exception] = []
        self.status: Reply | Exception = {"ok": True, "epoch": "epoch"}
        self.renewed = asyncio.Condition()
        self.succeeded = 0
        self.lost = asyncio.Event()
        self.lease = DesktopLease(self.accessor, kind="mcp", on_failure=self.lost.set)

    async def _handle(self, name: str, args: dict[str, Any]) -> Reply:
        answer: Reply | Exception = await self.accessor.answer(name, args)
        if name == "binding":
            answer = {**answer, "lease_ttl_seconds": self.ttl}
        elif name == "renew" and self.renewals:
            answer = self.renewals.pop(0)
        elif name == "renew":
            async with self.renewed:
                self.succeeded += 1
                self.renewed.notify_all()
        elif name == "lease_status":
            answer = self.status
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def succeed(self, times: int) -> None:
        async with asyncio.timeout(2), self.renewed:
            await self.renewed.wait_for(lambda: self.succeeded >= times)


@pytest.mark.parametrize(
    "failure",
    [
        RunnerAccessorError("the runner is offline"),
        TimeoutError("no answer"),
        OperationalError("the database is away"),
        {"ok": False},
    ],
)
async def test_failed_renewals_are_repeated_and_end_nothing(monkeypatch, failure):
    one = Renewals(monkeypatch, ttl=60)
    one.renewals = [failure, failure, failure]
    # A refusal alone does not say that the lease ended.
    one.status = {"ok": True, "epoch": "epoch", "lease_live": True}
    await one.lease.reserve()
    await one.succeed(2)
    assert one.lease.healthy
    assert not one.lost.is_set()
    one.lease.check_health()
    await one.lease.aclose()


@pytest.mark.parametrize(
    ("renewal", "status"),
    [
        ({"ok": True, "epoch": "epoch", "lease_state": "expired"}, {}),
        ({"ok": True, "epoch": "other", "lease_state": "held"}, {}),
        (RunnerAccessorError("Desktop lease ended"), {"lease_live": False}),
        ({"ok": False}, {"lease_live": True, "epoch": "other"}),
    ],
)
async def test_a_lease_that_ended_at_the_runner_is_lost_at_once(
    monkeypatch, renewal, status
):
    one = Renewals(monkeypatch, ttl=60)
    one.renewals = [renewal]
    one.status = {"ok": True, "epoch": "epoch", **status}
    await one.lease.reserve()
    await asyncio.wait_for(one.lost.wait(), 1)
    assert one.succeeded == 0
    assert not one.lease.healthy
    with pytest.raises(RuntimeError):
        await one.lease.hold()
    await one.lease.aclose()


async def test_a_lease_that_cannot_be_renewed_is_lost_when_it_expires(monkeypatch):
    one = Renewals(monkeypatch, ttl=0.2)
    one.renewals = [TimeoutError("no answer")] * 1000
    loop = asyncio.get_running_loop()
    began = loop.time()
    await one.lease.reserve()
    await asyncio.wait_for(one.lost.wait(), 2)
    assert loop.time() - began >= 0.19
    assert not one.lease.healthy
    await one.lease.aclose()


async def test_a_renewal_that_hangs_does_not_outlast_the_lease(monkeypatch):
    """Whoever holds a lease never relies on it after the runner dropped it."""
    one = Renewals(monkeypatch, ttl=0.1)
    answer = one.accessor.handler
    assert answer is not None

    async def hang(name: str, args: dict[str, Any]) -> Reply:
        if name == "renew":
            await asyncio.Event().wait()
        return await answer(name, args)

    one.accessor.handler = hang
    await one.lease.reserve()
    await asyncio.wait_for(one.lost.wait(), 1)
    await one.lease.aclose()


async def test_first_tool_holds_after_lock_and_rechecks_closed():
    accessor = Accessor()
    lease = DesktopLease(accessor, kind="mcp")
    await lease.reserve()
    conn = McpServerConnection(
        plugin_id=PLUGIN_ID,
        plugin_slug="p",
        plugin_name="P",
        server_id=SERVER_ID,
        server_slug="s",
        server_name="S",
        transport="stdio",
        command=["cmd"],
        cwd="/workspace",
        desktop_lease=lease,
        desktop_activation="first_tool",
    )
    import anyio
    from mcp.types import CallToolResult, TextContent

    conn._lock = anyio.Lock()
    conn._session = AsyncMock()
    conn._session.call_tool.return_value = CallToolResult(
        content=[TextContent(type="text", text="ok")]
    )
    await conn.call_tool("tool", {})
    assert [a for a, _ in accessor.calls] == ["binding", "reserve", "hold"]
    conn._closed = True
    with pytest.raises(Exception, match="not connected"):
        await conn.call_tool("tool", {})
    await lease.aclose()


@pytest.mark.parametrize("activation", ["server_start", "first_tool"])
async def test_managed_spawn_reserved_and_bound(activation, monkeypatch):
    from contextlib import asynccontextmanager

    accessor = Accessor()
    lease = DesktopLease(accessor, kind="mcp")
    conn = McpServerConnection(
        plugin_id=PLUGIN_ID,
        plugin_slug="p",
        plugin_name="P",
        server_id=SERVER_ID,
        server_slug="s",
        server_name="S",
        transport="stdio",
        command=["cmd"],
        cwd="/workspace",
        desktop_lease=lease,
        desktop_activation=activation,
    )

    @asynccontextmanager
    async def transport(accessor, launch, **kwargs):
        assert launch.owner == lease.owner
        assert launch.env["DISPLAY"] == ":1"
        actions = [a for a, _ in accessor.calls]
        assert actions[:2] == ["binding", "reserve"]
        assert ("hold" in actions) == (activation == "server_start")
        yield None, None

    monkeypatch.setattr(
        "apps.harness.mcp_client.transports.workspace_stdio_client", transport
    )
    conn._open_session = AsyncMock()
    conn._discover = AsyncMock()
    await conn.open(accessor)
    await conn.aclose()
    assert accessor.calls[-1][0] == "release"


@pytest.mark.parametrize("release_fails", [False, True])
async def test_close_fences_gated_reserve_and_leaves_no_tasks(release_fails):
    accessor = Accessor()
    entered, resume = asyncio.Event(), asyncio.Event()
    original = accessor.answer

    async def action(name, args):
        result = await original(name, args)
        if name == "reserve":
            entered.set()
            await resume.wait()
        if name == "release" and release_fails:
            raise RuntimeError("runner offline")
        return result

    accessor.handler = action
    lease = DesktopLease(accessor, kind="mcp")
    reserve = asyncio.create_task(lease.reserve())
    await entered.wait()
    close = asyncio.create_task(lease.aclose())
    await asyncio.sleep(0)
    assert lease.closed
    resume.set()
    results = await asyncio.gather(reserve, close, return_exceptions=True)
    assert isinstance(results[0], RuntimeError)
    assert isinstance(results[1], RuntimeError) == release_fails
    assert lease._renew_task is None
    assert lease._close_task is not None
    assert lease._close_task.done()
    assert "hold" not in [a for a, _ in accessor.calls]


async def test_concurrent_close_joins_unknown_then_retries():
    accessor = Accessor()
    entered, resume = asyncio.Event(), asyncio.Event()
    original = accessor.answer
    releases = 0

    async def action(name, args):
        nonlocal releases
        result = await original(name, args)
        if name == "release":
            releases += 1
            if releases == 1:
                entered.set()
                await resume.wait()
                result["lease_state"] = "closing"
        return result

    accessor.handler = action
    lease = DesktopLease(accessor, kind="mcp")
    await lease.reserve()
    renewal = lease._renew_task
    assert renewal is not None
    first = asyncio.create_task(lease.aclose())
    await entered.wait()
    second = asyncio.create_task(lease.aclose())
    await asyncio.sleep(0)
    resume.set()
    results = await asyncio.gather(first, second, return_exceptions=True)
    assert all(isinstance(result, RuntimeError) for result in results)
    assert releases == 1
    assert renewal.done()
    assert lease._renew_task is None
    await lease.aclose()
    await lease.aclose()
    assert releases == 2
    assert not lease.attempted


@pytest.mark.parametrize("operation", ["reserve", "hold"])
async def test_cancelled_attempt_release_failure_preserves_cancellation(operation):
    accessor = Accessor()
    entered = asyncio.Event()
    original = accessor.answer

    async def action(name, args):
        result = await original(name, args)
        if name == operation:
            entered.set()
            await asyncio.Event().wait()
        if name == "release":
            raise RuntimeError("offline")
        return result

    accessor.handler = action
    lease = DesktopLease(accessor, kind="mcp")
    if operation == "hold":
        await lease.reserve()
    attempt = asyncio.create_task(getattr(lease, operation)())
    await entered.wait()
    attempt.cancel()
    with pytest.raises(asyncio.CancelledError):
        await attempt
    if operation == "hold":
        with pytest.raises(RuntimeError, match="offline"):
            await lease.aclose()
    assert lease._renew_task is None
    assert lease._close_task is not None
    assert lease._close_task.done()
    assert accessor.calls[-1][0] == "release"


async def test_hold_rejection_signals_owner_without_sdk_teardown():
    accessor = Accessor()
    original = accessor.answer
    interrupted = []

    async def action(name, args):
        if name == "hold":
            return {"ok": False}
        return await original(name, args)

    accessor.handler = action
    lease = DesktopLease(
        accessor, kind="mcp", on_failure=lambda: interrupted.append(True)
    )
    await lease.reserve()
    conn = McpServerConnection(
        plugin_id=PLUGIN_ID,
        plugin_slug="p",
        plugin_name="P",
        server_id=SERVER_ID,
        server_slug="s",
        server_name="S",
        transport="stdio",
        command=["cmd"],
        cwd="/workspace",
        desktop_lease=lease,
        desktop_activation="first_tool",
    )
    conn._session = AsyncMock()
    conn._stack = AsyncMock()
    with pytest.raises(Exception, match="failed"):
        await conn.call_tool("tool", {})
    assert interrupted == [True]
    assert not lease.healthy
    conn._stack.aclose.assert_not_awaited()
    conn._session.call_tool.assert_not_awaited()
    await conn.aclose()


@pytest.mark.parametrize("ending", [TimeoutError, asyncio.CancelledError])
async def test_a_hold_nobody_answers_ends_neither_the_lease_nor_the_run(
    ending: type[BaseException],
):
    """The request's own time is up, or the user stops the run that waits."""
    accessor = Accessor()
    interrupted = asyncio.Event()

    async def away(name: str, args: dict[str, Any]) -> Reply:
        accessor.calls.append((name, args))
        raise ending("the runner restarts for an update")

    lease = DesktopLease(accessor, kind="mcp", on_failure=interrupted.set)
    await lease.reserve()
    accessor.handler = away
    with pytest.raises(ending, match="restarts"):
        await lease.hold()
    assert (lease.healthy, lease.held, interrupted.is_set()) == (True, False, False)

    accessor.handler = None
    await lease.hold()
    assert lease.held
    revisions = [a["activation_revision"] for n, a in accessor.calls if n == "hold"]
    assert revisions == [1, 2]
    await lease.aclose()
