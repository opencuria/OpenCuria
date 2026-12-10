"""Server requests the host refuses or fails are denied; only failures are logged."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from apps.harness.engines.codex.protocol import (
    CodexProtocol,
    CodexRefusedRequestError,
)
from tests.support.rendered_logs import SECRET, rendered_logs


class RecordingStream:
    """A Codex stream that never receives and records what the host sends."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self.closed = asyncio.Event()

    async def receive(self) -> bytes:
        await self.closed.wait()
        return b""

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def send_eof(self) -> None:
        self.closed.set()

    async def wait_closed(self) -> int:
        return 0

    async def aclose(self) -> None:
        self.closed.set()


async def _handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
    if method == "item/tool/call":
        raise CodexRefusedRequestError(f"Stale request for {SECRET}")
    raise RuntimeError(f"host failure quoting {SECRET}")


async def test_refusals_are_denied_silently_and_failures_without_text() -> None:
    stream = RecordingStream()
    rpc = CodexProtocol(stream, _handler)
    try:
        with rendered_logs() as logs:
            await rpc._handle(1, "item/tool/call", {})
            await rpc._handle(2, "account/chatgptAuthTokens/refresh", {})
    finally:
        await rpc.close()

    replies = [json.loads(line) for line in b"".join(stream.sent).splitlines()]
    assert [reply["id"] for reply in replies] == [1, 2]
    assert all("error" in reply and "result" not in reply for reply in replies)
    (failure,) = logs.events("codex_server_request_failed")
    assert failure["method"] == "account/chatgptAuthTokens/refresh"
    logs.assert_secret_safe("codex_server_request_failed")
