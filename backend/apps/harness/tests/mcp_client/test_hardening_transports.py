"""MCP transport hardening, against fakes (no sockets, no runner).

- ``parse_mcp_http_url`` rejects userinfo/fragments and validates hosts;
  header validation rejects CRLF; TLS ``start_tls`` writes no plaintext
  before the workspace TLS relay is opened;
- stdio split multibyte chars reassemble; oversize/invalid fail the
  server without logging payload content;
- SSE OAuth factories keep their own authorization;
- opening and teardown surface real errors with sanitized excerpts.
"""

from __future__ import annotations

import json
import ssl
import uuid
from contextlib import AsyncExitStack

import anyio
import mcp.types as types
import pytest
import structlog
from mcp.shared.message import SessionMessage
from typing_extensions import override

from apps.harness.access.base import MissingAccessor, WorkspaceByteStream
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.mcp_client import connection as conn_module
from apps.harness.mcp_client.discovery import McpServerHealthError
from apps.harness.mcp_client.stdio import (
    MAX_STDIO_LINE_BYTES,
    workspace_stdio_client,
)
from apps.harness.mcp_client.transports import open_transport
from apps.harness.mcp_client.workspace_http import (
    TlsRelay,
    WorkspaceNetworkStream,
    parse_mcp_http_url,
    validate_header_items,
)
from apps.harness.tests.fakes import FakeAccessor
from apps.harness.tests.mcp_client.hardening_support import server_connection
from apps.harness.tests.mcp_client.support import ByteStreamDouble

_LAUNCH = ProcessStreamLaunch(["x"])

# -- setup exception / cancellation close ------------------------------------


# -- injected runner_factory sees MCP tools ----------------------------------


# -- HTTP URL + header validation --------------------------------------------


def test_parse_mcp_http_url_rejects_userinfo_fragment_bad_host():
    with pytest.raises(ValueError, match="userinfo"):
        parse_mcp_http_url("http://user:pass@localhost:8123/mcp")
    with pytest.raises(ValueError, match="fragment"):
        parse_mcp_http_url("http://localhost:8123/mcp#frag")
    with pytest.raises(ValueError, match="no valid host"):
        parse_mcp_http_url("http://bad host!!:8123/mcp")
    scheme, host, port, target = parse_mcp_http_url("http://localhost:8123/mcp?x=1")
    assert (scheme, host, port, target) == ("http", "localhost", 8123, "/mcp?x=1")
    # Same-origin redirect target parses to the same origin.
    origin = (scheme, host, port)
    scheme2, host2, port2, _ = parse_mcp_http_url("http://localhost:8123/other")
    assert (scheme2, host2, port2) == origin


def test_header_validation_rejects_crlf():
    with pytest.raises(ValueError, match="header value is invalid"):
        validate_header_items({"X-Ok": "bad\r\ninjected: 1"})
    with pytest.raises(ValueError, match="header name is invalid"):
        validate_header_items({"Bad\nName": "x"})
    assert validate_header_items({"X-Ok": "fine"}) == {"X-Ok": "fine"}


async def test_tls_upgrade_writes_no_plaintext_before_relay():
    events: list[tuple[str, int, bool, str | None]] = []

    class RelayStream(ByteStreamDouble):
        def __init__(self, tls: bool):
            super().__init__()
            self.tls = tls
            self.sent = bytearray()
            self.eof = False
            self.closed = False

        async def receive(self):
            await anyio.sleep(3600)
            return b""

        async def send(self, data: bytes):
            self.sent.extend(bytes(data))

        async def send_eof(self):
            self.eof = True

        async def aclose(self):
            self.closed = True

    plain = RelayStream(tls=False)
    upgraded = RelayStream(tls=True)

    class Accessor(FakeAccessor):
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
            events.append((host, port, tls, server_hostname))
            return upgraded if tls else plain

    accessor = Accessor()
    raw = await accessor.open_tcp("example.internal", 443, tls=False)
    stream = WorkspaceNetworkStream(
        raw, relay=TlsRelay(accessor, "example.internal", 443)
    )
    await stream.start_tls(
        ssl.create_default_context(), server_hostname="example.internal"
    )
    # The plain probe never saw HTTP bytes; only the TLS relay was opened.
    assert bytes(plain.sent) == b""
    assert plain.eof is True
    assert plain.closed is True
    assert events[-1] == ("example.internal", 443, True, "example.internal")
    # SNI mismatch fails closed.
    raw2 = await accessor.open_tcp("example.internal", 443, tls=False)
    stream2 = WorkspaceNetworkStream(
        raw2, relay=TlsRelay(accessor, "example.internal", 443)
    )
    with pytest.raises(RuntimeError):
        await stream2.start_tls(
            ssl.create_default_context(), server_hostname="evil.example"
        )


# -- SSE protocol over workspace streams --------------------------------------


# -- stdio: multibyte splits, oversize/invalid close --------------------------


class _ProcStream(ByteStreamDouble):
    def __init__(self, chunks: list[bytes]) -> None:
        super().__init__()
        self._chunks = list(chunks)
        self.sent: list[bytes] = []
        self.eof_sent = False
        self.closed = False

    async def receive(self) -> bytes:
        if self._chunks:
            await anyio.sleep(0.002)
            return self._chunks.pop(0)
        await anyio.sleep(3600)
        return b""

    async def send(self, data: bytes) -> None:
        self.sent.append(bytes(data))

    async def send_eof(self) -> None:
        self.eof_sent = True

    async def aclose(self) -> None:
        self.closed = True


class _ProcAccessor(FakeAccessor):
    def __init__(self, stream: _ProcStream) -> None:
        super().__init__()
        self.stream = stream

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> WorkspaceByteStream:
        return self.stream


async def test_stdio_split_multibyte_reassembled():
    body = (
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    # ensure_ascii=False keeps real multibyte bytes on the wire
                    # so chunk splits land inside UTF-8 sequences.
                    "serverInfo": {"name": "täst-✓-server", "version": "1"},
                },
            },
            ensure_ascii=False,
        ).encode("utf-8")
        + b"\n"
    )
    cut1 = body.index("täst".encode()) + 2  # inside ä (2 bytes)
    cut2 = body.index("✓".encode()) + 1  # inside ✓ (3 bytes)
    chunks = [body[:cut1], body[cut1:cut2], body[cut2:], b""]
    stream = _ProcStream(chunks)
    async with workspace_stdio_client(_ProcAccessor(stream), _LAUNCH) as (read, _):
        message = await read.receive()
        assert isinstance(message, SessionMessage)
        assert isinstance(message.message.root, types.JSONRPCResponse)
        assert message.message.root.id == 3


async def test_stdio_oversize_closes_and_logs_no_payload(caplog):
    big = b"y" * (MAX_STDIO_LINE_BYTES + 8) + b"\n"
    stream = _ProcStream([big, b""])
    with caplog.at_level("WARNING"):
        async with workspace_stdio_client(_ProcAccessor(stream), _LAUNCH) as (read, _):
            message = await read.receive()
            assert isinstance(message, Exception)
    assert "yyy" not in caplog.text
    assert "y" * 64 not in caplog.text


async def test_stdio_invalid_utf8_closes_and_logs_no_payload(caplog):
    stream = _ProcStream([b"\xff\xfe not utf8 \n", b""])
    with caplog.at_level("WARNING"):
        async with workspace_stdio_client(_ProcAccessor(stream), _LAUNCH) as (read, _):
            message = await read.receive()
            assert isinstance(message, Exception)
    assert "xff" not in caplog.text.replace("WARNING", "")


async def test_sse_oauth_factory_rejects_sdk_authorization_override(
    monkeypatch, fake_dns
):
    connection = server_connection(transport="sse", url="https://mcp.example/mcp")
    connection.oauth_credential_id = uuid.uuid4()
    connection.oauth_service_id = uuid.uuid4()

    def sse_client(*args, **kwargs):
        factory = kwargs["httpx_client_factory"]
        return factory(headers={"Authorization": "Basic attacker"})

    from mcp.client import sse

    monkeypatch.setattr(sse, "sse_client", sse_client)
    with pytest.raises(McpServerHealthError, match="Authorization header"):
        await open_transport(
            AsyncExitStack(), MissingAccessor("ws"), connection.transport_target()
        )


async def test_oauth_server_without_its_service_fails_closed(monkeypatch, fake_dns):
    """No service, no token: the server never falls back to the workspace."""
    connection = server_connection(transport="sse", url="https://mcp.example/mcp")
    connection.oauth_credential_id = uuid.uuid4()

    def sse_client(*args, **kwargs):
        raise AssertionError("no client may be built")

    from mcp.client import sse

    monkeypatch.setattr(sse, "sse_client", sse_client)
    with pytest.raises(McpServerHealthError, match="no OAuth service"):
        await open_transport(
            AsyncExitStack(), MissingAccessor("ws"), connection.transport_target()
        )


# -- open() failure diagnosis: real error, no cancel-scope masking --------


class _DeadStream(ByteStreamDouble):
    """Byte stream double whose server died before any JSON-RPC reply."""

    def __init__(self, stderr: bytes = b"") -> None:
        super().__init__("dead-beef")
        self._stderr = stderr
        self.eof_sent = False
        self.closed = False

    async def receive(self) -> bytes:
        # Server gone: stdout EOF immediately, like the 17:29 run where
        # the npx process died during initialize with 0 stdout bytes.
        return b""

    async def send(self, data: bytes) -> None:  # pragma: no cover -- no read
        raise AssertionError("no writes expected after early EOF")

    async def send_eof(self) -> None:
        self.eof_sent = True

    async def aclose(self) -> None:
        self.closed = True


class _DeadAccessor(FakeAccessor):
    """Accessor double: dead process + bounded stderr sink + diagnostics."""

    def __init__(self, stderr: bytes = b"") -> None:
        super().__init__()
        self.stream = _DeadStream(stderr)
        self._stderr = bytes(stderr)

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> WorkspaceByteStream:
        return self.stream

    def get_stream_stderr_excerpt(self, connection_id: str = "") -> str:
        from common.stream_diagnostics import sanitize_stderr_excerpt

        return sanitize_stderr_excerpt(self._stderr)

    def get_stream_diagnostics(self, connection_id: str = "") -> dict[str, object]:
        return {
            "connection_id": self.stream.connection_id,
            "closed": True,
            "close_error": None,
            "exit_code": 1,
            "stdout_bytes": 0,
            "stderr_bytes": len(self._stderr),
            "stderr_excerpt": self.get_stream_stderr_excerpt(),
        }


async def test_open_early_eof_surfaces_real_error_not_cancel_scope():
    """Regression: early-EOF must raise the init failure, never the
    ``RuntimeError: ... cancel scope`` masking seen in the 17:29 run."""
    conn = server_connection(server="pw", transport="stdio")
    accessor = _DeadAccessor(stderr=b"Error: chrome not found\n")
    with pytest.raises(McpServerHealthError) as excinfo:
        await conn.open(accessor)
    assert "initialize failed" in str(excinfo.value)
    # The chained cause is the transport failure, not a scope bug.
    chained = excinfo.value.__cause__
    assert chained is not None
    assert "cancel scope" not in f"{type(chained).__name__}: {chained}"
    assert accessor.stream.closed is True


class _ScriptedSession:
    """Minimal ClientSession double: real async CM, scripted init/tools."""

    def __init__(
        self,
        read=None,
        write=None,
        *,
        init_result: dict[str, object] | None = None,
        tools: list[types.Tool] | None = None,
    ) -> None:
        self._read = read
        self._write = write
        self._init_result = init_result or {}
        self._tools = list(tools or [])
        self.entered = False
        self.exited = False
        self.closed_as_cm = False

    async def __aenter__(self):
        self.entered = True
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self.exited = True
        self.closed_as_cm = True
        return False

    async def initialize(self):
        return types.InitializeResult(
            protocolVersion="2024-11-05",
            capabilities=types.ServerCapabilities.model_validate(
                self._init_result.get("capabilities", {})
            ),
            serverInfo=types.Implementation.model_validate(
                self._init_result.get(
                    "serverInfo", {"name": "scripted", "version": "1"}
                )
            ),
        )

    async def list_tools(self, cursor=None, *, params=None):
        return types.ListToolsResult(
            tools=list(self._tools),
            nextCursor=None,
        )


async def test_open_success_exits_timeout_scope_despite_nested_session_scope():
    """Regression: a *healthy* server must not raise the cancel-scope
    RuntimeError on the success path.

    The SDK ``ClientSession`` enters a task group (own cancel scope)
    *inside* the startup timeout scope. It stays open for the
    connection's lifetime, so naively exiting the timeout ``with``
    block trips ``RuntimeError: ... cancel scope`` even though
    initialize + discovery succeeded.
    """
    conn = server_connection(server="pw", transport="stdio")
    scripted = _ScriptedSession(
        tools=[
            types.Tool(name="shot", inputSchema={"type": "object"}),
        ]
    )
    real_session_cls = conn_module.ClientSession
    conn_module.ClientSession = lambda *a, **k: scripted
    stream = _ProcStream([b""])
    try:
        tools = await conn.open(_ProcAccessor(stream))
    finally:
        conn_module.ClientSession = real_session_cls
    assert scripted.entered is True
    assert scripted.exited is False  # session lives until aclose()
    assert conn._stack is not None
    assert [t.name for t in tools] == ["shot"]
    assert conn._stack is not None
    await conn.aclose()
    assert scripted.exited is True  # LIFO unwind closed the session
    assert conn._stack is None


async def test_stdio_teardown_excerpt_sanitized():
    """The adapter teardown carries the excerpt (redacted), never verbatim."""
    accessor = _DeadAccessor(stderr=b"Error: token=hunter2\n")
    # capture_logs restores the process-wide configuration afterwards.
    with structlog.testing.capture_logs() as logs:
        async with workspace_stdio_client(accessor, ProcessStreamLaunch(["srv"])):
            pass
    records = [repr(entry) for entry in logs]
    assert any("mcp_stdio_stderr_excerpt" in line for line in records), records
    assert not any("hunter2" in line for line in records), records
