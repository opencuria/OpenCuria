"""Workspace stream transport tests, independent of the Claude SDK install."""

from __future__ import annotations

import asyncio
from functools import partial
from typing import Any

import pytest
from typing_extensions import override

from apps.harness.access.base import WorkspaceByteStream
from apps.harness.access.guest import LINUX_GUEST, GuestPlatform
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.engines.claude.transport import ClaudeWorkspaceTransport
from tests.apps.harness.support.fakes import FakeAccessor as WorkspaceFake


class FakeStream(WorkspaceByteStream):
    """Tiny fake byte stream recording exactly the remote interactions."""

    def __init__(self, chunks: list[bytes], exit_code: int | None = 0) -> None:
        super().__init__("workspace", "stream")
        self.chunks = list(chunks)
        self.exit_code = exit_code
        self.sent: list[bytes] = []
        self.eof = 0
        self.closed = 0

    @override
    async def receive(self) -> bytes:
        await asyncio.sleep(0)
        return self.chunks.pop(0) if self.chunks else b""

    @override
    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    @override
    async def send_eof(self) -> None:
        self.eof += 1

    @override
    async def wait_closed(self) -> int | None:
        return self.exit_code

    @override
    async def aclose(self) -> None:
        self.closed += 1


class FakeAccessor(WorkspaceFake):
    """Accessor seam for remote stream opening."""

    def __init__(self, stream: FakeStream, guest: GuestPlatform = LINUX_GUEST) -> None:
        super().__init__("workspace")
        self.stream = stream
        self.guest = guest
        self.opened: dict[str, Any] = {}

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> WorkspaceByteStream:
        owner, process_profile = launch.owner, launch.process_profile
        self.opened = {
            "command": launch.command,
            "workdir": launch.workdir,
            "env": launch.env,
            "timeout": launch.timeout,
            **({"owner": owner} if owner is not None else {}),
            **({"process_profile": process_profile} if process_profile else {}),
        }
        return self.stream


async def test_transport_frames_ndjson_across_chunks_and_bounds_writes() -> None:
    wire = b'{"type":"one"}\n{"type":"two","text":"a b"}\n'
    stream = FakeStream([wire[:11], wire[11:29], wire[29:]])
    accessor = FakeAccessor(stream)
    transport = ClaudeWorkspaceTransport(
        accessor,
        ["/opt/claude"],
        cwd="/workspace",
        env={"CLAUDE_CONFIG_DIR": "/workspace/.opencuria"},
    )
    await transport.connect()
    messages = [message async for message in transport.read_messages()]
    assert messages == [{"type": "one"}, {"type": "two", "text": "a b"}]
    assert accessor.opened["command"] == ["/opt/claude"]

    limit = WorkspaceByteStream.MAX_CHUNK_SIZE
    await transport.write("x" * (limit + 5))
    assert [len(chunk) for chunk in stream.sent] == [limit, 5]
    await transport.end_input()
    await transport.close()
    await transport.close()
    assert stream.eof == 1
    assert stream.closed == 1


async def test_transport_ignores_diagnostics_and_fails_nonzero_exit() -> None:
    stream = FakeStream([b"diagnostic\n", b'{"ok":true}\n'], exit_code=7)
    transport = ClaudeWorkspaceTransport(
        FakeAccessor(stream), ["/claude"], cwd="/workspace", env={}
    )
    await transport.connect()
    with pytest.raises(Exception, match="exited unsuccessfully"):
        assert [item async for item in transport.read_messages()] == [{"ok": True}]
    await transport.close()


async def test_cancelling_the_reader_propagates_and_leaves_closing_to_the_owner() -> (
    None
):
    waiting = asyncio.Event()

    class SilentStream(FakeStream):
        @override
        async def receive(self) -> bytes:
            if self.chunks:
                return self.chunks.pop(0)
            waiting.set()
            await asyncio.Event().wait()
            return b""

    stream = SilentStream([b'{"type":"one"}\n'])
    transport = ClaudeWorkspaceTransport(
        FakeAccessor(stream), ["/claude"], cwd="/workspace", env={}
    )
    await transport.connect()
    messages = transport.read_messages()
    assert await anext(messages) == {"type": "one"}
    reading = asyncio.ensure_future(anext(messages))
    await asyncio.wait_for(waiting.wait(), 1)

    reading.cancel()

    with pytest.raises(asyncio.CancelledError):
        await reading
    assert stream.closed == 0
    await transport.close()
    assert stream.closed == 1


def test_transport_rejects_non_object_json() -> None:
    with pytest.raises(TypeError, match="JSON object"):
        ClaudeWorkspaceTransport._parse_line("[]")


def test_transport_parses_crlf_json_line() -> None:
    assert ClaudeWorkspaceTransport._parse_line('{"type":"x"}\r') == {"type": "x"}


async def test_transport_drops_cli_keep_alive_lines() -> None:
    stream = FakeStream([b'{"type":"keep_alive"}\n{"type":"one"}\n'])
    transport = ClaudeWorkspaceTransport(
        FakeAccessor(stream), ["/claude"], cwd="/workspace", env={}
    )
    await transport.connect()
    assert [item async for item in transport.read_messages()] == [{"type": "one"}]
    await transport.close()


async def test_transport_preserves_cli_escaped_control_and_format_characters() -> None:
    """CLI 2.1.311+ JSON escaping changes wire bytes, not decoded string values."""
    wire = b'{"type":"assistant","text":"a\\u007fb\\u0085c\\u200dd"}\n'
    stream = FakeStream([wire[:19], wire[19:40], wire[40:]])
    transport = ClaudeWorkspaceTransport(
        FakeAccessor(stream), ["/claude"], cwd="/workspace", env={}
    )
    await transport.connect()
    try:
        assert [message async for message in transport.read_messages()] == [
            {"type": "assistant", "text": "a\x7fb\x85c\u200dd"}
        ]
    finally:
        await transport.close()


async def test_transport_maps_windows_mirror_paths_for_the_sdk() -> None:
    """Native Windows mirror paths resolve to the SDK's POSIX projects dir."""
    import json as _json

    from claude_agent_sdk._internal.session_store import file_path_to_session_key

    from apps.harness.access.guest import WINDOWS_GUEST

    sid = "8f3c3f0e-0f43-4d5b-8a32-6d1c7b0a9e11"
    config = "/workspace/.opencuria/harness/claude/s/config"
    frames = [
        {
            "type": "transcript_mirror",
            "filePath": "C:/workspace/.opencuria/harness/claude/s/config"
            f"\\projects\\C--workspace\\{sid}.jsonl",
            "entries": [{"type": "user"}],
        },
        {
            "type": "transcript_mirror",
            "filePath": f"D:\\elsewhere\\projects\\C--workspace\\{sid}.jsonl",
            "entries": [],
        },
        {"type": "assistant", "filePath": "C:\\workspace\\a.py"},
    ]
    wire = b"".join(_json.dumps(frame).encode() + b"\n" for frame in frames)
    accessor = FakeAccessor(FakeStream([wire]), WINDOWS_GUEST)
    transport = ClaudeWorkspaceTransport(
        accessor, ["/claude"], cwd="/workspace", env={"CLAUDE_CONFIG_DIR": config}
    )
    await transport.connect()
    mirrored, outside, other = [item async for item in transport.read_messages()]
    assert mirrored["filePath"] == f"{config}/projects/C--workspace/{sid}.jsonl"
    assert file_path_to_session_key(mirrored["filePath"], f"{config}/projects") == {
        "project_key": "C--workspace",
        "session_id": sid,
    }
    assert outside == frames[1]
    assert other == frames[2]


async def test_every_message_is_seen_before_the_sdk_gets_it() -> None:
    """Whoever counts the CLI's tasks must know one before the next hook runs."""
    stream = FakeStream([b"noise\n", b'{"n":1}\n{"n":2}\n'])
    transport = ClaudeWorkspaceTransport(
        FakeAccessor(stream), ["/claude"], cwd="/workspace", env={}
    )
    order: list[tuple[str, object]] = []

    def note(kind: str, message: dict[str, Any]) -> None:
        order.append((kind, message["n"]))

    transport.on_message = partial(note, "seen")
    await transport.connect()
    async for message in transport.read_messages():
        note("read", message)
    assert order == [("seen", 1), ("read", 1), ("seen", 2), ("read", 2)]
