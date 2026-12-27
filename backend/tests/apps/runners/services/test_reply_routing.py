"""Runner replies: the local owner consumes them, other processes get them relayed."""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock, Mock

import pytest

from apps.runners.services import reply_routing
from apps.runners.services.composition import RunnerService
from apps.runners.services.infra.rpc_registry import PendingProcessRequest
from common.correlation_ids import new_correlation_id
from common.generated import realtime_runner as protocol
from common.runner_reply_relay import ReplyDelivery, ReplyRouting
from tests.support.runner_links import RunnerRow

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
        self.forward = AsyncMock(return_value=ReplyDelivery.ACCEPTED)
        self.announce_runner = AsyncMock()
        self.announce_loss = AsyncMock()
        self.stopped = 0
        _Relay.instances.append(self)

    async def start(self) -> None:
        if self.fail:
            raise ConnectionError("redis down")

    async def stop(self) -> None:
        self.stopped += 1


@pytest.fixture
def shared(monkeypatch) -> Mock:
    """How the process was asked to share events with the others."""
    share = Mock()
    monkeypatch.setattr(reply_routing.realtime, "share_events", share)
    return share


@pytest.fixture
def relay(monkeypatch, settings, shared):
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


def _mine(**fields: object) -> dict[str, object]:
    """Return a reply to a request of this process."""
    return {"request_id": new_correlation_id(), **fields}


async def test_a_reply_of_this_process_goes_to_its_handler(runner_service, relay):
    await reply_routing.start_runner_reply_relay()
    handler = Mock(return_value=True)
    runner_service.git_operations.handle_git_reply = handler
    data = _mine()
    delivery = await reply_routing.route_runner_reply(
        GIT, data, "r-1", service=runner_service
    )
    assert delivery is ReplyDelivery.ACCEPTED
    handler.assert_called_once_with(GIT, data, runner_id="r-1")
    relay[0].forward.assert_not_awaited()


async def test_a_reply_nobody_waits_for_here_is_not_wanted(runner_service):
    for event in (GIT, PROCESS, OUTPUT, "workspace:unknown"):
        delivery = await reply_routing.route_runner_reply(
            event,
            _mine(workspace_id="w", connection_id=new_correlation_id()),
            "r-1",
            service=runner_service,
        )
        assert delivery is ReplyDelivery.CLOSED


async def test_a_handler_that_fails_decides_nothing(runner_service):
    """For example while the database is away: the runner keeps the reply."""
    runner_service.git_operations.handle_git_reply = Mock(side_effect=OSError)
    runner_service.stream_transport.handle_stream_reply = AsyncMock(side_effect=OSError)
    for event in (GIT, OUTPUT):
        delivery = await reply_routing.route_runner_reply(
            event, _mine(), "r-1", service=runner_service
        )
        assert delivery is ReplyDelivery.RETRY


@pytest.mark.parametrize("delivery", list(ReplyDelivery))
async def test_the_consumer_of_a_stream_decides(runner_service, delivery):
    consumer = AsyncMock(return_value=delivery)
    runner_service.stream_transport.handle_stream_reply = consumer
    data: dict[str, object] = {"connection_id": new_correlation_id()}
    routed = await reply_routing.route_runner_reply(
        OUTPUT, data, "r-1", service=runner_service
    )
    assert routed is delivery
    consumer.assert_awaited_once_with(OUTPUT, data, runner_id="r-1")


async def test_a_reply_of_another_process_goes_to_the_relay(runner_service, relay):
    handler = Mock(return_value=True)
    runner_service.process_rpc.handle_reply = handler
    data: dict[str, object] = {"request_id": new_correlation_id("another")}

    async def route() -> ReplyDelivery:
        return await reply_routing.route_runner_reply(
            PROCESS, data, "r-1", service=runner_service
        )

    # Without a relay nobody can be asked: the runner keeps the reply.
    assert await route() is ReplyDelivery.RETRY
    await reply_routing.start_runner_reply_relay()
    relay[0].forward.return_value = ReplyDelivery.CLOSED
    assert await route() is ReplyDelivery.CLOSED
    relay[0].forward.assert_awaited_once_with(PROCESS, data, "r-1")
    handler.assert_not_called()


async def test_the_relay_starts_once_and_stops_once(relay):
    await reply_routing.start_runner_reply_relay()
    await reply_routing.start_runner_reply_relay()
    assert len(relay) == 1
    assert relay[0].url == "redis://relay:6379/3"
    assert relay[0].routing.events == frozenset(reply_routing.RUNNER_REPLY_METHODS)
    await reply_routing.announce_runner("r-1")
    relay[0].announce_runner.assert_awaited_once_with("r-1")
    await reply_routing.stop_runner_reply_relay()
    await reply_routing.stop_runner_reply_relay()
    await reply_routing.announce_runner("r-2")
    assert relay[0].stopped == 1
    relay[0].announce_runner.assert_awaited_once()


async def test_a_relay_that_fails_to_start_is_stopped_and_not_kept(
    monkeypatch, relay, shared
):
    monkeypatch.setattr(
        reply_routing,
        "RunnerReplyRelay",
        lambda url, routing: _Relay(url, routing, fail=True),
    )
    with pytest.raises(ConnectionError):
        await reply_routing.start_runner_reply_relay()
    assert relay[0].stopped == 1
    shared.assert_not_called()
    monkeypatch.setattr(reply_routing, "RunnerReplyRelay", _Relay)
    await reply_routing.start_runner_reply_relay()
    assert len(relay) == 2


async def test_a_reply_another_process_received_is_handled_like_an_own_one(
    runner_service, relay
):
    await reply_routing.start_runner_reply_relay()
    dispatch = relay[0].routing.dispatch
    future = asyncio.get_running_loop().create_future()
    workspace, runner = str(uuid.uuid4()), str(uuid.uuid4())
    runner_service.ownership.validate_harness_workspace_runner = Mock(return_value=True)
    runner_service.rpc_registry.process_pending["p"] = PendingProcessRequest(
        future, workspace, PROCESS, runner
    )
    reply = {"request_id": "p", "workspace_id": workspace}
    assert await dispatch(PROCESS, reply, str(uuid.uuid4())) is ReplyDelivery.CLOSED
    assert await dispatch(PROCESS, reply, runner) is ReplyDelivery.ACCEPTED
    assert future.result() == reply
    assert await dispatch(PROCESS, reply, runner) is ReplyDelivery.CLOSED


async def test_news_about_runners_reach_everything_that_waits_for_them(
    runner_service, relay
):
    """A change is looked up at once; missed messages repeat what is open."""
    runner = RunnerRow()
    link = runner_service.runner_links.link(runner.read())
    runner_service.runner_links.runners = runner
    await reply_routing.start_runner_reply_relay()
    routing = relay[0].routing
    with link.watched():
        revision = link.revision
        runner.disconnect()
        routing.runner_changed(str(runner.row.id))
        assert await link.changed(revision, within=1)
        assert not link.connected

        revision = link.revision
        runner.connect()
        await reply_routing.announce_runner(str(runner.row.id))
        assert await link.changed(revision, within=1)
        assert link.connected

        revision = link.revision
        routing.interrupted()
        assert await link.changed(revision, within=1)


@pytest.mark.parametrize("holds_runner", [True, False])
async def test_lost_events_repeat_what_is_open_everywhere_they_may_matter(
    runner_service, relay, shared, monkeypatch, holds_runner
):
    """Requests travel as events to the process the runner is connected to."""
    monkeypatch.setattr(
        reply_routing.realtime, "holds_any_runner", lambda: holds_runner
    )
    runner = RunnerRow()
    runner_service.runner_links.runners = runner
    link = runner_service.runner_links.link(runner.read())
    await reply_routing.start_runner_reply_relay()
    missed = shared.call_args.kwargs["missed"]
    with link.watched():
        revision = link.revision
        missed()
        assert await link.changed(revision, within=1)
    await asyncio.gather(*reply_routing._holder.announcements)
    assert relay[0].announce_loss.await_count == int(holds_runner)
    await reply_routing.stop_runner_reply_relay()
    missed()
    assert not reply_routing._holder.announcements
