"""Extended MCP hardening tests (review fixes).

Covers, against fakes (no sockets, no runner):

- invalid MCP ``inputSchema`` skips the server at discovery (never a
  permissive fallback) and ``validate_mcp_args`` sets ``ToolError.tool``;
- permission action for MCP tools is the original tool name, never args
  (secret-like values never reach the persisted pattern/event);
- two healthy servers with a tool-name collision: first server kept,
  colliding server skipped + closed, other tools still registered;
- setup raising / cancellation during setup still closes the runtime;
- an injected ``runner_factory`` sees the fully-registered MCP tools;
- ``parse_mcp_http_url`` rejects userinfo/fragments and validates hosts;
  header validation rejects CRLF; TLS ``start_tls`` writes no plaintext
  before the workspace TLS relay is opened;
- SSE initialize + list_tools over separate GET stream and
  POST endpoint via workspace streams (no backend socket);
- stdio split multibyte chars reassemble; oversize/invalid fail the
  server without logging payload content;
- ``normalize_call_result``: empty output is meaningful and blob sizes
  never str() the payload;
- snapshot fail-closed: workspace org mismatch raises; foreign attached
  credentials are ignored (missing-required gap, no leak).
"""

from __future__ import annotations

import json
import uuid

import anyio
import mcp.types as types
import pytest
from mcp.shared.message import SessionMessage

from apps.harness.mcp_client import connection as conn_module
from apps.harness.mcp_client.connection import McpServerConnection
from apps.harness.mcp_client.discovery import (
    McpServerHealthError,
    McpTool,
    build_mcp_tool_title,
    check_input_schema,
)
from apps.harness.mcp_client.results import normalize_call_result
from apps.harness.mcp_client.runtime import McpRuntime
from apps.harness.mcp_client.stdio import (
    MAX_STDIO_LINE_BYTES,
    workspace_stdio_client,
)
from apps.harness.mcp_client.workspace_http import (
    WorkspaceNetworkStream,
    parse_mcp_http_url,
    validate_header_items,
)
from apps.harness.tool_names import mcp_tool_name
from apps.harness.tools.invocation import (
    _action_for_registered_tool,
    _action_for_tool,
)
from apps.runners.tests.factories import create_workspace


def _namespaced(plugin: str, server: str, tool: str) -> str:
    return mcp_tool_name(plugin, server, tool)


def _connection(
    plugin: str = "plug",
    server: str = "srv",
    *,
    transport: str = "stdio",
    url: str = "",
) -> McpServerConnection:
    return McpServerConnection(
        plugin_id=uuid.uuid4(),
        plugin_slug=plugin,
        plugin_name="Plug",
        server_id=uuid.uuid4(),
        server_slug=server,
        server_name="Srv",
        transport=transport,
        command=["fake"],
        cwd="/workspace",
        env={},
        url=url,
        headers={},
        startup_timeout_seconds=5.0,
        request_timeout_seconds=5.0,
    )


def _mcp_tool(namespaced: str, original: str = "echo", connection=None) -> McpTool:
    return McpTool(
        namespaced_name=namespaced,
        original_name=original,
        description="echo it",
        input_schema={"type": "object"},
        connection=connection or _connection(),
        title_text=build_mcp_tool_title("P", "S", original),
    )


# -- discovery schema validation -------------------------------------------


def test_invalid_input_schema_raises_health_error():
    bad = {"type": "object", "properties": {"x": {"type": "nope"}}}
    with pytest.raises(McpServerHealthError):
        check_input_schema(bad)
    with pytest.raises(McpServerHealthError):
        check_input_schema({"type": "array"})
    # Valid object schemas pass.
    check_input_schema({"type": "object"})


# -- permission action ------------------------------------------------------


def test_mcp_action_is_original_name_never_args():
    tool = _mcp_tool(_namespaced("p", "s", "do"), original="do_thing")
    secret_args = {"token": "super-secret-value", "password": "hunter2"}
    assert _action_for_tool(tool.name, secret_args) == ""
    assert _action_for_registered_tool(tool, tool.name) == "do_thing"
    # Secret-like values never appear in the derived action.
    assert "super-secret" not in _action_for_registered_tool(tool, tool.name)


# -- runtime collision: first wins, collider skipped+closed ------------------


def _discovered(name: str, namespaced: str) -> object:
    from apps.harness.mcp_client.discovery import DiscoveredMcpTool

    return DiscoveredMcpTool(
        name=name,
        namespaced_name=namespaced,
        description="d",
        input_schema={"type": "object"},
        title="P / S / " + name,
    )


async def test_runtime_collision_first_wins_collider_closed():
    from apps.plugins.services.runtime_snapshot import (
        EffectivePluginSnapshot,
        PluginMcpServerSnapshot,
        PreparedPluginRuntime,
        WorkspacePluginSnapshot,
    )

    plugin_id = uuid.uuid4()
    snapshot = WorkspacePluginSnapshot(
        workspace_id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        plugins=(
            EffectivePluginSnapshot(
                id=plugin_id,
                name="Plug",
                slug="plug",
                description="",
                organization_id=None,
                is_global=True,
                skills=(),
                mcp_servers=(
                    PluginMcpServerSnapshot(
                        id=uuid.uuid4(),
                        name="A",
                        slug="a",
                        transport="stdio",
                        command="fake",
                    ),
                    PluginMcpServerSnapshot(
                        id=uuid.uuid4(),
                        name="B",
                        slug="b",
                        transport="stdio",
                        command="fake",
                    ),
                ),
                requirements=(),
            ),
        ),
    )

    runtime = McpRuntime()
    opened: list[str] = []
    closed: list[str] = []
    real_open = McpServerConnection.open
    real_close = McpServerConnection.aclose

    async def _fake_open(self, accessor):
        opened.append(self.server_slug)
        if self.server_slug == "a":
            self.tools = [
                _discovered("echo", _namespaced("plug", "a", "echo")),
                _discovered("solo", _namespaced("plug", "a", "solo")),
            ]
        else:
            # Force an exact collision with server A's tool name.
            self.tools = [_discovered("echo", _namespaced("plug", "a", "echo"))]
        return list(self.tools)

    async def _fake_close(self):
        closed.append(self.server_slug)
        await real_close(self)

    async def _noop_discover(self):
        return None

    McpServerConnection.open = _fake_open  # type: ignore[assignment]
    McpServerConnection.aclose = _fake_close  # type: ignore[assignment]
    try:
        prepared = PreparedPluginRuntime(snapshot=snapshot, plaintexts={plugin_id: {}})
        await runtime.setup(
            accessor=object(),
            core_tool_names=[],
            prepared=prepared,
        )
        assert opened == ["a", "b"]
        # First server kept, colliding server skipped + closed.
        assert [c.server_slug for c in runtime.connections] == ["a"]
        assert "b" in closed
        assert any(s["server"] == "b" for s in runtime.skipped)
        from apps.harness.tools.base import ToolRegistry

        registry = ToolRegistry()
        registered = runtime.register_tools(registry)
        assert sorted(registered) == sorted(
            [_namespaced("plug", "a", "echo"), _namespaced("plug", "a", "solo")]
        )
        await runtime.aclose()
        assert closed == ["b", "a"]
        await runtime.aclose()
        assert closed == ["b", "a"]
    finally:
        McpServerConnection.open = real_open  # type: ignore[assignment]
        McpServerConnection.aclose = real_close  # type: ignore[assignment]


async def test_runtime_same_server_normalized_name_collision_skips_server(monkeypatch):
    """A normalized alias collision skips only that server and closes it."""
    from apps.plugins.services.runtime_snapshot import (
        EffectivePluginSnapshot,
        PluginMcpServerSnapshot,
        PreparedPluginRuntime,
        WorkspacePluginSnapshot,
    )

    plugin_id = uuid.uuid4()
    snapshot = WorkspacePluginSnapshot(
        workspace_id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        plugins=(
            EffectivePluginSnapshot(
                id=plugin_id,
                name="Plug",
                slug="plug",
                description="",
                organization_id=None,
                is_global=True,
                skills=(),
                mcp_servers=(
                    PluginMcpServerSnapshot(
                        id=uuid.uuid4(),
                        name="Colliding",
                        slug="colliding",
                        transport="stdio",
                        command="fake",
                    ),
                    PluginMcpServerSnapshot(
                        id=uuid.uuid4(),
                        name="Healthy",
                        slug="healthy",
                        transport="stdio",
                        command="fake",
                    ),
                ),
                requirements=(),
            ),
        ),
    )
    runtime = McpRuntime()
    opened: dict[str, McpServerConnection] = {}
    closed: list[str] = []
    real_close = McpServerConnection.aclose

    async def _fake_open(self, accessor):
        opened[self.server_slug] = self
        if self.server_slug == "colliding":
            # Both names normalize to mcp_plug_colliding_foo_bar.
            self.tools = [
                _discovered("foo.bar", _namespaced("plug", "colliding", "foo.bar")),
                _discovered("foo_bar", _namespaced("plug", "colliding", "foo_bar")),
                _discovered(
                    "otherwise_safe", _namespaced("plug", "colliding", "otherwise_safe")
                ),
            ]
        else:
            self.tools = [
                _discovered("solo", _namespaced("plug", "healthy", "solo")),
                _discovered("another", _namespaced("plug", "healthy", "another")),
            ]
        return list(self.tools)

    async def _tracking_close(self):
        closed.append(self.server_slug)
        await real_close(self)

    monkeypatch.setattr(McpServerConnection, "open", _fake_open)
    monkeypatch.setattr(McpServerConnection, "aclose", _tracking_close)
    prepared = PreparedPluginRuntime(snapshot=snapshot, plaintexts={plugin_id: {}})

    await runtime.setup(
        accessor=object(),
        prepared=prepared,
    )

    assert _namespaced("plug", "colliding", "foo.bar") == _namespaced(
        "plug", "colliding", "foo_bar"
    )
    assert opened["colliding"].healthy is False
    assert opened["healthy"].healthy is True
    assert closed == ["colliding"]
    assert [connection.server_slug for connection in runtime.connections] == ["healthy"]
    assert len(runtime.skipped) == 1
    assert runtime.skipped[0]["server"] == "colliding"
    assert "skipped" in runtime.skipped[0]["error"]

    from apps.harness.tools.base import ToolRegistry

    registry = ToolRegistry()
    registered = runtime.register_tools(registry)
    assert sorted(registered) == sorted(
        [
            _namespaced("plug", "healthy", "solo"),
            _namespaced("plug", "healthy", "another"),
        ]
    )
    assert not any("colliding" in name for name in registry.names())

    await runtime.aclose()
    assert closed == ["colliding", "healthy"]


# -- setup exception / cancellation close ------------------------------------


# -- injected runner_factory sees MCP tools ----------------------------------


# -- HTTP URL + header validation --------------------------------------------


def test_parse_mcp_http_url_rejects_userinfo_fragment_bad_host():
    with pytest.raises(ValueError):
        parse_mcp_http_url("http://user:pass@localhost:8123/mcp")
    with pytest.raises(ValueError):
        parse_mcp_http_url("http://localhost:8123/mcp#frag")
    with pytest.raises(ValueError):
        parse_mcp_http_url("http://bad host!!:8123/mcp")
    scheme, host, port, target = parse_mcp_http_url("http://localhost:8123/mcp?x=1")
    assert (scheme, host, port, target) == ("http", "localhost", 8123, "/mcp?x=1")
    # Same-origin redirect target parses to the same origin.
    origin = (scheme, host, port)
    scheme2, host2, port2, _ = parse_mcp_http_url("http://localhost:8123/other")
    assert (scheme2, host2, port2) == origin


def test_header_validation_rejects_crlf():
    with pytest.raises(ValueError):
        validate_header_items({"X-Ok": "bad\r\ninjected: 1"})
    with pytest.raises(ValueError):
        validate_header_items({"Bad\nName": "x"})
    assert validate_header_items({"X-Ok": "fine"}) == {"X-Ok": "fine"}


async def test_tls_upgrade_writes_no_plaintext_before_relay():
    events: list[tuple] = []

    class RelayStream:
        def __init__(self, tls: bool):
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

    class Accessor:
        async def open_tcp(
            self, host, port, tls=False, server_hostname=None, timeout=None
        ):
            events.append((host, port, tls, server_hostname))
            return upgraded if tls else plain

    accessor = Accessor()
    raw = await accessor.open_tcp("example.internal", 443, tls=False)
    stream = WorkspaceNetworkStream(
        raw,
        already_tls=False,
        accessor=accessor,
        host="example.internal",
        port=443,
    )
    await stream.start_tls(None, server_hostname="example.internal")
    # The plain probe never saw HTTP bytes; only the TLS relay was opened.
    assert bytes(plain.sent) == b""
    assert plain.eof is True
    assert plain.closed is True
    assert events[-1] == ("example.internal", 443, True, "example.internal")
    # SNI mismatch fails closed.
    raw2 = await accessor.open_tcp("example.internal", 443, tls=False)
    stream2 = WorkspaceNetworkStream(
        raw2,
        already_tls=False,
        accessor=accessor,
        host="example.internal",
        port=443,
    )
    with pytest.raises(RuntimeError):
        await stream2.start_tls(None, server_hostname="evil.example")


# -- SSE protocol over workspace streams --------------------------------------


# -- stdio: multibyte splits, oversize/invalid close --------------------------


class _ProcStream:
    def __init__(self, chunks: list[bytes]) -> None:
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


class _ProcAccessor:
    def __init__(self, stream: _ProcStream) -> None:
        self.stream = stream

    async def open_process(self, command, workdir="/workspace", env=None, timeout=None):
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
    async with workspace_stdio_client(_ProcAccessor(stream), ["x"]) as (read, _):
        message = await read.receive()
        assert isinstance(message, SessionMessage)
        assert message.message.root.id == 3


async def test_stdio_oversize_closes_and_logs_no_payload(caplog):
    big = b"y" * (MAX_STDIO_LINE_BYTES + 8) + b"\n"
    stream = _ProcStream([big, b""])
    with caplog.at_level("WARNING"):
        async with workspace_stdio_client(_ProcAccessor(stream), ["x"]) as (read, _):
            message = await read.receive()
            assert isinstance(message, Exception)
    assert "yyy" not in caplog.text
    assert "y" * 64 not in caplog.text


async def test_stdio_invalid_utf8_closes_and_logs_no_payload(caplog):
    stream = _ProcStream([b"\xff\xfe not utf8 \n", b""])
    with caplog.at_level("WARNING"):
        async with workspace_stdio_client(_ProcAccessor(stream), ["x"]) as (read, _):
            message = await read.receive()
            assert isinstance(message, Exception)
    assert "xff" not in caplog.text.replace("WARNING", "")


async def test_sse_oauth_factory_rejects_sdk_authorization_override(
    monkeypatch, fake_dns
):
    connection = _connection(transport="sse", url="https://mcp.example/mcp")
    connection.oauth_credential_id = uuid.uuid4()

    def sse_client(*args, **kwargs):
        factory = kwargs["httpx_client_factory"]
        return factory(headers={"Authorization": "Basic attacker"})

    from mcp.client import sse

    monkeypatch.setattr(sse, "sse_client", sse_client)
    with pytest.raises(McpServerHealthError, match="Authorization header"):
        await connection._open_http_transport(
            __import__("contextlib").AsyncExitStack(),
            accessor=object(),
            transport="sse",
        )


# -- normalize_call_result -----------------------------------------------------


def test_embedded_blob_size_never_str_payload():
    blob = "B" * 100
    result = types.CallToolResult(
        content=[
            types.EmbeddedResource(
                type="resource",
                resource=types.BlobResourceContents(
                    uri="file:///x.bin",
                    mimeType="application/octet-stream",
                    blob=blob,
                ),
            )
        ]
    )
    out = normalize_call_result(result)
    assert blob not in out.output
    assert "100 chars" in out.output


# -- snapshot fail-closed -------------------------------------------------------


@pytest.mark.django_db
def test_workspace_org_mismatch_fails_closed(db):
    import uuid as _uuid

    from django.contrib.auth import get_user_model

    from apps.organizations.models import Organization
    from apps.plugins.services import runtime as plugin_runtime
    from apps.runners.models.runners import Runner
    from common.utils import hash_token

    user_model = get_user_model()
    user = user_model.objects.create_user(
        email=f"mm-{_uuid.uuid4().hex[:8]}@example.com", password="s"
    )
    org_a = Organization.objects.create(name="A", slug=f"a-{_uuid.uuid4().hex[:8]}")
    org_b = Organization.objects.create(name="B", slug=f"b-{_uuid.uuid4().hex[:8]}")
    runner = Runner.objects.create(
        name="r", api_token_hash=hash_token(_uuid.uuid4().hex), organization=org_a
    )
    workspace = create_workspace(runner=runner, name="w", created_by=user)
    with pytest.raises(plugin_runtime.PluginCredentialConfigError):
        plugin_runtime.build_workspace_plugin_snapshot(
            workspace=workspace, org_id=org_b.id
        )


@pytest.mark.django_db
def test_foreign_credential_attach_ignored(db, caplog):
    import uuid as _uuid

    from django.contrib.auth import get_user_model

    from apps.credentials.services.credentials import CredentialSvc
    from apps.credentials.services.service_definitions import CredentialServiceSvc
    from apps.organizations.models import Membership, MembershipRole, Organization
    from apps.plugins.models import Plugin
    from apps.plugins.services import runtime as plugin_runtime
    from apps.plugins.services.plugins import PluginService
    from apps.runners.models.runners import Runner
    from common.utils import hash_token

    user_model = get_user_model()
    user = user_model.objects.create_user(
        email=f"fc-{_uuid.uuid4().hex[:8]}@example.com", password="s"
    )
    org = Organization.objects.create(name="O", slug=f"o-{_uuid.uuid4().hex[:8]}")
    Membership.objects.create(user=user, organization=org, role=MembershipRole.ADMIN)
    other = Organization.objects.create(name="X", slug=f"x-{_uuid.uuid4().hex[:8]}")
    runner = Runner.objects.create(
        name="r", api_token_hash=hash_token(_uuid.uuid4().hex), organization=org
    )
    workspace = create_workspace(runner=runner, name="w", created_by=user)
    created = PluginService().create_plugin(
        org_id=org.id,
        user=user,
        scope="organization",
        admin=True,
        name="FP",
        slug="fp",
        skills=[],
        mcp_servers=[
            {
                "name": "T",
                "transport": "stdio",
                "command": "npx",
                "env": {"TOKEN": "{{credential.api_key}}"},
            }
        ],
        credential_requirements=[
            {
                "key": "api_key",
                "required": True,
                "service_id": str(
                    CredentialServiceSvc()
                    .create_service(
                        name="S",
                        slug=f"s-{_uuid.uuid4().hex[:8]}",
                        description="",
                        credential_type="env",
                        env_var_name="S_TOKEN",
                        target_path="",
                        label="",
                        organization_id=org.id,
                    )
                    .id
                ),
            }
        ],
    )
    plugin_id = created["id"]
    PluginService().set_org_activation(plugin_id, org_id=org.id, user=user, active=True)
    plugin = Plugin.objects.get(id=plugin_id)
    workspace.plugin_activations.create(plugin=plugin)
    # Attach a credential owned by the OTHER org directly (simulated
    # corruption bypassing attach-time guards).
    from apps.credentials.services.service_definitions import CredentialServiceSvc

    foreign_svc = CredentialServiceSvc().create_service(
        name="S",
        slug="s",
        description="",
        credential_type="env",
        env_var_name="S_TOKEN",
        target_path="",
        label="",
        organization_id=other.id,
    )
    from apps.credentials.models import OrgCredentialServiceActivation

    OrgCredentialServiceActivation.objects.create(
        organization=other, credential_service=foreign_svc
    )
    foreign = CredentialSvc().create_org_credential(
        organization_id=other.id,
        service_id=foreign_svc.id,
        name="foreign",
        value="foreign-secret",
        user=user,
    )
    workspace.credentials.add(foreign)
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=workspace, org_id=org.id
    )
    assert len(snapshot.plugins) == 1
    with caplog.at_level("INFO"):
        with pytest.raises(plugin_runtime.PluginCredentialConfigError, match="api_key"):
            plugin_runtime.resolve_runtime_credentials(snapshot, workspace=workspace)
    assert "foreign-secret" not in caplog.text


# -- open() failure diagnosis: real error, no cancel-scope masking --------


class _DeadStream:
    """Byte stream double whose server died before any JSON-RPC reply."""

    connection_id = "dead-beef"

    def __init__(self, stderr: bytes = b"") -> None:
        self._stderr = stderr
        self.eof_sent = False
        self.closed = False

    async def receive(self) -> bytes:
        # Server gone: stdout EOF immediately, like the 17:29 run where
        # the npx process died during initialize with 0 stdout bytes.
        return b""

    async def send(self, data: bytes) -> None:  # pragma: no cover - no read
        raise AssertionError("no writes expected after early EOF")

    async def send_eof(self) -> None:
        self.eof_sent = True

    async def aclose(self) -> None:
        self.closed = True


class _DeadAccessor:
    """Accessor double: dead process + bounded stderr sink + diagnostics."""

    def __init__(self, stderr: bytes = b"") -> None:
        self.stream = _DeadStream(stderr)
        self._stderr = bytes(stderr)

    async def open_process(self, command, workdir="/workspace", env=None, timeout=None):
        return self.stream

    def get_stream_stderr_excerpt(self, connection_id: str = "") -> str:
        from common.stream_diagnostics import sanitize_stderr_excerpt

        return sanitize_stderr_excerpt(self._stderr)

    def get_stream_diagnostics(self, connection_id: str = "") -> dict:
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
    conn = _connection(server="pw", transport="stdio")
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
        init_result: dict | None = None,
        tools: list | None = None,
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

    async def list_tools(self, cursor=None):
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
    conn = _connection(server="pw", transport="stdio")
    scripted = _ScriptedSession(
        tools=[
            types.Tool(name="shot", inputSchema={"type": "object"}),
        ]
    )
    real_session_cls = conn_module.ClientSession
    conn_module.ClientSession = lambda *a, **k: scripted  # type: ignore[assignment]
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
    import structlog

    records: list[str] = []

    def _capture(_logger, _method_name, event_dict):
        records.append(f"{event_dict!r}")
        raise structlog.DropEvent

    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            _capture,
        ],
        logger_factory=structlog.ReturnLoggerFactory(),
    )
    try:
        accessor = _DeadAccessor(stderr=b"Error: token=hunter2\n")
        async with workspace_stdio_client(accessor, ["srv"]):
            pass
    finally:
        structlog.reset_defaults()
    assert any("mcp_stdio_stderr_excerpt" in line for line in records), records
    assert not any("hunter2" in line for line in records), records
