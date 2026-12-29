"""The SDK's typed error result, read through the workspace transport."""

from __future__ import annotations

import asyncio
import json

import pytest
from claude_agent_sdk import ResultError
from claude_agent_sdk._internal.query import Query
from typing_extensions import override

from apps.harness.access.base import WorkspaceByteStream
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.engines.claude.transport import ClaudeWorkspaceTransport
from tests.apps.harness.support.fakes import FakeAccessor

ERROR_RESULT: dict[str, object] = {
    "type": "result",
    "subtype": "error_during_execution",
    "is_error": True,
    "duration_ms": 1,
    "duration_api_ms": 1,
    "num_turns": 1,
    "session_id": "s",
    "errors": ["fixture failure"],
}


class ExitingStream(WorkspaceByteStream):
    """Replays fixed CLI output, then reports the CLI's exit code."""

    def __init__(self, lines: list[dict[str, object]], exit_code: int) -> None:
        super().__init__("workspace", "stream")
        self.chunks = [(json.dumps(line) + "\n").encode() for line in lines]
        self.exit_code = exit_code

    @override
    async def receive(self) -> bytes:
        await asyncio.sleep(0)
        return self.chunks.pop(0) if self.chunks else b""

    @override
    async def send(self, data: bytes) -> None:
        del data

    @override
    async def send_eof(self) -> None:
        return None

    @override
    async def wait_closed(self) -> int | None:
        return self.exit_code

    @override
    async def aclose(self) -> None:
        return None


class StreamAccessor(FakeAccessor):
    """Opens the given stream as the CLI process."""

    def __init__(self, stream: WorkspaceByteStream) -> None:
        super().__init__("workspace")
        self.stream = stream

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> WorkspaceByteStream:
        del launch
        return self.stream


async def _read_until_error(lines: list[dict[str, object]]) -> None:
    """Read the CLI's messages through the SDK's control protocol to the end."""
    transport = ClaudeWorkspaceTransport(
        StreamAccessor(ExitingStream(lines, exit_code=1)),
        ["/claude"],
        cwd="/workspace",
        env={},
    )
    await transport.connect()
    query = Query(transport, is_streaming_mode=False)
    await query.start()
    try:
        async for _message in query.receive_messages():
            pass
    finally:
        await query.close()
        query.close_receive_stream()


@pytest.mark.parametrize(
    "lines",
    [
        [ERROR_RESULT],
        [ERROR_RESULT, {"type": "keep_alive"}],
    ],
    ids=["exit-after-result", "keep-alive-before-exit"],
)
async def test_nonzero_exit_after_an_error_result_raises_that_result(
    lines: list[dict[str, object]],
) -> None:
    with pytest.raises(ResultError, match="fixture failure"):
        await _read_until_error(lines)


async def test_nonzero_exit_after_the_conversation_moved_on_is_a_crash() -> None:
    lines: list[dict[str, object]] = [
        ERROR_RESULT,
        {"type": "assistant", "message": {"content": []}},
    ]
    with pytest.raises(Exception, match="exited unsuccessfully") as caught:
        await _read_until_error(lines)
    assert not isinstance(caught.value, ResultError)
