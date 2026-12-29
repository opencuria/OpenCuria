"""Tests for runner workspace stream handlers."""

from __future__ import annotations

import asyncio
import base64
import tempfile
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from socketio.exceptions import BadNamespaceError
from socketio.exceptions import TimeoutError as SocketIOTimeoutError
from typing_extensions import override

from src.config import RunnerSettings
from src.interfaces.websocket import connection, streams
from src.interfaces.websocket.interface import WebSocketInterface
from src.models import WorkspaceInfo
from src.runtime.base import ProcessHandle
from src.service import WorkspaceService
from tests.support.interface import make_interface
from tests.support.runtime import SilentStreamRuntime


class BlockingStreamRuntime(SilentStreamRuntime):
    """Stream transport double whose output stays open until the close."""

    def __init__(self) -> None:
        super().__init__()
        self.reading = asyncio.Event()
        self.closed = asyncio.Event()

    @override
    async def process_read(
        self, handle: ProcessHandle, stream: str = "stdout", size: int = 65536
    ) -> bytes:
        self.reading.set()
        await self.closed.wait()
        return b""

    @override
    async def process_close(self, handle: ProcessHandle) -> bool | None:
        self.closed.set()
        return await super().process_close(handle)


def _emitted(interface: WebSocketInterface) -> AsyncMock:
    """Return the emit mock :func:`_setup` installed on the client."""
    emit = interface._sio.emit
    assert isinstance(emit, AsyncMock)
    return emit


def _called(interface: WebSocketInterface) -> AsyncMock:
    """Return the call (emit with ACK) mock installed on the client."""
    call = interface._sio.call
    assert isinstance(call, AsyncMock)
    return call


def _notices(interface: WebSocketInterface) -> list[dict[str, object]]:
    """Return the ends the backend was told of, repeated ones included."""
    return [
        call.args[1]
        for call in _called(interface).await_args_list
        if call.args[0] == "workspace:stream_closed"
    ]


def _setup(runtime: SilentStreamRuntime | None = None):
    runtime = runtime or SilentStreamRuntime()
    service = WorkspaceService(
        runtime=runtime, settings=RunnerSettings(state_dir=tempfile.mkdtemp())
    )
    ws_id = uuid.uuid4()
    service.registry._cache[ws_id] = WorkspaceInfo(
        workspace_id=ws_id,
        instance_id="instance-1",
        status="running",
    )
    interface = make_interface(service, RunnerSettings(state_dir=tempfile.mkdtemp()))
    interface._sio.emit = AsyncMock()
    interface._sio.call = AsyncMock(return_value={"ok": True})
    handlers = interface._sio.handlers["/"]
    return service, runtime, ws_id, interface, handlers


class StreamHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_close_ack_preserves_unverified_and_error_results(self) -> None:
        svc, _rt, ws_id, interface, handlers = _setup()
        svc.streams.stream_close = AsyncMock(return_value={"closed": False})
        payload = {"workspace_id": str(ws_id), "connection_id": "close-test"}
        result = await handlers["workspace:stream_close"](payload)
        assert result == {**payload, "ok": True, "closed": False}
        svc.streams.stream_close.side_effect = RuntimeError("unverified")
        result = await handlers["workspace:stream_close"](payload)
        assert result == {
            **payload,
            "ok": False,
            "closed": False,
            "error": "unverified",
        }
        _emitted(interface).assert_not_awaited()

    async def test_natural_eof_does_not_confirm_unverified_termination(self) -> None:
        svc, _rt, ws_id, interface, handlers = _setup()
        svc.streams.stream_close = AsyncMock(return_value={"closed": False})
        await handlers["workspace:stream_start"](
            {
                "workspace_id": str(ws_id),
                "connection_id": "eof-unverified",
                "kind": "process",
                "command": ["true"],
            }
        )
        task = interface._running_tasks.get("stream:eof-unverified")
        if task:
            await task
        notices = _notices(interface)
        assert notices
        assert not notices[-1]["closed"]
        assert "unverified" in str(notices[-1]["error"])

    async def test_start_process_returns_ack(self) -> None:
        _svc, _rt, ws_id, interface, handlers = _setup()
        result = await handlers["workspace:stream_start"](
            {
                "connection_id": "c1",
                "workspace_id": str(ws_id),
                "kind": "process",
                "command": ["my-mcp", "--stdio"],
                "workdir": "/workspace",
                "env": {"A": "b"},
            }
        )
        assert result["ok"]
        assert result["connection_id"] == "c1"
        _emitted(interface).assert_not_awaited()

    async def test_start_tells_which_tcp_streams_need_no_process(self) -> None:
        _svc, runtime, ws_id, _if, handlers = _setup()
        start = {
            "workspace_id": str(ws_id),
            "kind": "tcp",
            "host": "localhost",
            "port": 80,
        }
        relayed = await handlers["workspace:stream_start"](
            {**start, "connection_id": "t1"}
        )
        with patch.object(
            runtime, "open_tcp", AsyncMock(return_value=ProcessHandle("i", object()))
        ):
            connected = await handlers["workspace:stream_start"](
                {**start, "connection_id": "t2"}
            )
        assert (relayed["ok"], relayed["direct"]) == (True, False)
        assert (connected["ok"], connected["direct"]) == (True, True)

    async def test_a_repeated_start_gets_the_stream_of_the_first(self) -> None:
        svc, runtime, ws_id, _if, handlers = _setup(BlockingStreamRuntime())
        payload = {
            "connection_id": "dup",
            "workspace_id": str(ws_id),
            "kind": "process",
            "command": ["sleep", "1"],
        }
        with patch.object(
            runtime, "spawn_process", wraps=runtime.spawn_process
        ) as spawned:
            first, second = await asyncio.gather(
                handlers["workspace:stream_start"](payload),
                handlers["workspace:stream_start"](payload),
            )
        assert (first["ok"], first.get("resumed")) == (True, None)
        assert (second["ok"], second["resumed"]) == (True, True)
        assert spawned.await_count == 1
        svc.registry._cache[uuid.UUID(int=9)] = WorkspaceInfo(
            uuid.UUID(int=9), "other", "running"
        )
        foreign = await handlers["workspace:stream_start"](
            {**payload, "workspace_id": str(uuid.UUID(int=9))}
        )
        assert not foreign["ok"]
        assert "Duplicate" in foreign["error"]

    async def test_a_start_repeated_after_the_end_starts_nothing(self) -> None:
        _svc, runtime, ws_id, interface, handlers = _setup()
        payload = {
            "connection_id": "over",
            "workspace_id": str(ws_id),
            "kind": "process",
            "command": ["true"],
        }
        with patch.object(
            runtime, "spawn_process", wraps=runtime.spawn_process
        ) as spawned:
            await handlers["workspace:stream_start"](payload)
            await interface._running_tasks["stream:over"]
            repeated = await handlers["workspace:stream_start"](payload)
        assert (repeated["ok"], repeated["resumed"]) == (True, True)
        assert spawned.await_count == 1
        assert len(_notices(interface)) == 1

    async def test_start_unknown_kind_rejected(self) -> None:
        _svc, _rt, ws_id, _if, handlers = _setup()
        result = await handlers["workspace:stream_start"](
            {
                "connection_id": "k1",
                "workspace_id": str(ws_id),
                "kind": "mcp",
            }
        )
        assert not result["ok"]

    async def test_off_contract_calls_are_refused_on_arrival_with_their_echo(
        self,
    ) -> None:
        """No stream service call sees a payload the contract does not allow."""
        svc, _rt, ws_id, _if, handlers = _setup()
        start = {
            "connection_id": "c9",
            "workspace_id": str(ws_id),
            "kind": "process",
        }
        refusals = [
            ("workspace:stream_start", {**start, "command": "ls"}, "command"),
            ("workspace:stream_start", {**start, "kind": "tcp", "port": "22"}, "port"),
            ("workspace:stream_start", {**start, "env": {"A": 1}}, "env.A"),
            ("workspace:stream_input", {**start, "data": 7}, "data"),
            ("workspace:stream_close", {**start, "eof": "yes"}, "eof"),
        ]
        with patch.object(svc.streams, "stream_start_process") as started:
            for event, payload, field in refusals:
                result = await handlers[event](payload)
                assert result["ok"] is False
                assert result["connection_id"] == "c9"
                assert result["workspace_id"] == str(ws_id)
                assert field in result["error"]
            started.assert_not_called()
        nameless = await handlers["workspace:stream_close"]([1, 2])
        assert nameless == {
            "ok": False,
            "connection_id": "",
            "workspace_id": "",
            "error": nameless["error"],
            "closed": False,
        }

    async def test_input_validates_base64_and_workspace(self) -> None:
        _svc, _rt, ws_id, _if, handlers = _setup()
        await handlers["workspace:stream_start"](
            {
                "connection_id": "i1",
                "workspace_id": str(ws_id),
                "kind": "process",
                "command": ["cat"],
            }
        )
        good = base64.b64encode(b"hello").decode()
        result = await handlers["workspace:stream_input"](
            {
                "connection_id": "i1",
                "workspace_id": str(ws_id),
                "data": good,
            }
        )
        assert result["ok"]
        bad = await handlers["workspace:stream_input"](
            {
                "connection_id": "i1",
                "workspace_id": str(ws_id),
                "data": "!!!not-base64!!!",
            }
        )
        assert not bad["ok"]
        mismatch = await handlers["workspace:stream_input"](
            {
                "connection_id": "i1",
                "workspace_id": str(uuid.uuid4()),
                "data": good,
            }
        )
        assert (mismatch["ok"], mismatch["closed"]) == (False, True)
        empty = await handlers["workspace:stream_input"](
            {
                "connection_id": "i1",
                "workspace_id": str(ws_id),
                "data": "",
                "sequence": 1,
            }
        )
        assert empty["error"] == "data must be non-empty base64"
        assert "closed" not in empty
        oversize = base64.b64encode(b"x" * (1024 * 1024 + 1)).decode()
        too_big = await handlers["workspace:stream_input"](
            {
                "connection_id": "i1",
                "workspace_id": str(ws_id),
                "data": oversize,
            }
        )
        assert not too_big["ok"]

    async def test_close_eof_half_close(self) -> None:
        _svc, _rt, ws_id, _if, handlers = _setup()
        await handlers["workspace:stream_start"](
            {
                "connection_id": "e1",
                "workspace_id": str(ws_id),
                "kind": "process",
                "command": ["cat"],
            }
        )
        result = await handlers["workspace:stream_close"](
            {
                "connection_id": "e1",
                "workspace_id": str(ws_id),
                "eof": True,
            }
        )
        assert result["ok"]
        assert result.get("eof")

    async def test_output_uses_ack_call_and_closed_event(self) -> None:
        _svc, _rt, ws_id, interface, handlers = _setup()
        await handlers["workspace:stream_start"](
            {
                "connection_id": "o1",
                "workspace_id": str(ws_id),
                "kind": "process",
                "command": ["cat"],
            }
        )
        # Pump task runs in background; give it a chance to hit EOF and
        # emit workspace:stream_closed.
        pump = interface._running_tasks.get("stream:o1")
        assert pump is not None
        await asyncio.wait_for(pump, timeout=5)
        [closed] = _notices(interface)
        assert closed == {
            "connection_id": "o1",
            "workspace_id": str(ws_id),
            "closed": True,
            "exit_code": 0,
        }

    async def test_disconnect_preserves_streams(self) -> None:
        _svc, _rt, ws_id, _interface, handlers = _setup()
        await handlers["workspace:stream_start"](
            {
                "connection_id": "d1",
                "workspace_id": str(ws_id),
                "kind": "process",
                "command": ["sleep", "5"],
            }
        )
        assert "d1" in _svc.streams._streams
        await handlers["disconnect"]()
        assert "d1" in _svc.streams._streams
        await _svc.streams.detach_all()

    async def test_cancelled_pump_emits_plain_close_no_error(self) -> None:
        """Cancelled pump task cleans up silently (no spurious error)."""
        _svc, _rt, ws_id, interface, handlers = _setup()
        await handlers["workspace:stream_start"](
            {
                "connection_id": "c1",
                "workspace_id": str(ws_id),
                "kind": "process",
                "command": ["sleep", "30"],
            }
        )
        pump = interface._running_tasks.get("stream:c1")
        assert pump is not None
        assert pump is not None
        # Full close path via the real handler: it pops + cancels the
        # pump, then closes the session. The close handler itself
        # returns ok (it never emits stream_closed — the pump does that
        # on natural EOF or genuine errors only). A cancelled pump must
        # NOT emit "stream output ACK timed out".
        result = await handlers["workspace:stream_close"](
            {"connection_id": "c1", "workspace_id": str(ws_id)}
        )
        assert result.get("ok")
        assert _notices(interface) == []

    async def test_full_close_mid_relay_answers_in_its_ack_without_a_notice(
        self,
    ) -> None:
        """The close ACK carries the evidence; RunnerStreamMux.close reads only it."""
        runtime = BlockingStreamRuntime()
        _svc, _rt, ws_id, interface, handlers = _setup(runtime)
        await handlers["workspace:stream_start"](
            {
                "connection_id": "c1",
                "workspace_id": str(ws_id),
                "kind": "process",
                "command": ["sleep", "30"],
            }
        )
        pump = interface._running_tasks["stream:c1"]
        await asyncio.wait_for(runtime.reading.wait(), 1)

        result = await asyncio.wait_for(
            handlers["workspace:stream_close"](
                {"connection_id": "c1", "workspace_id": str(ws_id)}
            ),
            1,
        )

        assert result == {
            "ok": True,
            "connection_id": "c1",
            "workspace_id": str(ws_id),
            "closed": True,
        }
        assert pump.cancelled()
        assert runtime.closed.is_set()
        assert "stream:c1" not in interface._running_tasks
        assert _notices(interface) == []


class StreamPumpConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_stderr_only_process_does_not_block(self) -> None:
        """A stderr-only process must still deliver output (no stdout block)."""
        _svc, _rt, ws_id, interface, handlers = _setup()

        # Fake runtime: stdout is EOF immediately, stderr has data.
        pending = [b"err-line"]

        async def _read(
            handle: ProcessHandle, stream: str = "stdout", size: int = 65536
        ) -> bytes:
            if stream == "stderr":
                if pending:
                    return pending.pop(0)
                return b""
            return b""

        _rt.process_read = _read
        await handlers["workspace:stream_start"](
            {
                "connection_id": "so1",
                "workspace_id": str(ws_id),
                "kind": "process",
                "command": ["noisy-stderr"],
            }
        )
        pump = interface._running_tasks.get("stream:so1")
        assert pump is not None
        await asyncio.wait_for(pump, timeout=10)
        # Output chunks go through sio.call (ACK/backpressure); the final
        # close notice goes through sio.emit.
        stderr_calls = [
            c
            for c in _called(interface).await_args_list
            if c.args[0] == "workspace:stream_output"
            and c.args[1].get("stream") == "stderr"
        ]
        assert stderr_calls, "stderr-only output was never emitted"
        payload = stderr_calls[0].args[1]
        assert base64.b64decode(payload["data"]) == b"err-line"

    async def test_eof_half_close_keeps_pump_alive(self) -> None:
        """workspace:stream_close eof=True must NOT cancel the output pump."""
        _svc, _rt, ws_id, interface, handlers = _setup()
        await handlers["workspace:stream_start"](
            {
                "connection_id": "eo1",
                "workspace_id": str(ws_id),
                "kind": "process",
                "command": ["cat"],
            }
        )
        pump_before = interface._running_tasks.get("stream:eo1")
        assert pump_before is not None
        result = await handlers["workspace:stream_close"](
            {
                "connection_id": "eo1",
                "workspace_id": str(ws_id),
                "eof": True,
            }
        )
        assert result["ok"]
        assert result.get("eof")
        # Pump still registered and not done: full close cancels, EOF doesn't.
        pump_after = interface._running_tasks.get("stream:eo1")
        assert pump_before is pump_after
        assert pump_after is not None
        assert not pump_after.done()
        # Session still live (only stdin was half-closed).
        assert "eo1" in _svc.streams._streams
        pump_after.cancel()
        with __import__("contextlib").suppress(asyncio.CancelledError):
            await pump_after

    async def test_natural_eof_removes_session_no_double_cancel(self) -> None:
        """Natural EOF reads exit code then removes/closes the session."""
        _svc, _rt, ws_id, interface, handlers = _setup()
        await handlers["workspace:stream_start"](
            {
                "connection_id": "ne1",
                "workspace_id": str(ws_id),
                "kind": "process",
                "command": ["true"],
            }
        )
        pump = interface._running_tasks.get("stream:ne1")
        assert pump is not None
        await asyncio.wait_for(pump, timeout=10)
        # Session removed and closed exactly once; task key popped.
        assert "ne1" not in _svc.streams._streams
        assert "stream:ne1" not in interface._running_tasks
        assert [notice["connection_id"] for notice in _notices(interface)] == ["ne1"]

    async def test_output_nobody_wants_closes_the_stream_without_a_notice(
        self,
    ) -> None:
        """A backend that does not know the stream needs no report of its end."""
        svc, rt, ws_id, interface, handlers = _setup(BlockingStreamRuntime())
        assert isinstance(rt, BlockingStreamRuntime)
        read = rt.process_read
        pending = [b"data"]

        async def _read(
            handle: ProcessHandle, stream: str = "stdout", size: int = 65536
        ) -> bytes:
            if pending and stream == "stdout":
                return pending.pop(0)
            return await read(handle, stream, size)

        rt.process_read = _read
        interface._sio.call = AsyncMock(return_value={"ok": False, "closed": True})
        await handlers["workspace:stream_start"](
            {
                "connection_id": "na1",
                "workspace_id": str(ws_id),
                "kind": "process",
                "command": ["yes"],
            }
        )
        pump = interface._running_tasks.get("stream:na1")
        assert pump is not None
        await asyncio.wait_for(pump, timeout=10)
        assert "na1" not in svc.streams._streams
        assert rt.closed.is_set()
        assert _notices(interface) == []

    async def test_output_is_repeated_until_the_backend_takes_it(self) -> None:
        """Refusals, timeouts and broken connections lose and double nothing."""
        _svc, rt, ws_id, interface, handlers = _setup()
        pending = [b"one", b"two"]

        async def _read(
            handle: ProcessHandle, stream: str = "stdout", size: int = 65536
        ) -> bytes:
            return pending.pop(0) if pending and stream == "stdout" else b""

        answers: list[object] = [
            {"ok": False, "error": "unavailable"},
            None,
            SocketIOTimeoutError(),
            BadNamespaceError("/ is not a connected namespace."),
        ]
        sent: list[tuple[str, object, object]] = []

        async def _call(event: str, payload: dict[str, object], timeout: float):
            sent.append((event, payload.get("position"), payload.get("data")))
            answer = answers.pop(0) if answers else {"ok": True}
            if isinstance(answer, Exception):
                raise answer
            return answer

        rt.process_read = _read
        interface._sio.call = AsyncMock(side_effect=_call)
        with patch.object(connection, "_FIRST_RETRY", 0.001):
            await handlers["workspace:stream_start"](
                {
                    "connection_id": "rp1",
                    "workspace_id": str(ws_id),
                    "kind": "process",
                    "command": ["yes"],
                }
            )
            await asyncio.wait_for(interface._running_tasks["stream:rp1"], timeout=10)
        output = [
            (position, data)
            for event, position, data in sent
            if event == "workspace:stream_output"
        ]
        assert len(output) >= 5
        assert len(set(output)) <= 2
        assert output[:5] == [output[0]] * 5
        taken = dict(output)
        assert b"".join(
            base64.b64decode(str(data)) for _, data in sorted(taken.items())
        ) == (b"onetwo")
        assert sent[-1][0] == "workspace:stream_closed"

    async def test_a_reconnect_repeats_a_call_at_once(self) -> None:
        """Neither the lost acknowledgement nor the pause is waited for."""
        _svc, _rt, ws_id, interface, handlers = _setup()
        asked = asyncio.Event()
        refused = asyncio.Event()

        async def _unanswered(*_args: object, **_options: object) -> None:
            asked.set()
            await asyncio.Event().wait()

        async def _refused(*_args: object, **_options: object) -> dict[str, bool]:
            refused.set()
            return {"ok": False}

        interface._sio.call = AsyncMock(side_effect=_unanswered)
        with patch.object(connection, "_FIRST_RETRY", 60):
            await handlers["workspace:stream_start"](
                {
                    "connection_id": "rc1",
                    "workspace_id": str(ws_id),
                    "kind": "process",
                    "command": ["true"],
                }
            )
            pump = interface._running_tasks["stream:rc1"]
            await asyncio.wait_for(asked.wait(), 5)
            await handlers["disconnect"]()
            interface._sio.call = AsyncMock(side_effect=_refused)
            interface._connection_ready()
            await asyncio.wait_for(refused.wait(), 5)
            interface._sio.call = AsyncMock(return_value={"ok": True})
            await asyncio.sleep(0)
            interface._connection_ready()
            await asyncio.wait_for(pump, 5)
        assert len(_notices(interface)) == 1

    async def test_a_stream_without_an_owner_waits_only_so_long(self) -> None:
        svc, _rt, ws_id, interface, handlers = _setup()
        interface._sio.call = AsyncMock(return_value=None)
        with (
            patch.object(connection, "_FIRST_RETRY", 0.001),
            patch.object(streams, "_UNOWNED_PATIENCE", 0.05),
        ):
            await handlers["workspace:stream_start"](
                {
                    "connection_id": "un1",
                    "workspace_id": str(ws_id),
                    "kind": "process",
                    "command": ["true"],
                }
            )
            await asyncio.wait_for(interface._running_tasks["stream:un1"], 5)
        assert svc.streams._streams == {}


class StreamPumpCoalescingTests(unittest.IsolatedAsyncioTestCase):
    """Chunks queued behind a pending ACK share one backend round trip."""

    async def _run_pump(
        self, interface, handlers, ws_id, connection_id: str
    ) -> list[tuple[str, bytes]]:
        await handlers["workspace:stream_start"](
            {
                "connection_id": connection_id,
                "workspace_id": str(ws_id),
                "kind": "process",
                "command": ["agent-cli"],
            }
        )
        pump = interface._running_tasks.get(f"stream:{connection_id}")
        assert pump is not None
        await asyncio.wait_for(pump, timeout=10)
        return [
            (c.args[1]["stream"], base64.b64decode(c.args[1]["data"]))
            for c in _called(interface).await_args_list
            if c.args[0] == "workspace:stream_output"
        ]

    @staticmethod
    def _gate_first_ack(interface, released: asyncio.Event) -> None:
        """Hold the first ACK until *released*, then ACK immediately."""

        async def _call(event, payload, timeout=None):
            await released.wait()
            return {"ok": True}

        interface._sio.call = AsyncMock(side_effect=_call)

    async def test_backlog_is_sent_in_one_round_trip(self) -> None:
        _svc, rt, ws_id, interface, handlers = _setup()
        lines = [b'{"type":"stream_event","n":%d}\n' % n for n in range(100)]
        stdout_done = asyncio.Event()
        pending = list(lines)

        async def _read(
            handle: ProcessHandle, stream: str = "stdout", size: int = 65536
        ) -> bytes:
            if stream == "stdout":
                if pending:
                    return pending.pop(0)
                stdout_done.set()
            return b""

        rt.process_read = _read
        self._gate_first_ack(interface, stdout_done)

        emitted = await self._run_pump(interface, handlers, ws_id, "co1")

        # One ACK may already be in flight; everything queued behind it
        # leaves together instead of costing 99 more round trips.
        assert len(emitted) <= 2
        assert {stream for stream, _ in emitted} == {"stdout"}
        assert b"".join(data for _, data in emitted) == b"".join(lines)

    async def test_coalescing_keeps_chunk_limit_and_stream_order(self) -> None:
        _svc, rt, ws_id, interface, handlers = _setup()
        big = 640 * 1024
        stdout_chunks = [b"a1", b"a2", b"b" * big, b"c" * big, b"d1"]
        stdout_progress = asyncio.Event()
        stderr_queued = asyncio.Event()
        stdout_done = asyncio.Event()
        reads = {"stdout": 0, "stderr": 0}

        async def _read(
            handle: ProcessHandle, stream: str = "stdout", size: int = 65536
        ) -> bytes:
            count = reads[stream]
            reads[stream] = count + 1
            if stream == "stderr":
                if count == 0:
                    # Arrive strictly after a1/a2 and before the big chunks.
                    await stdout_progress.wait()
                    return b"err"
                stderr_queued.set()
                return b""
            if count == 2:
                stdout_progress.set()
                await stderr_queued.wait()
            if count < len(stdout_chunks):
                return stdout_chunks[count]
            stdout_done.set()
            return b""

        rt.process_read = _read
        self._gate_first_ack(interface, stdout_done)

        emitted = await self._run_pump(interface, handlers, ws_id, "co2")

        for _stream, data in emitted:
            assert len(data) <= 1024 * 1024
        assert b"".join(
            data for stream, data in emitted if stream == "stdout"
        ) == b"".join(stdout_chunks)
        streams = [stream for stream, _ in emitted]
        assert streams.count("stderr") == 1
        err_at = streams.index("stderr")
        before = b"".join(data for _, data in emitted[:err_at])
        assert before == b"a1a2"
        # The two 640 KiB chunks cannot share one 1 MiB emit; the small
        # tail queued behind the second one rides along with it.
        assert [data for _, data in emitted[err_at + 1 :]] == [
            b"b" * big,
            b"c" * big + b"d1",
        ]
