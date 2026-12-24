"""Runner replies: the local owner consumes them, other processes get them relayed."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from apps.runners.services import reply_routing
from apps.runners.services.composition import RunnerService
from apps.runners.services.infra.rpc_registry import (
    PendingGitRequest,
    PendingProcessRequest,
)
from common.generated import realtime_runner as protocol
from common.runner_reply_relay import ReplyRouting

GIT = protocol.GIT_OPERATION_RESULT
OUTPUT = protocol.WORKSPACE_STREAM_OUTPUT
PROCESS = protocol.HARNESS_PROCESS_GET_RESULT


class _Relay:
    """Records what the router hands to the cross-process reply relay."""

    instances: list[_Relay] = []

    def __init__(self, url: str, routing: ReplyRouting, *, fail: bool = False) -> None:
        self.url = url
        self.routing = routing
        self.fail = fail
        self.forward = AsyncMock(return_value=True)
        self.runner_disconnected = AsyncMock()
        self.stopped = 0
        _Relay.instances.append(self)

    async def start(self) -> None:
        if self.fail:
            raise ConnectionError("redis down")

    async def stop(self) -> None:
        self.stopped += 1


@pytest.fixture
def relay(monkeypatch, settings):
    _Relay.instances = []
    monkeypatch.setattr(reply_routing, "RunnerReplyRelay", _Relay)
    monkeypatch.setattr(reply_routing, "_holder", reply_routing._RelayHolder())
    settings.REDIS_URL = "redis://relay:6379/3"
    # The settings name the Redis, never the process environment.
    monkeypatch.setenv("REDIS_URL", "redis://environment:6379/0")
    return _Relay.instances


@pytest.fixture
def runner_service(monkeypatch) -> RunnerService:
    service = RunnerService(sio_server=AsyncMock())
    monkeypatch.setattr("apps.runners.services.composition._root.service", service)
    return service


def test_every_reply_event_has_exactly_one_owning_handler():
    assert set(reply_routing.RUNNER_REPLY_METHODS) == {
        *reply_routing.RPC_REPLY_EVENTS,
        *reply_routing.STREAM_REPLY_EVENTS,
    }
    assert reply_routing.RUNNER_REPLY_METHODS[GIT] == (
        "git_operations",
        "handle_git_reply",
    )
    assert reply_routing.RUNNER_REPLY_METHODS[PROCESS][0] == "process_rpc"
    assert reply_routing.RUNNER_REPLY_METHODS[OUTPUT][0] == "stream_transport"


async def test_unknown_events_and_anonymous_runners_are_dropped(runner_service):
    handler = Mock(return_value=True)
    runner_service.git_operations.handle_git_reply = handler
    assert not await reply_routing.route_runner_reply(
        "workspace:unknown", {}, "r-1", service=runner_service
    )
    assert not await reply_routing.route_runner_reply(
        GIT, {}, "", service=runner_service
    )
    handler.assert_not_called()


async def test_a_locally_accepted_rpc_reply_is_not_relayed(runner_service, relay):
    await reply_routing.start_runner_reply_relay()
    handler = Mock(return_value=True)
    runner_service.git_operations.handle_git_reply = handler
    pace = AsyncMock()
    runner_service.stream_transport.pace_stream_reply = pace
    data = {"request_id": "g"}
    assert await reply_routing.route_runner_reply(
        GIT, data, "r-1", service=runner_service
    )
    handler.assert_called_once_with(GIT, data, runner_id="r-1")
    pace.assert_not_awaited()
    relay[0].forward.assert_not_awaited()


async def test_accepted_stream_output_waits_for_its_consumer(runner_service):
    runner_service.stream_transport.handle_stream_reply = AsyncMock(return_value=True)
    pace = AsyncMock()
    runner_service.stream_transport.pace_stream_reply = pace
    data = {"connection_id": "c"}
    assert await reply_routing.route_runner_reply(
        OUTPUT, data, "r-1", service=runner_service
    )
    pace.assert_awaited_once_with(OUTPUT, data)


async def test_a_reply_owned_elsewhere_goes_to_the_relay(runner_service, relay):
    runner_service.process_rpc.handle_reply = Mock(return_value=False)
    assert not await reply_routing.route_runner_reply(
        PROCESS, {}, "r-1", service=runner_service
    )
    await reply_routing.start_runner_reply_relay()
    relay[0].forward.return_value = False
    assert not await reply_routing.route_runner_reply(
        PROCESS, {"request_id": "p"}, "r-1", service=runner_service
    )
    relay[0].forward.assert_awaited_once_with(PROCESS, {"request_id": "p"}, "r-1")


async def test_the_relay_starts_once_and_stops_once(relay):
    await reply_routing.start_runner_reply_relay()
    await reply_routing.start_runner_reply_relay()
    assert len(relay) == 1
    assert relay[0].url == "redis://relay:6379/3"
    assert relay[0].routing.events == frozenset(reply_routing.RUNNER_REPLY_METHODS)
    await reply_routing.notify_runner_disconnected("r-1")
    relay[0].runner_disconnected.assert_awaited_once_with("r-1")
    await reply_routing.stop_runner_reply_relay()
    await reply_routing.stop_runner_reply_relay()
    await reply_routing.notify_runner_disconnected("r-2")
    assert relay[0].stopped == 1
    relay[0].runner_disconnected.assert_awaited_once()


async def test_a_relay_that_fails_to_start_is_stopped_and_not_kept(monkeypatch, relay):
    monkeypatch.setattr(
        reply_routing,
        "RunnerReplyRelay",
        lambda url, routing: _Relay(url, routing, fail=True),
    )
    with pytest.raises(ConnectionError):
        await reply_routing.start_runner_reply_relay()
    assert relay[0].stopped == 1
    monkeypatch.setattr(reply_routing, "RunnerReplyRelay", _Relay)
    await reply_routing.start_runner_reply_relay()
    assert len(relay) == 2


async def test_peers_own_only_their_live_rpc_waiters(runner_service, relay):
    await reply_routing.start_runner_reply_relay()
    owns = relay[0].routing.owns
    future = asyncio.get_running_loop().create_future()
    runner_service.rpc_registry.git_pending["g"] = PendingGitRequest(
        future, "w", "status"
    )
    assert owns(GIT, {"request_id": "g"})
    assert not owns(PROCESS, {"request_id": "g"})
    assert not owns(GIT, {})
    runner_service.rpc_registry.process_pending["p"] = PendingProcessRequest(
        asyncio.get_running_loop().create_future(), "w", PROCESS, "r-1"
    )
    assert owns(PROCESS, {"request_id": "p"})
    future.set_result({})
    assert not owns(GIT, {"request_id": "g"})


async def test_peers_dispatch_known_events_and_fail_streams_of_lost_runners(
    runner_service, relay
):
    await reply_routing.start_runner_reply_relay()
    routing = relay[0].routing
    runner_service.git_operations.handle_git_reply = Mock(return_value=1)
    fail = Mock()
    runner_service.stream_transport.fail_streams_for_runner = fail
    assert await routing.dispatch(GIT, {"request_id": "g"}, "r-1") is True
    assert await routing.dispatch("workspace:unknown", {}, "r-1") is False
    await routing.disconnected("r-1")
    fail.assert_called_once_with("r-1")
