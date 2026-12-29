"""Tests for releasing the Claude CLI process and lease when a run ends."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from claude_agent_sdk import ClaudeSDKClient
from typing_extensions import override

from apps.harness.computer_use.desktop_leases import DesktopLease
from apps.harness.engines.claude import teardown
from apps.harness.engines.claude.engine import ClaudeEngine
from apps.harness.engines.claude.transport import ClaudeWorkspaceTransport
from apps.harness.engines.shared import tasks
from apps.harness.tools import default_tool_registry
from tests.apps.harness.support.fakes import FakeAccessor
from tests.support.rendered_logs import SECRET, rendered_logs


class Client(ClaudeSDKClient):
    def __init__(self, log: list[str], error: BaseException | None = None) -> None:
        super().__init__()
        self.log = log
        self.error = error

    @override
    async def disconnect(self) -> None:
        self.log.append("disconnect")
        if self.error is not None:
            raise self.error

    @override
    async def interrupt(self) -> None:
        self.log.append("interrupt")


class Transport(ClaudeWorkspaceTransport):
    def __init__(self, log: list[str], error: Exception | None = None) -> None:
        super().__init__(FakeAccessor(), ["claude"], cwd="/workspace", env={})
        self.log = log
        self.error = error

    @override
    async def close(self) -> None:
        self.log.append("transport closed")
        if self.error is not None:
            raise self.error


class Lease(DesktopLease):
    def __init__(self, log: list[str], *errors: BaseException) -> None:
        super().__init__(FakeAccessor(), kind="agent")
        self.log = log
        self.errors = list(errors)

    @override
    async def aclose(self) -> None:
        self.log.append("lease closed")
        if self.errors:
            raise self.errors.pop(0)


def _engine(log: list[str], monkeypatch) -> ClaudeEngine:
    """An engine that takes the first answer to a release for the last."""
    monkeypatch.setattr(tasks, "PATIENCE_SECONDS", 0)
    engine = ClaudeEngine(tools=default_tool_registry(), accessor=FakeAccessor())

    async def notify(lease: DesktopLease, phase: str) -> None:
        log.append(f"owner {phase}")

    monkeypatch.setattr(engine, "_notify_owner", notify)
    return engine


async def test_a_clean_exit_disconnects_and_releases(monkeypatch) -> None:
    log: list[str] = []
    engine = _engine(log, monkeypatch)
    error = await engine._close_run_process(
        Client(log), Transport(log), Lease(log), None
    )
    assert error is None
    assert log == ["disconnect", "lease closed", "owner released"]


@pytest.mark.parametrize("failure", [TimeoutError(), RuntimeError("pipe broken")])
async def test_a_failed_disconnect_closes_the_transport(monkeypatch, failure) -> None:
    log: list[str] = []
    engine = _engine(log, monkeypatch)
    error = await engine._close_run_process(
        Client(log, failure), Transport(log), None, None
    )
    assert error is failure
    assert log == ["disconnect", "transport closed"]
    transport_error = OSError("already gone")
    error = await engine._close_run_process(
        Client(log, failure), Transport(log, transport_error), None, None
    )
    assert error is transport_error
    assert await engine._close_run_process(Client(log, failure), None, None, None) is (
        failure
    )


async def test_a_cancelled_disconnect_still_closes_the_transport(monkeypatch) -> None:
    log: list[str] = []
    engine = _engine(log, monkeypatch)
    with pytest.raises(asyncio.CancelledError):
        await engine._close_run_process(
            Client(log, asyncio.CancelledError()),
            Transport(log, OSError("x")),
            Lease(log),
            None,
        )
    assert log == [
        "disconnect",
        "transport closed",
        "lease closed",
        "owner released",
    ]


async def test_a_failed_release_announces_closing(monkeypatch) -> None:
    log: list[str] = []
    engine = _engine(log, monkeypatch)
    failure = RuntimeError("runner unreachable")
    error = await engine._close_run_process(None, None, Lease(log, failure), None)
    assert error is failure
    assert log == ["lease closed", "owner closing"]


async def test_a_release_confirmed_late_is_no_failure(monkeypatch) -> None:
    log: list[str] = []
    engine = _engine(log, monkeypatch)
    monkeypatch.setattr(tasks, "PATIENCE_SECONDS", 5)
    monkeypatch.setattr(tasks, "RETRY_SECONDS", 0.01)
    lease = Lease(log, RuntimeError("Desktop lease closure unverified"))
    assert await engine._close_run_process(None, None, lease, None) is None
    assert log == ["lease closed", "lease closed", "owner released"]


async def test_a_cancelled_release_is_retried_once(monkeypatch) -> None:
    log: list[str] = []
    engine = _engine(log, monkeypatch)
    lease = Lease(log, asyncio.CancelledError())
    run_error = RuntimeError("run failed")
    assert await engine._close_run_process(None, None, lease, run_error) is None
    assert log == ["lease closed", "lease closed", "owner released"]
    log.clear()
    retry_failure = RuntimeError("still unreachable")
    lease = Lease(log, asyncio.CancelledError(), retry_failure)
    assert await engine._close_run_process(None, None, lease, run_error) is (
        retry_failure
    )


async def test_cleanup_failures_are_logged_without_their_text(monkeypatch) -> None:
    log: list[str] = []
    engine = _engine(log, monkeypatch)

    async def notify(lease: DesktopLease, phase: str) -> None:
        raise RuntimeError(f"owner notice for {phase} quoted {SECRET}")

    with rendered_logs() as logs:
        await engine._close_run_process(
            Client(log, RuntimeError(f"pipe broken: {SECRET}")),
            Transport(log, RuntimeError(f"transport: {SECRET}")),
            None,
            None,
        )
        with pytest.raises(asyncio.CancelledError):
            await engine._close_run_process(
                Client(log, asyncio.CancelledError()),
                Transport(log, RuntimeError(f"transport: {SECRET}")),
                None,
                None,
            )
        monkeypatch.setattr(engine, "_notify_owner", notify)
        await engine._close_run_process(
            None, None, Lease(log, RuntimeError(f"lease: {SECRET}")), None
        )
        await engine._close_run_process(
            None,
            None,
            Lease(log, asyncio.CancelledError(), RuntimeError(f"retry: {SECRET}")),
            RuntimeError("run failed"),
        )

    logs.assert_secret_safe("claude_client_disconnect_failed")
    assert len(logs.events("claude_transport_close_failed")) == 2
    logs.assert_secret_safe("claude_transport_close_failed")
    assert len(logs.events("claude_agent_lease_close_failed")) == 2
    logs.assert_secret_safe("claude_agent_lease_close_failed")
    logs.assert_secret_safe("claude_agent_lease_notify_failed")


async def test_a_cancelled_release_without_a_run_error_propagates(
    monkeypatch,
) -> None:
    log: list[str] = []
    engine = _engine(log, monkeypatch)
    with pytest.raises(asyncio.CancelledError):
        await engine._close_run_process(
            None, None, Lease(log, asyncio.CancelledError()), None
        )
    assert log == ["lease closed", "lease closed", "owner released"]


async def test_bounded_steps_never_run_past_their_deadline() -> None:
    loop = asyncio.get_running_loop()
    ran: list[str] = []

    async def step(name: str, delay: float = 0.0) -> None:
        await asyncio.sleep(delay)
        ran.append(name)

    late = step("late")
    await ClaudeEngine._bounded(late, loop.time() + 1, reserve=2)
    assert ran == []

    async def failing() -> None:
        raise RuntimeError("step failed")

    await ClaudeEngine._bounded(failing(), loop.time() + 1)
    await ClaudeEngine._bounded(step("slow", 5), loop.time() + 0.05)
    await ClaudeEngine._bounded(step("quick"), loop.time() + 1)
    assert ran == ["quick"]


async def test_cancel_cleanup_interrupts_and_announces_the_abort(monkeypatch) -> None:
    log: list[str] = []
    engine = _engine(log, monkeypatch)
    events: list[dict[str, Any]] = []

    async def send(event: dict[str, Any]) -> None:
        events.append(event)

    monkeypatch.setattr(engine, "_send", send)
    await engine._shield_cancelled_cleanup(Client(log))
    assert log == ["interrupt"]
    assert {"type": "aborted", "reason": "cancelled"} in events


async def test_cancel_cleanup_is_bounded_even_if_a_step_hangs(monkeypatch) -> None:
    monkeypatch.setattr(teardown, "CANCEL_CLEANUP_TIMEOUT_S", 0.2)
    log: list[str] = []
    engine = _engine(log, monkeypatch)

    class Hanging(Client):
        @override
        async def interrupt(self) -> None:
            await asyncio.sleep(30)

    loop = asyncio.get_running_loop()
    started = loop.time()
    await engine._shield_cancelled_cleanup(Hanging(log))
    assert loop.time() - started < 2
