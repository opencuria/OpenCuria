"""Bursts of notifications keep their order and their bounds."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from apps.harness.engines.codex import protocol
from apps.harness.engines.codex.protocol import (
    CodexEventBufferError,
    CodexProtocol,
)
from tests.apps.harness.engines.codex.codex_fixtures import (
    QueueStream,
    no_server_requests,
)


async def test_notification_burst_preserves_order_and_services_auth_rpc() -> None:
    """A slow event consumer cannot block correlated replies or auth callbacks."""
    stream = QueueStream()

    async def refresh(method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert method == "account/chatgptAuthTokens/refresh"
        return {"refreshed": True}

    rpc = CodexProtocol(stream, refresh)
    request = asyncio.create_task(rpc.request("account/read", {}))
    try:
        sent = await stream.output.get()
        events = [
            {"method": "item/agentMessage/delta", "params": {"delta": str(index)}}
            for index in range(1024)
        ]
        frames = [
            *events,
            {"id": "refresh", "method": "account/chatgptAuthTokens/refresh"},
            {"id": sent["id"], "result": {"ok": True}},
        ]
        await stream.input.put(
            b"".join(json.dumps(frame).encode() + b"\n" for frame in frames)
        )
        assert await asyncio.wait_for(request, 1) == {"ok": True}
        assert await asyncio.wait_for(stream.output.get(), 1) == {
            "id": "refresh",
            "result": {"refreshed": True},
        }
        for expected in events:
            assert await asyncio.wait_for(rpc.event(), 1) == expected
        assert rpc.queued_bytes == 0
        assert rpc.failure is None
    finally:
        await rpc.close()
        await asyncio.gather(request, return_exceptions=True)


@pytest.mark.parametrize("limit", ["count", "bytes"])
async def test_notification_overflow_retains_safe_failure_reason(
    monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    """Both buffer ceilings fail pending RPCs with the actual bounded cause."""
    monkeypatch.setattr(protocol, "MAX_EVENTS", 2)
    monkeypatch.setattr(protocol, "MAX_QUEUE_BYTES", 256)
    stream = QueueStream()
    rpc = CodexProtocol(stream, no_server_requests)
    request = asyncio.create_task(rpc.request("account/read", {}))
    try:
        await stream.output.get()
        event = {
            "method": "item/agentMessage/delta",
            "params": {"delta": "private-payload" * (32 if limit == "bytes" else 1)},
        }
        frames = [event] * (3 if limit == "count" else 1)
        await stream.input.put(
            b"".join(json.dumps(frame).encode() + b"\n" for frame in frames)
        )
        reason = "queue overflow" if limit == "count" else "byte limit"
        with pytest.raises(CodexEventBufferError, match=reason):
            await asyncio.wait_for(request, 1)
        assert "private-payload" not in str(rpc.failure)
        assert rpc.events.qsize() <= 2
        assert rpc.queued_bytes <= 256
    finally:
        await rpc.close()
        await asyncio.gather(request, return_exceptions=True)
