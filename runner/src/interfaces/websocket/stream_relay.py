"""Relay of one stream's output, in order and with bounded memory."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal

from src.runtime.managed_process import ProcessOutput

#: Most raw bytes one workspace:stream_output or stream_input carries.
#: Every output chunk waits for its ACK, so file transfers need large
#: chunks; reads queued behind a pending ACK are coalesced up to it.
STREAM_OUTPUT_CHUNK = 1024 * 1024
#: The most one stream buffers behind a pending ACK before backpressure
#: reaches the guest process.
STREAM_SENDER_BYTES = 4 * 1024 * 1024
#: What a buffered chunk counts besides its bytes: there may be many tiny ones.
_CHUNK_OVERHEAD = 256
#: The output stream a ``workspace:stream_output`` chunk belongs to.
StreamName = Literal["stdout", "stderr"]


class OutputRelay:
    """Relay a stream's stdout and stderr to the backend until both end.

    Both runtime streams are pumped *concurrently* (two reader tasks): a
    stderr-only process must never block on an idle stdout, and vice versa.
    Chunks leave in arrival order via a single bounded sender queue.
    """

    def __init__(
        self,
        read: Callable[[StreamName], Awaitable[ProcessOutput]],
        send: Callable[[StreamName, ProcessOutput], Awaitable[None]],
    ) -> None:
        self._read = read
        self._send = send
        self._queue: asyncio.Queue[tuple[StreamName, ProcessOutput] | None] = (
            asyncio.Queue()
        )
        self._buffered = 0
        self._has_room = asyncio.Event()
        self._has_room.set()

    async def run(self) -> None:
        """Relay until both outputs ended and everything read is sent.

        Raises:
            Exception: What *send* raised, or what ended the reading.
        """
        readers = [
            asyncio.create_task(self._read_loop("stdout")),
            asyncio.create_task(self._read_loop("stderr")),
        ]
        sender = asyncio.create_task(self._send_loop())
        try:
            await asyncio.wait({*readers, sender}, return_when=asyncio.FIRST_EXCEPTION)
            # After a failure what was read before still reaches the backend.
            for reader in readers:
                reader.cancel()
            await sender
            for failure in await asyncio.gather(*readers, return_exceptions=True):
                if isinstance(failure, Exception):
                    raise failure
        finally:
            for task in (*readers, sender):
                task.cancel()
            await asyncio.gather(*readers, sender, return_exceptions=True)

    async def _read_loop(self, stream_name: StreamName) -> None:
        """Pump one runtime stream into the sender queue."""
        try:
            while (output := await self._read(stream_name)).data:
                while self._buffered >= STREAM_SENDER_BYTES:
                    self._has_room.clear()
                    await self._has_room.wait()
                self._queue.put_nowait((stream_name, output))
                self._buffered += len(output.data) + _CHUNK_OVERHEAD
        finally:
            self._queue.put_nowait(None)

    async def _send_loop(self) -> None:
        """Send queued chunks with ACK/backpressure; end after both EOFs.

        Same-stream chunks that queued up behind a pending ACK leave as one
        send of at most ``STREAM_OUTPUT_CHUNK`` bytes, so a burst of small
        reads costs one backend round trip instead of one per read. Nothing
        waits to batch, and arrival order across stdout/stderr is preserved.
        """
        eofs = 0
        held: tuple[StreamName, ProcessOutput] | None = None
        while held is not None or eofs < 2:
            item = held if held is not None else await self._queue.get()
            held = None
            if item is None:
                eofs += 1
                continue
            stream_name, first = item
            parts = [first.data]
            size = len(first.data)
            while size < STREAM_OUTPUT_CHUNK:
                try:
                    queued = self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if queued is None:
                    eofs += 1
                elif (
                    queued[0] == stream_name
                    and queued[1].position == first.position + size
                    and size + len(queued[1].data) <= STREAM_OUTPUT_CHUNK
                ):
                    parts.append(queued[1].data)
                    size += len(queued[1].data)
                else:
                    held = queued
                    break
            await self._send(
                stream_name, ProcessOutput(first.position, b"".join(parts))
            )
            self._buffered -= size + _CHUNK_OVERHEAD * len(parts)
            if self._buffered < STREAM_SENDER_BYTES:
                self._has_room.set()
