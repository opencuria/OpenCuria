"""Acknowledged stream calls to a runner whose connection may break.

A call that may be lost is repeated: the runner knows the streams, input numbers
and closes it already handled, so a copy has no effect of its own.
"""

from __future__ import annotations

import asyncio
import enum
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar

import structlog
from django.conf import settings
from django.db import InterfaceError, OperationalError

from apps.runners.exceptions import RunnerOfflineError
from common.generated import realtime_runner as runner_events

from .base import CallFn, EmitFn, RunnerAccessorError

if TYPE_CHECKING:
    from apps.runners.services.infra.runner_links import RunnerConnection, RunnerLink

log = structlog.get_logger(__name__)

P = TypeVar("P")

#: A runner's acknowledgement of a stream call.
Ack = dict[str, Any]

#: ACK timeout for stream control events (start/input/close).
STREAM_CALL_TIMEOUT = 15.0
#: Pause before a refused or failed call is repeated; it doubles up to the last.
_RETRY_SECONDS = 0.5
_RETRY_MAX_SECONDS = 5.0
#: Longest single wait for an acknowledgement.
_WINDOW_MAX_SECONDS = 60.0

#: What a call raises when the runner or the database is away.
_AWAY = (RunnerOfflineError, OperationalError, InterfaceError)


class _Lost(enum.Enum):
    """Why a call has no acknowledgement."""

    #: It did not come in time, or the connection broke meanwhile.
    UNANSWERED = enum.auto()
    #: The call could not be sent.
    AWAY = enum.auto()


class Answer(NamedTuple):
    """An acknowledgement and the runner connection that gave it."""

    ack: Ack
    connection: RunnerConnection


def _any_answer(ack: Ack) -> bool:
    del ack
    return True


def confirmed_or_closed(ack: Ack) -> bool:
    """Whether the runner did what was asked, or knows the stream is over."""
    return ack.get("ok") is True or ack.get("closed") is True


class StreamCalls:
    """The stream calls of one accessor.

    Without a link (or for a runner before 1.0) every call is made once.
    """

    def __init__(
        self,
        *,
        emit: EmitFn,
        call: CallFn | None,
        link: RunnerLink | None,
        resolve_timeout: Callable[[float | None], float],
    ) -> None:
        """Reach the runner through *emit* and *call*, over the *link*."""
        self.emit = emit
        self.link = link
        self.resolve_timeout = resolve_timeout
        self._call = call

    @property
    def resuming(self) -> RunnerLink | None:
        """The link when the runner's streams outlive its connection."""
        # LEGACY(runner-without-capabilities): its streams end with it.
        return self.link if self.link is not None and self.link.resumes else None

    async def once(
        self,
        event: runner_events.BackendToRunnerCall[P, Any],
        payload: P,
        deadline: float | None = None,
    ) -> Ack:
        """Send a stream control event and wait for the runner ACK.

        *deadline* (seconds, default: the accessor's) bounds the runner's
        ACK wait and the local one.
        """
        if self._call is None:
            raise RunnerAccessorError(
                f"{event} failed: no acknowledgement transport configured"
            )
        timeout_s = self.resolve_timeout(deadline)
        try:
            return await asyncio.wait_for(
                self._call(event, payload, timeout_s), timeout_s
            )
        except RunnerOfflineError as exc:
            raise RunnerAccessorError(f"{event} failed: {exc}") from exc
        except TimeoutError as exc:
            raise TimeoutError(
                f"Harness request '{event}' timed out after {timeout_s:.1f}s"
            ) from exc

    async def repeated(
        self,
        event: runner_events.BackendToRunnerCall[P, Any],
        payload: P,
        *,
        budget: float,
        settled: Callable[[Ack], bool] = _any_answer,
    ) -> Answer:
        """Call until the runner gave an answer that is *settled*.

        *budget* seconds count while the runner is connected; while something
        in between is away, the reconnect grace counts.

        Raises:
            TimeoutError: There was no such answer within the budget.
            RunnerAccessorError: The runner is gone.
        """
        link = self.link
        if link is None:
            raise RunnerAccessorError(f"{event} failed: no runner connection")
        window, pause = STREAM_CALL_TIMEOUT, _RETRY_SECONDS
        outage = settings.RUNNER_RECONNECT_GRACE_SECONDS
        reason: object = "no answer"
        with link.watched():
            while True:
                try:
                    revision = await link.ready()
                except RunnerOfflineError as exc:
                    raise RunnerAccessorError(f"{event} failed: {exc}") from exc
                connection, began = link.connection, time.monotonic()
                if not link.resumes:
                    # It returned as an older version, which takes no copies.
                    return Answer(await self.once(event, payload, budget), connection)
                ack = await self._attempt(
                    link, revision, event, payload, min(window, budget)
                )
                if not isinstance(ack, _Lost):
                    if ack and settled(ack):
                        return Answer(ack, connection)
                    reason = ack.get("error") or reason
                await link.changed(revision, within=pause)
                if ack is _Lost.AWAY:
                    outage -= time.monotonic() - began
                else:
                    budget -= time.monotonic() - began
                if budget <= 0 or outage <= 0:
                    raise TimeoutError(f"Harness request '{event}' timed out: {reason}")
                window = min(window * 2, _WINDOW_MAX_SECONDS)
                pause = min(pause * 2, _RETRY_MAX_SECONDS)

    async def _attempt(
        self,
        link: RunnerLink,
        revision: int,
        event: runner_events.BackendToRunnerCall[P, Any],
        payload: P,
        window: float,
    ) -> Ack | _Lost:
        """Call once, no longer than the connection lasts."""
        call = asyncio.ensure_future(self._send(event, payload, window))
        try:
            await link.changed(revision, call)
            if call.done():
                return call.result()
        finally:
            call.cancel()
        return _Lost.UNANSWERED

    async def _send(
        self,
        event: runner_events.BackendToRunnerCall[P, Any],
        payload: P,
        window: float,
    ) -> Ack | _Lost:
        if self._call is None:
            raise RunnerAccessorError(
                f"{event} failed: no acknowledgement transport configured"
            )
        try:
            async with asyncio.timeout(window):
                return await self._call(event, payload, window)
        except TimeoutError:
            log.info("stream_call_unanswered", stream_event=event)
            return _Lost.UNANSWERED
        except _AWAY as exc:
            log.info(
                "stream_call_not_sent", stream_event=event, error=type(exc).__name__
            )
            return _Lost.AWAY
