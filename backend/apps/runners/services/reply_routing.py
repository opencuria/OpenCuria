"""Application routing of authenticated runner replies across execution processes."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import structlog
from asgiref.sync import sync_to_async
from django.conf import settings

from apps.runners.services.composition import RunnerService, get_runner_service
from apps.runners.services.domains.git_operations import GitOperationsService
from apps.runners.services.domains.process_rpc import ProcessRpc
from apps.runners.services.domains.stream_transport import StreamTransportService
from apps.runners.services.infra.runner_transport import (
    HARNESS_REPLY_EVENTS,
    RunnerTransportService,
)
from common import realtime
from common.correlation_ids import PROCESS_ID, owning_process
from common.generated import realtime_runner as protocol
from common.runner_reply_relay import ReplyDelivery, ReplyRouting, RunnerReplyRelay

logger = structlog.get_logger(__name__)

_PROCESS_REPLY_EVENTS = (
    protocol.HARNESS_PROCESS_START_RESULT,
    protocol.HARNESS_PROCESS_LIST_RESULT,
    protocol.HARNESS_PROCESS_GET_RESULT,
    protocol.HARNESS_PROCESS_STOP_RESULT,
    protocol.HARNESS_PROCESS_VERIFY_RESULT,
)
#: RPC replies: correlated with a waiter by request id.
RPC_REPLY_EVENTS = (
    *HARNESS_REPLY_EVENTS,
    protocol.GIT_OPERATION_RESULT,
    *_PROCESS_REPLY_EVENTS,
)
#: Stream replies: the runner waits for an ack that paces its output.
STREAM_REPLY_EVENTS = (
    protocol.WORKSPACE_STREAM_OUTPUT,
    protocol.WORKSPACE_STREAM_CLOSED,
)

#: Owning domain service and its reply handler, per reply event name (handler
#: names come from the classes, so a renamed handler fails at import).
RUNNER_REPLY_METHODS: dict[str, tuple[str, str]] = {
    **dict.fromkeys(
        HARNESS_REPLY_EVENTS,
        ("runner_transport", RunnerTransportService.handle_harness_reply.__name__),
    ),
    protocol.GIT_OPERATION_RESULT: (
        "git_operations",
        GitOperationsService.handle_git_reply.__name__,
    ),
    **dict.fromkeys(
        _PROCESS_REPLY_EVENTS, ("process_rpc", ProcessRpc.handle_reply.__name__)
    ),
    **dict.fromkeys(
        STREAM_REPLY_EVENTS,
        ("stream_transport", StreamTransportService.handle_stream_reply.__name__),
    ),
}


async def _handle_reply(
    service: RunnerService, event: str, data: dict[str, Any], runner_id: str
) -> ReplyDelivery:
    """Run the owning domain service's reply handler in the owning process."""
    if event not in RUNNER_REPLY_METHODS:
        return ReplyDelivery.CLOSED
    domain, method = RUNNER_REPLY_METHODS[event]
    handler: Callable[..., Any] = getattr(getattr(service, domain), method)
    try:
        if event in STREAM_REPLY_EVENTS:
            delivery: ReplyDelivery = await handler(event, data, runner_id=runner_id)
            return delivery
        taken = await sync_to_async(handler)(event, data, runner_id=runner_id)
    except Exception:
        # A failing check (e.g. the database is away) decides nothing.
        logger.exception(
            "runner_reply_not_handled", reply_event=event, secret_safe=True
        )
        return ReplyDelivery.RETRY
    return ReplyDelivery.ACCEPTED if taken else ReplyDelivery.CLOSED


async def _dispatch_local(
    event: str, data: dict[str, Any], runner_id: str
) -> ReplyDelivery:
    """Keep domain checks identical in API and execution worker processes."""
    return await _handle_reply(get_runner_service(), event, data, runner_id)


def _runner_changed(runner_id: str) -> None:
    """Let everything that waits for the runner look at its connection."""
    del runner_id
    get_runner_service().runner_links.refresh()


def _interrupted() -> None:
    """Messages may be lost: look at all runners and repeat what is open."""
    get_runner_service().runner_links.interrupted()


def _events_missed() -> None:
    """Repeat what is open; all processes do for the runners connected here."""
    _interrupted()
    relay = _holder.relay
    if relay is not None and realtime.holds_any_runner():
        announcement = asyncio.get_running_loop().create_task(relay.announce_loss())
        _holder.announcements.add(announcement)
        announcement.add_done_callback(_holder.announcements.discard)


@dataclass
class _RelayHolder:
    """The reply relay this process started, if any."""

    relay: RunnerReplyRelay | None = None
    #: Announcements under way (tasks have to be referenced while they run).
    announcements: set[asyncio.Task[None]] = field(
        default_factory=set[asyncio.Task[None]]
    )


_holder = _RelayHolder()


async def start_runner_reply_relay() -> None:
    """Start this API/execution process's reply transport infrastructure."""
    if _holder.relay is not None:
        return
    relay = RunnerReplyRelay(
        settings.REDIS_URL,
        ReplyRouting(
            events=frozenset(RUNNER_REPLY_METHODS),
            dispatch=_dispatch_local,
            runner_changed=_runner_changed,
            interrupted=_interrupted,
        ),
    )
    try:
        await relay.start()
    except BaseException:
        await relay.stop()
        raise
    _holder.relay = relay
    realtime.share_events(missed=_events_missed)


async def stop_runner_reply_relay() -> None:
    """Stop this process's subscriptions after dispatch has drained."""
    relay, _holder.relay = _holder.relay, None
    if relay is not None:
        await relay.stop()


async def route_runner_reply(
    event: str,
    data: dict[str, Any],
    runner_id: str,
    *,
    service: RunnerService,
) -> ReplyDelivery:
    """Hand a reply to the process whose request or stream it answers."""
    if owning_process(data) == PROCESS_ID:
        return await _handle_reply(service, event, data, runner_id)
    relay = _holder.relay
    if relay is None:
        return ReplyDelivery.RETRY
    return await relay.forward(event, data, runner_id)


async def announce_runner(runner_id: str) -> None:
    """Tell every process that a runner connected or disconnected."""
    _runner_changed(runner_id)
    relay = _holder.relay
    if relay is not None:
        await relay.announce_runner(runner_id)
