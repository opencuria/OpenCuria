"""Requests with an id: each runs once and is answered until the backend has it."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from enum import Enum
from functools import partial
from typing import Any, TypedDict, TypeVar

import socketio
import structlog
from typing_extensions import NotRequired

from src.generated import realtime_runner as protocol
from src.realtime import PayloadContractError, accept, json_object
from src.services.request_store import configured

from .client import BoundedPacket
from .connection import Connection
from .request_ledger import Reply

logger = structlog.get_logger(__name__)

P = TypeVar("P")

#: Longest request id that is taken; the backend's are UUIDs.
_ID_LENGTH = 128
#: Seconds the requests that end with this process get when it leaves.
_DRAIN_TIMEOUT = 20.0


class Failure(TypedDict):
    """Why a request failed, as replies tell it."""

    error: str
    code: NotRequired[str]


#: The runner was restarted and nobody knows whether the request took effect.
INTERRUPTED: Failure = {
    "error": "The runner was restarted during this request",
    "code": "interrupted",
}


class Envelope(TypedDict):
    """What every ``*_result`` event repeats of its request."""

    workspace_id: str
    request_id: str


def text_of(value: object, default: str = "") -> str:
    """Return *value* when it is a string, otherwise the default echo."""
    return value if isinstance(value, str) else default


def envelope_of(data: object) -> Envelope:
    """Return the correlation fields of a raw request, as far as text."""
    raw = json_object(data) or {}
    return {
        "workspace_id": text_of(raw.get("workspace_id")),
        "request_id": text_of(raw.get("request_id")),
    }


class AfterRestart(Enum):
    """What the runner's next process does with a request it gets again."""

    #: Run it (again): that does no harm.
    RUN = "run"
    #: Answer ``interrupted``: it must not take effect twice.
    REFUSE = "refuse"
    #: It records itself and goes on without this process.
    GO_ON = "go_on"


def _run_again(_payload: object) -> AfterRestart:
    return AfterRestart.RUN


@dataclass(frozen=True)
class Request:
    """A request that was accepted and how it is answered."""

    event: str
    request_id: str
    #: Carries it out; None if there turned out to be nothing to answer.
    run: Callable[[], Awaitable[Reply[Any] | None]]
    refuse: Callable[[Failure], Reply[Any]]
    after_restart: AfterRestart = AfterRestart.RUN


def request_id_of(data: object) -> str | None:
    """Return the id of a raw request, None if nothing can be answered with it."""
    request_id = (json_object(data) or {}).get("request_id")
    if not isinstance(request_id, str) or len(request_id) > _ID_LENGTH:
        return None
    return request_id if request_id.strip() else None


def _size(reply: Reply[Any]) -> int:
    """Return about how long the reply is when it is sent.

    Raises:
        ValueError: It is too long for one message.
    """
    encoded = BoundedPacket(
        socketio.packet.EVENT, data=[str(reply.event), reply.payload]
    ).encode()
    # Parts are cut to fit; their text is nearly all there is to them.
    texts = [
        len(value)
        for _, part in reply.parts
        for value in part.values()
        if isinstance(value, str)
    ]
    return len(encoded) + sum(texts)


class RequestHandlers(Connection):
    """Recognise repeated requests and keep replies until they are confirmed."""

    def _register_request_handlers(self) -> None:
        """Register the confirmation of replies."""
        self._on(protocol.REQUEST_ACK, self._on_request_ack)

    def _on_request(
        self,
        event: protocol.BackendToRunnerEvent[P],
        handler: Callable[[P], Awaitable[Reply[Any] | None]],
        refuse: Callable[[object, Failure], Reply[Any]],
        after_restart: Callable[[P], AfterRestart] = _run_again,
    ) -> None:
        """Answer the request *event* with the reply of *handler*.

        *refuse* turns the raw payload and a failure into the reply for a
        payload off the contract and for whatever the handler raises.
        """

        async def receive(data: object) -> None:
            request_id = await self._new_request(data)
            if request_id is None:
                return
            try:
                payload = accept(event, data)
            except PayloadContractError as exc:
                logger.warning("realtime_payload_off_contract", error=str(exc))
                refusal = refuse(data, {"error": str(exc)})
                await self._answer(request_id, refusal, partial(refuse, data))
                return
            task = self._start_request(
                Request(
                    str(event),
                    request_id,
                    partial(handler, payload),
                    partial(refuse, data),
                    after_restart(payload),
                )
            )
            await asyncio.wait({task})

        self._on_unchecked(event, receive)

    async def _new_request(self, data: object) -> str | None:
        """Return the id of a request to take up now.

        None for the copy of a known one, which gets its reply again if there
        is one, and while the runner leaves: its next process gets a copy.
        """
        request_id = request_id_of(data)
        if request_id is None:
            logger.warning("request_without_id")
            return None
        if self._leaving:
            return None
        if not self._requests.knows(request_id):
            return request_id
        reply = self._requests.reply(request_id)
        if reply is not None:
            await self._send_reply(reply)
        elif await self._ends_without_reply(request_id):
            return request_id
        return None

    async def _ends_without_reply(self, request_id: str) -> bool:
        """Wait with one copy of a running request whether that needs it.

        It does if the request ends as if it had never come, such as a command
        that an earlier process recorded and the guest never got.
        """
        running = self._requests.running().get(request_id)
        if running is None or request_id in self._waiting_copies:
            return False
        self._waiting_copies.add(request_id)
        try:
            await asyncio.wait({running})
        finally:
            self._waiting_copies.discard(request_id)
        return not (self._leaving or self._requests.knows(request_id))

    def _start_request(self, request: Request) -> asyncio.Task[None]:
        """Carry out a request in its own task, which ``harness:cancel`` ends."""
        task = asyncio.create_task(self._carry_out(request))
        self._requests.begin(request.request_id, task)
        if request.after_restart is not AfterRestart.GO_ON:
            self._ending_requests.add(task)
            task.add_done_callback(self._ending_requests.discard)
        return task

    async def _carry_out(self, request: Request) -> None:
        reply: Reply[Any] | None
        try:
            if await self._took_effect_before(request):
                reply = request.refuse(INTERRUPTED)
            else:
                reply = await request.run()
        except Exception as exc:
            logger.exception(
                "request_failed", request=request.event, request_id=request.request_id
            )
            reply = request.refuse({"error": str(exc)})
        if reply is not None:
            await self._answer(request.request_id, reply, request.refuse)

    async def _took_effect_before(self, request: Request) -> bool:
        """Whether an earlier process accepted a request that must run only once."""
        if request.after_restart is not AfterRestart.REFUSE:
            return False
        return not await configured(self._service.requests).accept(request.request_id)

    async def _answer(
        self,
        request_id: str,
        reply: Reply[Any],
        refuse: Callable[[Failure], Reply[Any]],
    ) -> None:
        """Send a reply and keep it for as long as the backend may ask for it."""
        try:
            size = _size(reply)
        except ValueError as exc:
            logger.warning("reply_too_long", request_id=request_id)
            reply = replace(refuse({"error": str(exc)}), taken=reply.taken)
            size = _size(reply)
        dropped = self._requests.finish(request_id, reply, size)
        await self._send_reply(reply)
        await self._let_go(dropped)

    async def _send_reply(self, reply: Reply[Any]) -> None:
        """Send a reply; without a connection the next one gets it."""
        try:
            for event, payload in reply.messages():
                await self._emit(event, payload)
        except (socketio.exceptions.SocketIOError, OSError):
            logger.info("reply_waits_for_connection", reply=str(reply.event))

    async def _send_kept_replies(self) -> None:
        """Send again what the backend may have missed."""
        for reply in self._requests.replies():
            await self._send_reply(reply)

    async def _on_request_ack(self, data: protocol.RequestAck) -> None:
        await self._let_go(self._requests.acknowledge(data["request_ids"]))

    async def _expire_requests(self) -> None:
        """Drop replies nobody took in time."""
        await self._let_go(self._requests.expire())

    @staticmethod
    async def _let_go(replies: Iterable[Reply[Any]]) -> None:
        """Release what the guests hold for replies nobody needs any more.

        What fails stays with its guest, which drops it by itself later.
        """
        released = await asyncio.gather(
            *(reply.taken() for reply in replies if reply.taken is not None),
            return_exceptions=True,
        )
        for failure in released:
            if isinstance(failure, BaseException):
                logger.warning("reply_release_failed", exc_info=failure)

    async def _drain_requests(self) -> None:
        """Let the requests that end with this process come to their end."""
        if self._ending_requests:
            await asyncio.wait(set(self._ending_requests), timeout=_DRAIN_TIMEOUT)
