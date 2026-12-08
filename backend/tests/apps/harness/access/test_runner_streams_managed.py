"""Managed stream identities and confirmed cleanup across the accessor boundary."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Any

import pytest

from apps.harness.access.base import StreamClosedError
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.access.runner_accessor import RunnerWorkspaceAccessor
from apps.harness.access.runner_streams import RunnerStreamMux
from apps.harness.access.stream_state import RunnerByteStream


class ManagedTransport:
    """Controllable runner replies, including retryable close uncertainty."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.close_result: dict[str, Any] = {"ok": True, "closed": True}
        self.close_started = asyncio.Event()
        self.close_gate: asyncio.Event | None = None

    async def emit(self, event: str, payload: dict[str, Any]) -> None:
        self.calls.append((event, payload))

    def call(
        self, event: str, payload: dict[str, Any], timeout: float | None = None
    ) -> Awaitable[dict[str, Any]]:
        """Reply like the runner; *timeout* is the remote deadline (unused)."""
        return self._reply(event, payload)

    async def _reply(self, event: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((event, payload))
        if event == "workspace:stream_close":
            self.close_started.set()
            if self.close_gate is not None:
                await self.close_gate.wait()
            return dict(self.close_result)
        return {"ok": True, **payload}


def accessor(transport: ManagedTransport) -> RunnerWorkspaceAccessor:
    return RunnerWorkspaceAccessor(
        "workspace", emit=transport.emit, call=transport.call
    )


def streams(client: RunnerWorkspaceAccessor) -> RunnerStreamMux:
    """The stream multiplexer the accessor delegates its byte streams to."""
    return client._streams


async def test_managed_owner_reaches_runner_payload() -> None:
    transport = ManagedTransport()
    client = accessor(transport)
    owner = {"lease_id": "lease", "epoch": "epoch"}
    stream = await client.open_process(ProcessStreamLaunch(["mcp"], owner=owner))
    assert transport.calls[0][1]["owner"] == owner
    assert streams(client)._byte_streams[stream.connection_id].managed
    await stream.aclose()
    assert stream.connection_id not in streams(client)._byte_streams


async def test_helper_profile_reaches_runner_with_same_owner() -> None:
    transport = ManagedTransport()
    client = accessor(transport)
    owner = {"lease_id": "lease", "epoch": "epoch"}
    stream = await client.open_process(
        ProcessStreamLaunch(["python3"], owner=owner, process_profile="helper")
    )
    payload = transport.calls[0][1]
    assert payload["owner"] == owner
    assert payload["process_profile"] == "helper"
    assert payload["env"] == {}
    assert streams(client)._byte_streams[stream.connection_id].managed
    await stream.aclose()


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"process_profile": "unknown"}, "Invalid process profile"),
        ({"process_profile": ""}, "Invalid process profile"),
        ({"process_profile": "helper"}, "managed owner"),
        (
            {
                "process_profile": "helper",
                "owner": {"lease_id": "lease", "epoch": "epoch"},
                "env": {"ANTHROPIC_API_KEY": "secret"},
            },
            "empty environment",
        ),
    ],
)
async def test_invalid_process_profile_rejected_before_rpc(kwargs, match) -> None:
    transport = ManagedTransport()
    with pytest.raises(ValueError, match=match):
        await accessor(transport).open_process(
            ProcessStreamLaunch(["python3"], **kwargs)
        )
    assert not transport.calls


@pytest.mark.parametrize(
    "result", [{"ok": True, "closed": False}, {"closed": True}, {"ok": False}]
)
async def test_uncertain_managed_close_preserves_retry_identity(
    result: dict[str, Any],
) -> None:
    transport = ManagedTransport()
    client = accessor(transport)
    stream = await client.open_process(
        ProcessStreamLaunch(["mcp"], owner={"lease_id": "lease", "epoch": "epoch"})
    )
    transport.close_result = result
    with pytest.raises(StreamClosedError, match="not confirmed"):
        await stream.aclose()
    assert stream.connection_id in streams(client)._byte_streams
    assert isinstance(stream, RunnerByteStream)
    assert not stream._closed_locally
    transport.close_result = {"ok": True, "closed": True}
    await stream.aclose()
    assert stream.connection_id not in streams(client)._byte_streams


async def test_cancelled_close_joins_rpc_before_propagating() -> None:
    transport = ManagedTransport()
    client = accessor(transport)
    stream = await client.open_process(
        ProcessStreamLaunch(["mcp"], owner={"lease_id": "lease", "epoch": "epoch"})
    )
    transport.close_gate = asyncio.Event()
    closing = asyncio.create_task(stream.aclose())
    await transport.close_started.wait()
    closing.cancel()
    await asyncio.sleep(0)
    assert not closing.done()
    transport.close_gate.set()
    with pytest.raises(asyncio.CancelledError):
        await closing
    # A cancelled caller may retry; confirmed identity remains available until then.
    await stream.aclose()
    assert stream.connection_id not in streams(client)._byte_streams


async def test_concurrent_close_is_idempotent() -> None:
    transport = ManagedTransport()
    client = accessor(transport)
    stream = await client.open_process(
        ProcessStreamLaunch(["mcp"], owner={"lease_id": "lease", "epoch": "epoch"})
    )
    await asyncio.gather(stream.aclose(), stream.aclose())
    assert sum(event == "workspace:stream_close" for event, _ in transport.calls) == 1
