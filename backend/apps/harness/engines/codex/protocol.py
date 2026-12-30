"""Bounded bidirectional app-server NDJSON, independent of any vendor SDK.

The reader never waits for a server request handler: tool/auth callbacks may
make RPCs themselves. Wire data and provider errors are deliberately not logged.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, ClassVar, Protocol

import structlog
from django.conf import settings

log = structlog.get_logger(__name__)

MAX_FRAME = 16 * 1024 * 1024
MAX_PENDING = 64
MAX_EVENTS = 4096
MAX_QUEUE_BYTES = 32 * 1024 * 1024
MAX_SERVER_REQUESTS = 32
#: Seconds a call may take while the runner is there.
CALL_TIMEOUT = 45.0
_DENIED = {"code": -32603, "message": "OpenCuria request denied or failed"}

#: A JSON-RPC message object.
Message = dict[str, Any]
#: Answers one host-executed server request with its result object.
ServerRequestHandler = Callable[[str, Message], Awaitable[Message]]


class CodexStream(Protocol):
    """The managed process stream the protocol reads and writes."""

    async def receive(self) -> bytes:
        """Return the next stdout chunk; ``b""`` marks EOF."""
        ...

    async def send(self, data: bytes) -> None:
        """Write raw bytes to the process stdin."""
        ...

    async def send_eof(self) -> None:
        """Half-close the process stdin."""
        ...

    async def wait_closed(self) -> int | None:
        """Wait until the process stream closed."""
        ...

    async def aclose(self) -> None:
        """Close the stream and end its managed process tree."""
        ...


class CodexProtocolError(RuntimeError):
    """A transport failure, not evidence that an upstream action was rejected."""


class CodexRefusedRequestError(RuntimeError):
    """A server request the host refuses on purpose (stale, or not allowed).

    Routine model behaviour: answered with a denial and not logged.
    """


class CodexEventBufferError(CodexProtocolError):
    """A bounded notification queue could not retain the next event."""


class CodexRPCError(CodexProtocolError):
    """An explicit, correlated rejection (never includes secret server payloads)."""

    def __init__(self, method: str, code: object) -> None:
        """Retain only a safe correlated error code, never upstream payloads."""
        self.code = code
        super().__init__(f"Codex rejected {method} (code {code})")


def _patience() -> float:
    """Return how long a call may take: the process outlives an absent runner."""
    return CALL_TIMEOUT + settings.RUNNER_RECONNECT_GRACE_SECONDS


class _LineBuffer:
    """Split received bytes into bounded NDJSON lines."""

    def __init__(self) -> None:
        self.pending = bytearray()
        self.search_start = 0

    def feed(self, chunk: bytes) -> list[bytes]:
        """Append *chunk* and return every completed line."""
        if len(chunk) > MAX_FRAME:
            raise CodexProtocolError("Invalid Codex stream chunk")
        self.pending.extend(chunk)
        lines: list[bytes] = []
        while (index := self.pending.find(b"\n", self.search_start)) >= 0:
            if index > MAX_FRAME:
                raise CodexProtocolError("Codex frame exceeds limit")
            lines.append(bytes(self.pending[:index]))
            del self.pending[: index + 1]
            self.search_start = 0
        if len(self.pending) > MAX_FRAME:
            raise CodexProtocolError("Codex frame exceeds limit")
        # The retained partial record contains no LF. Search only newly
        # received bytes instead of rescanning it for every chunk.
        self.search_start = len(self.pending)
        return lines


class CodexProtocol:
    """Multiplex bounded notifications, client RPCs and host-executed requests."""

    #: Seconds until a method must be answered, its writing included; uncertain
    #: acceptance is fatal. The others outlast a runner that is away: a turn is
    #: under way then. Before it nothing is lost, and a stop should not wait.
    REPLY_TIMEOUTS: ClassVar[Mapping[str, float]] = {
        "initialize": CALL_TIMEOUT,
        "account/login/start": CALL_TIMEOUT,
        "thread/start": CALL_TIMEOUT,
        "thread/resume": CALL_TIMEOUT,
        "turn/interrupt": 15.0,
        "account/rateLimits/read": 5.0,
    }
    #: Requests that change nothing: without an answer nothing is uncertain.
    READS: ClassVar[frozenset[str]] = frozenset({"account/rateLimits/read"})
    #: Requests that wait until all that Codex sent before them was dealt with:
    #: a call must not show up ahead of the text that announces it.
    IN_ORDER: ClassVar[frozenset[str]] = frozenset({"item/tool/call"})

    def __init__(self, stream: CodexStream, handler: ServerRequestHandler) -> None:
        """Start one stream reader; request callbacks never block that reader."""
        self.stream = stream
        self.handler = handler
        #: Notifications with their size, and the turns of requests between them.
        self.events: asyncio.Queue[tuple[Message | asyncio.Event, int]] = asyncio.Queue(
            MAX_EVENTS
        )
        self.pending: dict[int, asyncio.Future[Message]] = {}
        self.queued_bytes = 0
        #: Notifications the process sent so far.
        self.received = 0
        self.handlers: dict[str | int, asyncio.Task[None]] = {}
        self.sequence = 0
        self.failure: BaseException | None = None
        self.failed = asyncio.Event()
        self.lock = asyncio.Lock()
        self.reader = asyncio.create_task(self._read())

    def fail(self, exc: BaseException) -> None:
        """End the protocol: whoever waits for the process gets *exc*."""
        if self.failure is not None:
            return
        self.failure = exc
        self.failed.set()
        for future in self.pending.values():
            if not future.done():
                future.set_exception(exc)
        for task in self.handlers.values():
            task.cancel()

    async def send(self, value: Message) -> None:
        """Write one serialized frame without interleaving concurrent requests."""
        encoded = (
            json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode()
        if len(encoded) > MAX_FRAME:
            raise CodexProtocolError("Codex outgoing frame exceeds limit")
        try:
            async with asyncio.timeout(_patience()):
                async with self.lock:
                    if self.failure:
                        raise self.failure
                    for start in range(0, len(encoded), 65536):
                        await self.stream.send(encoded[start : start + 65536])
        except BaseException:
            self.fail(CodexProtocolError("Codex write interrupted; acceptance unknown"))
            raise

    async def request(self, method: str, params: Message) -> Message:
        """Await one correlated reply; uncertain acceptance makes the stream fatal.

        Raises:
            TimeoutError: When the reply does not arrive in time.
        """
        if self.failure:
            raise self.failure
        if len(self.pending) >= MAX_PENDING:
            raise CodexProtocolError("Codex pending request limit reached")
        self.sequence += 1
        key = self.sequence
        future = asyncio.get_running_loop().create_future()
        self.pending[key] = future
        try:
            async with asyncio.timeout(self.REPLY_TIMEOUTS.get(method, _patience())):
                await self.send({"id": key, "method": method, "params": params})
                message = await future
        except (TimeoutError, asyncio.CancelledError):
            if method not in self.READS:
                self.fail(
                    CodexProtocolError("Codex request interrupted; acceptance unknown")
                )
            raise
        finally:
            self.pending.pop(key, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()
        if "error" in message:
            raise CodexRPCError(method, (message.get("error") or {}).get("code"))
        result = message.get("result")
        if not isinstance(result, dict):
            raise CodexProtocolError("Codex response is not an object")
        return result

    async def event(self) -> Message:
        """Take the next bounded notification or propagate a transport failure.

        Whoever asks for it has dealt with the ones before.
        """
        while isinstance(entry := await self._next_entry(), asyncio.Event):
            entry.set()
        return entry

    async def _next_entry(self) -> Message | asyncio.Event:
        if self.failure:
            raise self.failure
        get = asyncio.create_task(self.events.get())
        failed = asyncio.create_task(self.failed.wait())
        try:
            await asyncio.wait({get, failed}, return_when=asyncio.FIRST_COMPLETED)
            if self.failure:
                raise self.failure
            entry, size = get.result()
            self.queued_bytes -= size
            return entry
        finally:
            get.cancel()
            failed.cancel()
            await asyncio.gather(get, failed, return_exceptions=True)

    async def _handle(
        self,
        key: str | int,
        method: str,
        params: Message,
        turn: asyncio.Event | None = None,
    ) -> None:
        """Answer one server request; a failed request is denied, never fatal."""
        try:
            try:
                if turn is not None:
                    await turn.wait()
                result = await self.handler(method, params)
                await self.send({"id": key, "result": result})
            except asyncio.CancelledError:
                raise
            except CodexRefusedRequestError:
                await self.send({"id": key, "error": _DENIED})
            except Exception:
                # Task boundary: any host-side failure becomes a denial.
                log.warning(
                    "codex_server_request_failed",
                    method=method,
                    exc_info=True,
                    secret_safe=True,
                )
                await self.send({"id": key, "error": _DENIED})
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning(
                "codex_server_response_failed",
                method=method,
                exc_info=True,
                secret_safe=True,
            )
            self.fail(CodexProtocolError("Codex server response failed"))
        finally:
            self.handlers.pop(key, None)

    def _dispatch(self, message: object) -> None:
        if not isinstance(message, dict):
            raise CodexProtocolError("Codex frame is not an object")
        frame: Message = message
        method = frame.get("method")
        key = frame.get("id")
        if method is None:
            self._settle_reply(key, frame)
            return
        params = frame.get("params", {})
        if not isinstance(method, str) or not isinstance(params, dict):
            raise CodexProtocolError("Invalid Codex method frame")
        if key is None:
            self._queue_notification(frame)
        else:
            self._start_request(key, method, params)

    def _settle_reply(self, key: object, message: Message) -> None:
        """Deliver a reply to its pending client request."""
        if not isinstance(key, int) or isinstance(key, bool):
            raise CodexProtocolError("Invalid Codex response ID")
        future = self.pending.get(key)
        if future is not None and not future.done():
            future.set_result(message)

    def _start_request(self, key: object, method: str, params: Message) -> None:
        """Run a host-executed server request without blocking the reader."""
        if not isinstance(key, (str, int)) or isinstance(key, bool):
            raise CodexProtocolError("Invalid Codex request ID")
        if key in self.handlers or len(self.handlers) >= MAX_SERVER_REQUESTS:
            raise CodexProtocolError("Codex server request limit or duplicate ID")
        turn = asyncio.Event() if method in self.IN_ORDER else None
        if turn is not None:
            self._queue(turn, 0)
        self.handlers[key] = asyncio.create_task(
            self._handle(key, method, params, turn)
        )

    def _queue_notification(self, message: Message) -> None:
        """Buffer one notification within the count and byte bounds."""
        size = len(json.dumps(message).encode())
        if self.queued_bytes + size > MAX_QUEUE_BYTES:
            raise CodexEventBufferError("Codex notification byte limit")
        self._queue(message, size)
        self.queued_bytes += size
        self.received += 1

    def _queue(self, entry: Message | asyncio.Event, size: int) -> None:
        try:
            self.events.put_nowait((entry, size))
        except asyncio.QueueFull:
            raise CodexEventBufferError("Codex notification queue overflow") from None

    async def _read(self) -> None:
        buffer = _LineBuffer()
        try:
            while True:
                chunk = await self.stream.receive()
                if not chunk:
                    raise CodexProtocolError("Codex stream ended")
                for line in buffer.feed(chunk):
                    if line.strip():
                        self._dispatch(json.loads(line.decode("utf-8", "strict")))
        except asyncio.CancelledError:
            raise
        except CodexProtocolError as exc:
            self.fail(exc)
        except Exception:
            # Task boundary: any reader failure fails every pending request.
            log.warning("codex_stream_read_failed", exc_info=True, secret_safe=True)
            self.fail(
                CodexProtocolError("Codex stream failed or contained invalid NDJSON")
            )

    async def close(self) -> None:
        """Flush the process, drain callbacks and close its managed stream."""
        # Nobody waits for their answers any more.
        for task in self.handlers.values():
            task.cancel()
        # Give the app-server time to flush rollout writers and close SQLite
        # before managed tree teardown. Failure still requires lease release.
        try:
            async with asyncio.timeout(5):
                await self.stream.send_eof()
                await self.stream.wait_closed()
        except Exception:
            log.info("codex_stream_flush_failed", exc_info=True, secret_safe=True)
        self.fail(CodexProtocolError("Codex protocol closed"))
        self.reader.cancel()
        tasks = [self.reader, *self.handlers.values()]
        for task in tasks:
            task.cancel()
        async with asyncio.timeout(10):
            await asyncio.gather(*tasks, return_exceptions=True)
        # aclose terminates the managed process tree. Lease.release is the
        # authoritative confirmation, including when this stream is broken.
        async with asyncio.timeout(15):
            await self.stream.aclose()
