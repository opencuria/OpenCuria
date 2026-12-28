"""A size limit for the messages MCP servers send over HTTP.

The SDK reads a JSON body to its end and collects an event until its blank
line; how much that is only the server decides.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator

import httpx
from typing_extensions import override

from common.http_bodies import decode_in_steps

from .streams import MAX_MESSAGE_BYTES

#: Two line ends in a row (``\r\n`` is one) end an event.
_EVENT_END = re.compile(rb"(?>\r\n|\r|\n)[\r\n]")


class McpResponse(httpx.Response):
    """A response whose body, or each event of it, stays within the limit."""

    @override
    async def aiter_bytes(self, chunk_size: int | None = None) -> AsyncIterator[bytes]:
        """Yield the decoded body.

        Raises:
            httpx.ReadError: One message exceeds :data:`MAX_MESSAGE_BYTES`.
        """
        media_type = self.headers.get("content-type", "").partition(";")[0]
        has_events = media_type.strip().lower() == "text/event-stream"
        size = 0
        last = b""
        async for chunk in super().aiter_bytes(chunk_size):
            size += len(chunk)
            if has_events:
                # The end of an event may lie across two chunks.
                text = last + chunk
                for end in _EVENT_END.finditer(text):
                    size = len(text) - end.end()
                last = text[-1:]
            if size > MAX_MESSAGE_BYTES:
                raise httpx.ReadError("The MCP server's message is too large")
            yield chunk


def limit_messages(response: httpx.Response) -> McpResponse:
    """Return a transport's *response* with every message limited in size."""
    response = decode_in_steps(response)
    return McpResponse(
        status_code=response.status_code,
        headers=response.headers,
        stream=response.stream,
        extensions=response.extensions,
    )
