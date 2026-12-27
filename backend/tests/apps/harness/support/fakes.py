"""Network-free fakes shared by the harness tests."""

from __future__ import annotations

import io
import json
from collections.abc import AsyncIterator, Awaitable
from typing import Any

from PIL import Image
from typing_extensions import override

from apps.harness.access.base import (
    ExecResult,
    RunnerAccessorError,
    WorkspaceAccessor,
    WorkspaceByteStream,
)
from apps.harness.access.file_types import DirEntry, FileContent
from apps.harness.access.process_launch import (
    BackgroundProcessLaunch,
    ProcessStreamLaunch,
)
from apps.harness.access.runner_accessor import route_harness_result
from apps.harness.providers.base import (
    ChatOptions,
    Delta,
    LLMMessage,
    ProviderAdapter,
    ToolSchema,
    Usage,
)
from apps.runners.models.runners import Runner
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.stream_transport import StreamTransportService
from apps.runners.services.infra.runner_transport import RunnerTransportService


def make_image(size: tuple[int, int] = (1, 1), *, image_format: str = "PNG") -> bytes:
    """Return a complete decodable image instead of a magic-byte stub."""
    output = io.BytesIO()
    Image.new("RGB", size, "white").save(output, format=image_format)
    return output.getvalue()


TINY_PNG = make_image()


def message_text(message: LLMMessage) -> str:
    """Return the plain-text content of a provider message the test expects."""
    assert isinstance(message.content, str)
    return message.content


def text_step(text: str, usage: Usage | None = None) -> list[Delta]:
    """One provider step that answers with ``text``."""
    return [Delta(text=text, usage=usage or Usage(1, 1, 2))]


def tool_step(
    tool: str,
    args: dict[str, Any],
    *,
    call_id: str = "call-1",
    text: str = "",
    usage: Usage | None = None,
) -> list[Delta]:
    """One provider step that calls ``tool`` once with ``args``."""
    return [
        Delta(
            text=text,
            tool_calls=(
                {
                    "index": 0,
                    "id": call_id,
                    "name": tool,
                    "arguments": json.dumps(args),
                },
            ),
            usage=usage or Usage(2, 3, 5),
        )
    ]


async def drop_emit(event: str, data: dict[str, Any]) -> None:
    """Frontend emitter that discards every event."""


class FakeProvider(ProviderAdapter):
    """Scripted provider: one canned step per call, then ``final``.

    Records the offered tools and the messages of every call.
    """

    name = "fake"

    def __init__(
        self,
        steps: list[list[Delta]] | None = None,
        *,
        final: list[Delta] | None = None,
    ) -> None:
        self._steps = [list(step) for step in steps or ()]
        self.final = (
            list(final)
            if final is not None
            else [Delta(text="done", usage=Usage(0, 0, 0))]
        )
        self.calls: list[dict[str, Any]] = []
        self.messages: list[list[LLMMessage]] = []

    async def chat_stream(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions | None = None,
    ) -> AsyncIterator[Delta]:
        """Yield the next canned step, or ``final`` once the script is used up."""
        self.calls.append(
            {
                "model": model,
                "tools": [tool.name for tool in tools],
                "tool_choice": None if opts is None else opts.tool_choice,
            }
        )
        self.messages.append(list(messages))
        for delta in self._steps.pop(0) if self._steps else self.final:
            yield delta


class FakeAccessor(WorkspaceAccessor):
    """In-memory WorkspaceAccessor for tool tests (no network)."""

    def __init__(
        self,
        workspace_id: str = "ws-1",
        *,
        files: dict[str, bytes] | None = None,
        error: Exception | None = None,
        exec_result: ExecResult | None = None,
        desktop_result: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(workspace_id)
        self.files: dict[str, bytes] = dict(files or {})
        self.error = error
        self.exec_result = exec_result
        self.desktop_result = desktop_result
        self.written: dict[str, bytes] = {}
        self.exec_calls: list[tuple[Any, ...]] = []
        self.desktop_calls: list[tuple[Any, ...]] = []
        self.processes: dict[str, dict[str, Any]] = {}

    def _maybe_fail(self) -> None:
        if self.error is not None:
            raise self.error

    def _desktop_payload(
        self, action: str, args: dict[str, Any] | None
    ) -> dict[str, Any]:
        if self.desktop_result is not None:
            return dict(self.desktop_result)
        run_id = str((args or {}).get("run_id") or "run")
        recording = f"/workspace/.opencuria/computeruse/{run_id}/session.mp4"
        payloads: dict[str, dict[str, Any]] = {
            "binding": {
                "ok": True,
                "display": ":1",
                "xauthority": "/root/.Xauthority",
                "epoch": "epoch",
            },
            "hold": {
                "ok": True,
                "display": ":1",
                "port": 5900,
                "viewer": False,
                "computer_use": True,
            },
            "release": {
                "ok": True,
                "stopped": True,
                "process_alive": False,
                "viewer_held": False,
                "computer_use_active": False,
            },
            "record_start": {"ok": True, "path": recording, "run_id": run_id},
            "record_stop": {"ok": True, "path": recording},
        }
        if action == "record_start":
            self.files[recording] = b"fake-mp4"
        return payloads.get(action, {"ok": True})

    def exec_wait(
        self,
        command,
        workdir="/workspace",
        env=None,
        timeout=None,
    ) -> Awaitable[ExecResult]:
        """Return the canned result or run a tiny fake shell."""
        return self._exec(command, workdir)

    async def _exec(self, command: list[str] | str, workdir: str) -> ExecResult:
        self._maybe_fail()
        self.exec_calls.append((command, workdir))
        if self.exec_result is not None:
            return self.exec_result
        text = command if isinstance(command, str) else " ".join(command)
        if "rg --files" in text or text.startswith("find "):
            return ExecResult(exit_code=0, stdout="\n".join(sorted(self.files)))
        if "rg " in text or "grep " in text:
            return ExecResult(exit_code=0, stdout="")
        return ExecResult(exit_code=0, stdout="ok")

    async def read_file(self, path: str, max_size: int | None = None) -> FileContent:
        """Read from the in-memory file map."""
        self._maybe_fail()
        if path not in self.files:
            raise RunnerAccessorError(f"read_file failed: not found {path}")
        content = self.files[path]
        limit = len(content) if max_size is None else max_size
        return FileContent(
            content=content[:limit], size=len(content), truncated=len(content) > limit
        )

    async def read_file_no_follow(self, path: str, max_size=None) -> FileContent:
        """Media-read counterpart for the in-memory fake (no symlinks exist)."""
        return await self.read_file(path, max_size)

    async def write_file(self, path: str, content: bytes, mode=0o644) -> None:
        """Write into the in-memory file map."""
        self._maybe_fail()
        self.files[path] = bytes(content)
        self.written[path] = bytes(content)

    async def list_dir(self, path: str) -> list[DirEntry]:
        """List files with the given prefix."""
        self._maybe_fail()
        prefix = path.rstrip("/") + "/"
        return [
            DirEntry(name=full[len(prefix) :], path=full, is_dir=False, size=len(data))
            for full, data in sorted(self.files.items())
            if full.startswith(prefix) and "/" not in full[len(prefix) :]
        ]

    def desktop_action(
        self,
        action: str,
        args: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Awaitable[dict[str, Any]]:
        """Return the canned desktop action result."""
        return self._desktop_action(action, args, timeout)

    async def _desktop_action(
        self, action: str, args: dict[str, Any] | None, deadline: float | None
    ) -> dict[str, Any]:
        self._maybe_fail()
        self.desktop_calls.append((action, args, deadline))
        return self._desktop_payload(action, args or {})

    def _restarted(self, record: dict[str, Any], **changes: Any) -> dict[str, Any]:
        run_count = int(record.get("run_count") or 1) + 1
        record.update(
            {
                **changes,
                "pid": 1234 + run_count,
                "log_path": (
                    "/workspace/.opencuria/processes/"
                    f"{record['process_id']}_r{run_count}.log"
                ),
                "status": "running",
                "exit_code": None,
                "run_count": run_count,
            }
        )
        return dict(record)

    async def process_start(self, launch: BackgroundProcessLaunch) -> dict[str, Any]:
        """Return a canned started-process record (upsert by name and kind)."""
        self._maybe_fail()
        command, workdir, session_id = launch.command, launch.workdir, launch.session_id
        name = (launch.name or "").strip()
        kind = (launch.kind or "persistent").strip().lower() or "persistent"
        if kind == "temp" and not (session_id or "").strip():
            raise RunnerAccessorError("process_start failed: session required")
        owner = session_id if kind == "temp" else None
        for record in self.processes.values():
            same_owner = str(record.get("session_id") or "") == str(owner or "")
            if (
                record.get("kind") == kind
                and same_owner
                and (name and record.get("name") == name)
            ):
                return self._restarted(record, command=command, workdir=workdir)
        process_id = f"proc-{len(self.processes) + 1}"
        record = {
            "process_id": process_id,
            "workspace_id": self.workspace_id,
            "name": name,
            "command": command,
            "workdir": workdir,
            "pid": 1234,
            "log_path": f"/workspace/.opencuria/processes/{process_id}.log",
            "status": "running",
            "exit_code": None,
            "run_count": 1,
            "kind": kind,
            "session_id": owner,
        }
        self.processes[process_id] = record
        return dict(record)

    async def process_list(
        self, *, session_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Return canned process records (own temps + persistent)."""
        self._maybe_fail()
        return [
            dict(record)
            for record in self.processes.values()
            if not session_id
            or record.get("kind") != "temp"
            or str(record.get("session_id") or "") == session_id
        ]

    def _resolve(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Resolve a canned record by id or exact name (temp scoped)."""
        key = (process_id or "").strip()
        unknown = RunnerAccessorError(f"process lookup failed: unknown process {key}")
        if key in self.processes:
            record = self.processes[key]
            if (
                record.get("kind") == "temp"
                and session_id is not None
                and str(record.get("session_id") or "") != session_id
            ):
                raise unknown
            return record
        named = [r for r in self.processes.values() if r.get("name") == key]
        own_temp = [
            r
            for r in named
            if session_id is not None
            and r.get("kind") == "temp"
            and str(r.get("session_id") or "") == session_id
        ]
        persistent = [r for r in named if r.get("kind") != "temp"]
        if own_temp or persistent:
            return (own_temp or persistent)[0]
        if named and session_id is None:
            return named[0]
        raise unknown

    async def process_get(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Return one canned process record (id or name)."""
        self._maybe_fail()
        return dict(self._resolve(process_id, session_id=session_id))

    async def process_stop(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Mark a canned process record stopped (id or name)."""
        self._maybe_fail()
        record = self._resolve(process_id, session_id=session_id)
        record.update(status="exited", exit_code=0)
        return dict(record)

    async def process_restart(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Restart a canned record: run_count+1, new pid/log (id or name)."""
        self._maybe_fail()
        return self._restarted(self._resolve(process_id, session_id=session_id))

    async def process_delete(self, process_id: str) -> dict[str, Any]:
        """Delete a canned record (id or name)."""
        self._maybe_fail()
        record = self._resolve(process_id)
        self.processes.pop(record["process_id"])
        return {"process_id": record["process_id"], "deleted": True}

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> WorkspaceByteStream:
        """Not supported by the in-memory fake (no runner transport)."""
        raise NotImplementedError("FakeAccessor does not support open_process")

    @override
    async def open_tcp(
        self,
        host: str,
        port: int,
        *,
        tls: bool = False,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> WorkspaceByteStream:
        """Not supported by the in-memory fake (no runner transport)."""
        raise NotImplementedError("FakeAccessor does not support open_tcp")


class MediaAccessor(FakeAccessor):
    """Small accessor fake that records and bounds explicit reads."""

    def __init__(self, files: dict[str, bytes] | None = None) -> None:
        super().__init__("workspace-test")
        self.files = files or {}
        self.reads: list[tuple[str, int | None]] = []
        self.no_follow_reads: list[tuple[str, int | None]] = []

    @override
    async def read_file_no_follow(
        self, path: str, max_size: int | None = None
    ) -> FileContent:
        """Record safe media reads and delegate the fake file payload."""
        self.no_follow_reads.append((path, max_size))
        return await self.read_file(path, max_size=max_size)

    @override
    async def read_file(self, path: str, max_size: int | None = None) -> FileContent:
        self.reads.append((path, max_size))
        if path not in self.files:
            raise FileNotFoundError(path)
        content = self.files[path]
        original_size = len(content)
        if max_size is not None:
            content = content[:max_size]
        return FileContent(
            content=content,
            size=original_size,
            truncated=len(content) < original_size,
            mime="application/octet-stream",
        )


class _RecordingRunnerTransport(RunnerTransportService):
    """Harness emits of a recording runner service; replies like a runner."""

    def __init__(self, recorder: RecordingRunnerService) -> None:
        self.recorder = recorder

    @override
    async def emit_harness_event(
        self, runner: Runner, event: Any, payload: Any
    ) -> None:
        self.recorder.emitted.append((str(runner.sid), event, payload))
        route_harness_result(
            {
                "request_id": payload["request_id"],
                "workspace_id": payload["workspace_id"],
                "entries": [
                    {
                        "name": "a.txt",
                        "path": "/workspace/a.txt",
                        "is_dir": False,
                        "size": 1,
                    }
                ],
            }
        )

    @override
    async def deliver(
        self, runner: Runner, event: Any, data: Any, *, ack_timeout: float
    ) -> None:
        self.recorder.delivered.append((str(runner.sid), event, data))


class _RecordingStreamTransport(StreamTransportService):
    """Stream control calls of a recording runner service (always acked)."""

    def __init__(self, recorder: RecordingRunnerService) -> None:
        self.recorder = recorder

    @override
    async def call_stream_event(
        self, runner: Runner, event: Any, payload: Any, ack_timeout: float | None = None
    ) -> dict[str, Any]:
        self.recorder.called.append((str(runner.sid), event, payload))
        return {"ok": True}


class RecordingRunnerService(RunnerService):
    """Runner service for create_harness_accessor tests that records its calls."""

    def __init__(self) -> None:
        super().__init__()
        self.emitted: list[tuple[str, str, dict[str, Any]]] = []
        self.called: list[tuple[str, str, dict[str, Any]]] = []
        self.delivered: list[tuple[str, str, dict[str, Any]]] = []
        self.runner_transport = _RecordingRunnerTransport(self)
        self.stream_transport = _RecordingStreamTransport(self)


def parallel_tool_step(
    calls: list[tuple[str, dict[str, Any], str]],
) -> list[Delta]:
    """One provider step that calls each ``(tool, args, call_id)`` in parallel."""
    return [
        Delta(
            tool_calls=tuple(
                {
                    "index": index,
                    "id": call_id,
                    "name": name,
                    "arguments": json.dumps(args),
                }
                for index, (name, args, call_id) in enumerate(calls)
            ),
            usage=Usage(2, 3, 5, 0.01),
        )
    ]


def tool_exchange(
    content: Any, *, call_id: str = "t1", tool: str = "read", arguments: str = "{}"
) -> list[LLMMessage]:
    """An assistant tool call followed by the tool result ``content``."""
    return [
        LLMMessage(
            role="assistant",
            content=None,
            tool_calls=[{"id": call_id, "name": tool, "arguments": arguments}],
        ),
        LLMMessage(role="tool", content=content, tool_call_id=call_id),
    ]
