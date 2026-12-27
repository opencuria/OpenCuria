"""Send a request to a runner until its reply is here.

A request keeps its id. It is sent again whenever it or its reply may be lost:
after the runner returned, after this process missed messages, and now and then
without any sign. The runner runs an id once: it ignores the copy of a running
request and sends the reply of a finished one again, until it is confirmed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Generic, TypeVar

import structlog
from django.db import InterfaceError, OperationalError

from apps.runners.exceptions import RunnerOfflineError

if TYPE_CHECKING:
    from .runner_links import RunnerLink

logger = structlog.get_logger(__name__)

ReplyT = TypeVar("ReplyT")

#: Pause before a request is sent again although nothing seems to be lost; it
#: doubles every time.
REPEAT_SECONDS = 10.0
#: Pause after the runner turned out to be unreachable while sending.
RETRY_SECONDS = 1.0

#: What sending raises when the runner or the database, which knows where the
#: runner is, is away: it says nothing about the request.
_AWAY = (RunnerOfflineError, OperationalError, InterfaceError)

#: The code of a request the runner had begun when it was restarted.
_INTERRUPTED = "interrupted"
_INTERRUPTION = (
    "The runner was restarted during this request and cannot tell whether it "
    "took effect. Check the current state before you repeat it."
)


def _no_progress() -> int:
    return 0


def explain_interruption(reply: Mapping[str, Any], text_field: str) -> dict[str, Any]:
    """Return *reply*; an interruption is told clearly in its *text_field*."""
    if reply.get("code") == _INTERRUPTED:
        return {**reply, text_field: _INTERRUPTION}
    return dict(reply)


@dataclass(frozen=True)
class RunnerRequest(Generic[ReplyT]):
    """One request with an id and the future its reply resolves."""

    request_id: str
    #: Sends the request, first or once more.
    send: Callable[[], Awaitable[None]]
    reply: asyncio.Future[ReplyT]
    #: Seconds without a reply before the first repetition.
    patience: float = REPEAT_SECONDS
    #: Grows while the reply arrives in parts; that is no reason to repeat.
    progress: Callable[[], int] = _no_progress


async def exchange(link: RunnerLink, request: RunnerRequest[ReplyT]) -> ReplyT:
    """Return the reply of *request*; the caller bounds the time.

    Raises:
        RunnerOfflineError: The runner is gone.
        Exception: What the first sending raised, or the reply's failure.
    """
    with link.watched():
        await _send_until_answered(link, request)
    link.acknowledge(request.request_id)
    return request.reply.result()


async def _send_until_answered(
    link: RunnerLink, request: RunnerRequest[ReplyT]
) -> None:
    reply = request.reply
    patience = request.patience
    repeated = False
    while not reply.done():
        revision = await link.ready(reply)
        if reply.done():
            return
        try:
            await request.send()
        except _AWAY as exc:
            if not link.resumes and not isinstance(exc, RunnerOfflineError):
                # LEGACY(runner-without-capabilities): it may have a part already.
                raise
            await link.changed(revision, reply, within=RETRY_SECONDS)
            continue
        except Exception:
            if not repeated:
                raise
            # The request itself is under way: its reply or the deadline ends it.
            logger.info(
                "runner_request_not_repeated",
                request_id=request.request_id,
                exc_info=True,
                secret_safe=True,
            )
        if not link.resumes:
            # LEGACY(runner-without-capabilities): it would run a copy again.
            await asyncio.wait({reply})
            return
        repeated = True
        lost = False
        while not lost and not reply.done():
            before = request.progress()
            lost = await link.changed(revision, reply, within=patience)
            if not lost and request.progress() == before:
                patience *= 2
                break
