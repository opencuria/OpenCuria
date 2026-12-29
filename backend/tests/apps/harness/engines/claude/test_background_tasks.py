"""Tests for the gate that holds the Claude CLI's input open for background tasks."""

from __future__ import annotations

import asyncio

from structlog.testing import capture_logs

from apps.harness.engines.claude.background_tasks import (
    DEFAULT_BACKGROUND_TASK_WAIT_SECONDS,
    BackgroundTaskGate,
    background_task_wait_seconds,
)


class _Cli:
    """Records what the gate does to the CLI and the input."""

    def __init__(
        self, *, failing: frozenset[str] = frozenset(), expected_stops: int = 1
    ) -> None:
        self.failing = failing
        self.expected_stops = expected_stops
        self.stopped: list[str] = []
        self.all_stopped = asyncio.Event()
        self.releases = 0
        self.order: list[str] = []

    async def stop_task(self, task_id: str) -> None:
        self.order.append(f"stop:{task_id}")
        if task_id in self.failing:
            raise RuntimeError("unknown task")
        self.stopped.append(task_id)
        if len(self.stopped) >= self.expected_stops:
            self.all_stopped.set()

    def release(self) -> None:
        self.order.append("release")
        self.releases += 1


def _gate(
    cli: _Cli, *, wait_seconds: float = 3600.0, grace: float = 3600.0
) -> BackgroundTaskGate:
    return BackgroundTaskGate(
        wait_seconds=wait_seconds,
        stop_task=cli.stop_task,
        on_release=cli.release,
        stop_grace_seconds=grace,
    )


def test_a_result_with_nothing_in_flight_releases_at_once() -> None:
    cli = _Cli()
    gate = _gate(cli)
    gate.turn_ended()
    gate.turn_ended()
    gate.release()
    assert gate.released
    assert cli.releases == 1


async def test_a_background_task_holds_the_input_until_the_next_result() -> None:
    cli = _Cli()
    gate = _gate(cli)
    gate.task_started("shell")
    gate.turn_ended()
    gate.session_state("idle")
    assert not gate.released
    # The CLI's idle is stale until it took the task's notification.
    gate.task_settled("shell")
    assert not gate.released
    gate.session_state("running")
    gate.turn_ended()
    assert gate.released
    assert cli.releases == 1
    await gate.wait()
    gate.close()


async def test_a_fresh_idle_releases_once_no_task_is_left() -> None:
    cli = _Cli()
    gate = _gate(cli)
    gate.task_started("monitor")
    gate.task_started("agent")
    gate.turn_ended()
    gate.task_settled("monitor")
    gate.session_state("idle")
    assert not gate.released
    gate.task_settled("agent")
    gate.session_state("idle")
    assert gate.released
    gate.close()


def test_idle_before_the_first_result_does_not_release() -> None:
    cli = _Cli()
    gate = _gate(cli)
    gate.session_state("idle")
    gate.session_state("unknown")
    assert not gate.released
    gate.turn_ended()
    assert gate.released


def test_frames_without_a_task_id_are_ignored() -> None:
    gate = _gate(_Cli())
    gate.task_started("")
    gate.turn_ended()
    assert gate.released


async def test_the_wait_stops_remaining_tasks_before_the_input_ends() -> None:
    cli = _Cli(expected_stops=2)
    gate = _gate(cli, wait_seconds=0.01)
    gate.task_started("server")
    gate.task_started("watcher")
    with capture_logs() as logs:
        gate.turn_ended()
        await asyncio.wait_for(cli.all_stopped.wait(), timeout=5)
    assert cli.stopped == ["server", "watcher"]
    assert not gate.released
    assert any(log["event"] == "claude_background_task_wait_exceeded" for log in logs)
    # The CLI reports each stopped task and goes idle without a new turn.
    gate.task_settled("server")
    gate.task_settled("watcher")
    gate.session_state("idle")
    assert gate.released
    assert cli.order == ["stop:server", "stop:watcher", "release"]
    gate.close()


async def test_a_task_the_cli_cannot_stop_ends_the_wait_after_the_grace() -> None:
    cli = _Cli(failing=frozenset({"ghost"}))
    gate = _gate(cli, wait_seconds=0.01, grace=0.01)
    gate.task_started("ghost")
    with capture_logs() as logs:
        gate.turn_ended()
        await asyncio.wait_for(gate.wait(), timeout=5)
    assert cli.order == ["stop:ghost", "release"]
    events = [log["event"] for log in logs]
    assert "claude_background_task_stop_failed" in events
    assert "claude_background_tasks_unsettled" in events


async def test_a_turn_under_way_after_the_stop_is_never_cut_off() -> None:
    cli = _Cli()
    gate = _gate(cli, wait_seconds=0.01, grace=0.05)
    gate.task_started("agent")
    gate.turn_ended()
    await asyncio.wait_for(cli.all_stopped.wait(), timeout=5)
    # The stopped task woke the agent: the stop is not cancelled midway and the
    # grace does not close the input under the running turn.
    gate.session_state("running")
    await asyncio.sleep(0.1)
    assert not gate.released
    gate.task_settled("agent")
    gate.turn_ended()
    assert gate.released


async def test_a_turn_resets_the_wait_and_a_result_starts_it_again() -> None:
    cli = _Cli()
    gate = _gate(cli, wait_seconds=0.05)
    gate.task_started("shell")
    gate.session_state("idle")
    gate.session_state("requires_action")
    await asyncio.sleep(0.1)
    assert cli.stopped == []
    gate.turn_ended()
    await asyncio.wait_for(cli.all_stopped.wait(), timeout=5)
    assert cli.stopped == ["shell"]
    gate.close()


async def test_closing_the_gate_cancels_its_wait() -> None:
    cli = _Cli()
    gate = _gate(cli, wait_seconds=0.01)
    gate.task_started("shell")
    gate.turn_ended()
    gate.close()
    await asyncio.sleep(0.05)
    assert cli.stopped == []
    assert not gate.released


def test_the_wait_comes_from_the_settings(settings) -> None:
    settings.CLAUDE_BACKGROUND_TASK_WAIT_SECONDS = 42
    assert background_task_wait_seconds() == 42.0
    del settings.CLAUDE_BACKGROUND_TASK_WAIT_SECONDS
    assert background_task_wait_seconds() == DEFAULT_BACKGROUND_TASK_WAIT_SECONDS


async def test_closing_the_gate_while_it_stops_tasks_cancels_the_stop() -> None:
    stop_called = asyncio.Event()
    never = asyncio.Event()

    async def hanging_stop(task_id: str) -> None:
        stop_called.set()
        await never.wait()

    gate = BackgroundTaskGate(
        wait_seconds=0.01, stop_task=hanging_stop, on_release=lambda: None
    )
    gate.task_started("shell")
    with capture_logs() as logs:
        gate.turn_ended()
        await asyncio.wait_for(stop_called.wait(), timeout=5)
        gate.close()
        await asyncio.sleep(0.01)
    assert not gate.released
    assert "claude_background_task_stop_failed" not in [log["event"] for log in logs]
