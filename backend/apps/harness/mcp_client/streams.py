"""Stream shapes shared by the MCP transports."""

from __future__ import annotations

from typing import Protocol, TypeAlias

from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from mcp.shared.message import SessionMessage

#: The largest JSON-RPC message a server may send, over every transport.
MAX_MESSAGE_BYTES = 8 * 1024 * 1024

#: The SDK's ``(read, write)`` memory streams of one server session.
SessionStreams: TypeAlias = tuple[
    MemoryObjectReceiveStream[SessionMessage | Exception],
    MemoryObjectSendStream[SessionMessage],
]


class ByteStream(Protocol):
    """The workspace byte stream a transport speaks over.

    :class:`~apps.harness.access.base.WorkspaceByteStream` is the production
    implementation (a runner ``workspace:stream_*`` connection).
    """

    async def receive(self) -> bytes:
        """Return the next chunk; ``b""`` marks clean EOF."""
        ...

    async def send(self, data: bytes) -> None:
        """Write at most ``MAX_CHUNK_SIZE`` bytes."""
        ...

    async def send_eof(self) -> None:
        """Half-close the sending side."""
        ...

    async def aclose(self) -> None:
        """Close the stream."""
        ...
