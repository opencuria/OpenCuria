"""The supervisor receives health only after successful recovery progress."""

import asyncio
import signal
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from django.core.management.base import CommandError

from apps.runners.management.commands import recover_lifecycle
from common.realtime import SOCKETIO_REDIS_CHANNEL

#: The Redis of the API server's Socket.IO server in these tests.
SOCKETIO_REDIS = "redis://events:6379/2"


@pytest.fixture
def broker_factory(monkeypatch, settings):
    settings.SOCKETIO_REDIS_URL = SOCKETIO_REDIS
    # The settings name the Redis, never the process environment.
    monkeypatch.setenv("REDIS_URL", "redis://environment:6379/0")
    factory = MagicMock()
    monkeypatch.setattr(recover_lifecycle, "Redis", factory)
    return factory


@pytest.fixture
def broker(broker_factory):
    client = AsyncMock()
    broker_factory.from_url.return_value.__aenter__.return_value = client
    return client


@pytest.mark.asyncio
async def test_worker_publishes_on_the_socketio_channel_of_the_api_server(
    monkeypatch, broker_factory, broker
):
    manager = Mock()
    monkeypatch.setattr(recover_lifecycle.socketio, "AsyncRedisManager", manager)
    service = Mock(tick=AsyncMock())
    monkeypatch.setattr(recover_lifecycle, "RecoveryService", lambda: service)
    monkeypatch.setattr(recover_lifecycle, "close_old_connections", Mock())
    monkeypatch.setattr(
        recover_lifecycle, "_pause", AsyncMock(side_effect=asyncio.CancelledError)
    )
    monkeypatch.setattr(recover_lifecycle, "notify_systemd", Mock())

    with pytest.raises(asyncio.CancelledError):
        await recover_lifecycle.Command().run()

    manager.assert_called_once_with(
        SOCKETIO_REDIS, channel=SOCKETIO_REDIS_CHANNEL, write_only=True
    )
    assert broker_factory.from_url.call_args.args == (SOCKETIO_REDIS,)
    service.tick.assert_awaited_once_with(manager.return_value)


@pytest.mark.asyncio
async def test_worker_refuses_to_run_without_the_socketio_redis(
    monkeypatch, broker_factory, settings
):
    settings.SOCKETIO_REDIS_URL = None
    service = Mock(tick=AsyncMock())
    monkeypatch.setattr(recover_lifecycle, "RecoveryService", lambda: service)
    monkeypatch.setattr(
        recover_lifecycle, "_pause", AsyncMock(side_effect=asyncio.CancelledError)
    )

    with pytest.raises(CommandError, match="SOCKETIO_REDIS_URL"):
        await recover_lifecycle.Command().run()

    broker_factory.from_url.assert_not_called()
    service.tick.assert_not_awaited()


@pytest.mark.asyncio
async def test_worker_readiness_watchdog_and_recovery_after_failed_tick(
    monkeypatch, broker
):
    service = Mock(tick=AsyncMock(side_effect=[RuntimeError("db busy"), None, None]))
    monkeypatch.setattr(recover_lifecycle, "RecoveryService", lambda: service)
    monkeypatch.setattr(recover_lifecycle, "close_old_connections", Mock())
    pause = AsyncMock(side_effect=[None, None, asyncio.CancelledError])
    monkeypatch.setattr(recover_lifecycle, "_pause", pause)
    notify = Mock()
    monkeypatch.setattr(recover_lifecycle, "notify_systemd", notify)
    with pytest.raises(asyncio.CancelledError):
        await recover_lifecycle.Command().run()
    notifications = [call.args[0] for call in notify.call_args_list]
    assert notifications[0].startswith("STATUS=")
    assert "WATCHDOG=1" not in notifications[0]
    assert "READY=1" in notifications[1]
    assert "WATCHDOG=1" in notifications[1]
    assert "WATCHDOG=1" in notifications[2]
    assert "READY=1" not in notifications[2]
    assert [call.args[1] for call in pause.call_args_list] == [4, 2, 2]
    assert service.tick.await_count == 3
    assert broker.ping.await_count == 3


@pytest.mark.asyncio
async def test_failing_worker_never_reports_ready_or_renews_watchdog(
    monkeypatch, broker
):
    service = Mock(tick=AsyncMock(side_effect=RuntimeError("db busy")))
    monkeypatch.setattr(recover_lifecycle, "RecoveryService", lambda: service)
    monkeypatch.setattr(recover_lifecycle, "close_old_connections", Mock())
    pause = AsyncMock(side_effect=[None, asyncio.CancelledError])
    monkeypatch.setattr(recover_lifecycle, "_pause", pause)
    notify = Mock()
    monkeypatch.setattr(recover_lifecycle, "notify_systemd", notify)
    with pytest.raises(asyncio.CancelledError):
        await recover_lifecycle.Command().run()
    assert all(
        "READY=1" not in call.args[0] and "WATCHDOG=1" not in call.args[0]
        for call in notify.call_args_list
    )
    assert [call.args[1] for call in pause.call_args_list] == [4, 8]


@pytest.mark.asyncio
async def test_redis_outage_does_not_report_healthy_or_mutate_commands(
    monkeypatch, broker
):
    broker.ping.side_effect = ConnectionError("broker unavailable")
    service = Mock(tick=AsyncMock())
    monkeypatch.setattr(recover_lifecycle, "RecoveryService", lambda: service)
    monkeypatch.setattr(
        recover_lifecycle, "_pause", AsyncMock(side_effect=asyncio.CancelledError)
    )
    notify = Mock()
    monkeypatch.setattr(recover_lifecycle, "notify_systemd", notify)
    with pytest.raises(asyncio.CancelledError):
        await recover_lifecycle.Command().run()
    service.tick.assert_not_awaited()
    assert "WATCHDOG=1" not in notify.call_args.args[0]
    assert "READY=1" not in notify.call_args.args[0]


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_a_stop_signal_ends_the_worker_after_its_tick(
    monkeypatch, broker, signum: signal.Signals
):
    """It returns normally and at once, although the next tick is seconds away."""
    ticks: list[str] = []

    async def tick(_manager):
        ticks.append("begun")
        signal.raise_signal(signum)
        await asyncio.sleep(0.01)
        ticks.append("done")

    monkeypatch.setattr(recover_lifecycle, "RecoveryService", lambda: Mock(tick=tick))
    monkeypatch.setattr(recover_lifecycle, "close_old_connections", Mock())
    monkeypatch.setattr(recover_lifecycle, "notify_systemd", Mock())

    recover_lifecycle.Command().handle()

    assert ticks == ["begun", "done"]


async def test_a_stop_signal_interrupts_the_wait_for_the_next_tick():
    stopped = asyncio.Event()
    asyncio.get_running_loop().call_later(0.01, stopped.set)
    async with asyncio.timeout(5):
        await recover_lifecycle._pause(stopped, 60)
    stopped.clear()
    await recover_lifecycle._pause(stopped, 0.01)
    assert not stopped.is_set()
