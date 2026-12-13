"""Application routing of authenticated runner replies across execution processes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from asgiref.sync import sync_to_async
from django.conf import settings

from apps.runners.services.composition import RunnerService, get_runner_service
from apps.runners.services.domains.git_operations import GitOperationsService
from apps.runners.services.domains.process_rpc import ProcessRpc
from apps.runners.services.domains.stream_transport import StreamTransportService
from apps.runners.services.infra.harness_gateway import get_harness_gateway
from apps.runners.services.infra.runner_transport import (
    HARNESS_REPLY_EVENTS,
    RunnerTransportService,
)
from common.generated import realtime_runner as protocol
from common.runner_reply_relay import ReplyRouting, RunnerReplyRelay

_PROCESS_REPLY_EVENTS = (
    protocol.HARNESS_PROCESS_START_RESULT,
    protocol.HARNESS_PROCESS_LIST_RESULT,
    protocol.HARNESS_PROCESS_GET_RESULT,
    protocol.HARNESS_PROCESS_STOP_RESULT,
    protocol.HARNESS_PROCESS_VERIFY_RESULT,
)
#: RPC replies: correlated with a waiter by request id, never acknowledged.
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


def _reply_handler(service: RunnerService, event: str) -> Callable[..., bool | None]:
    """Return the owning domain service's reply handler for *event*."""
    domain, method = RUNNER_REPLY_METHODS[event]
    return getattr(getattr(service, domain), method)


def _owns_local_reply(event: str, data: dict[str, Any]) -> bool:
    """Select a live waiter without querying unrelated peers' persistence."""
    domain, _method = RUNNER_REPLY_METHODS.get(event, (None, None))
    if domain == "git_operations":
        return get_runner_service().rpc_registry.owns_request(
            "git", str(data.get("request_id", ""))
        )
    if domain == "process_rpc":
        return get_runner_service().rpc_registry.owns_request(
            "process", str(data.get("request_id", ""))
        )
    return get_harness_gateway().owns_runner_reply(event, data)


async def _dispatch_local(event: str, data: dict[str, Any], runner_id: str) -> bool:
    """Keep domain checks identical in API and execution worker processes."""
    if event not in RUNNER_REPLY_METHODS:
        return False
    return bool(
        await sync_to_async(_reply_handler(get_runner_service(), event))(
            event, data, runner_id=runner_id
        )
    )


async def _fail_runner_streams(runner_id: str) -> None:
    """Wake up remote harness streams when their transport disconnects."""
    await sync_to_async(get_runner_service().stream_transport.fail_streams_for_runner)(
        runner_id
    )


@dataclass
class _RelayHolder:
    """The reply relay this process started, if any."""

    relay: RunnerReplyRelay | None = None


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
            owns=_owns_local_reply,
            disconnected=_fail_runner_streams,
        ),
    )
    try:
        await relay.start()
    except BaseException:
        await relay.stop()
        raise
    _holder.relay = relay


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
) -> bool:
    """Run the local consumer, then forward to the remote correlation owner."""
    if event not in RUNNER_REPLY_METHODS or not runner_id:
        return False
    accepted = await sync_to_async(_reply_handler(service, event))(
        event, data, runner_id=runner_id
    )
    if accepted:
        if event in {
            protocol.WORKSPACE_STREAM_OUTPUT,
            protocol.WORKSPACE_STREAM_CLOSED,
        }:
            # The ACK goes out when this returns: pace output to its consumer.
            await service.stream_transport.pace_stream_reply(event, data)
        return True
    relay = _holder.relay
    if relay is None:
        return False
    return await relay.forward(event, data, runner_id)


async def notify_runner_disconnected(runner_id: str) -> None:
    """Publish a fenced, successful runner disconnect to all execution peers."""
    relay = _holder.relay
    if relay is not None:
        await relay.runner_disconnected(runner_id)
