"""MCP hardening at discovery and registration, against fakes.

- invalid MCP ``inputSchema`` skips the server at discovery (never a
  permissive fallback) and ``validate_mcp_args`` sets ``ToolError.tool``;
- permission action for MCP tools is the original tool name, never args;
- tool-name collisions: first server kept, colliding server skipped and
  closed, other tools still registered;
- ``normalize_call_result``: blob sizes never str() the payload.
"""

from __future__ import annotations

import uuid

import mcp.types as types
import pytest

from apps.harness.access.base import MissingAccessor, RunnerAccessorError
from apps.harness.mcp_client.connection import McpServerConnection
from apps.harness.mcp_client.discovery import (
    DiscoveredMcpTool,
    McpServerHealthError,
    McpTool,
    build_mcp_tool_title,
    check_input_schema,
)
from apps.harness.mcp_client.results import normalize_call_result
from apps.harness.mcp_client.runtime import McpRuntime
from apps.harness.tests.mcp_client.hardening_support import server_connection
from apps.harness.tests.mcp_client.support import prepared_servers
from apps.harness.tool_names import mcp_tool_name
from apps.harness.tools.invocation import (
    _action_for_registered_tool,
    _action_for_tool,
)


def _namespaced(plugin: str, server: str, tool: str) -> str:
    return mcp_tool_name(plugin, server, tool)


def _mcp_tool(namespaced: str, original: str = "echo", connection=None) -> McpTool:
    return McpTool(
        DiscoveredMcpTool(
            name=original,
            namespaced_name=namespaced,
            description="echo it",
            input_schema={"type": "object"},
            title=build_mcp_tool_title("P", "S", original),
        ),
        connection or server_connection(),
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

    McpServerConnection.open = _fake_open
    McpServerConnection.aclose = _fake_close
    try:
        prepared = PreparedPluginRuntime(snapshot=snapshot, plaintexts={plugin_id: {}})
        await runtime.setup(prepared, MissingAccessor("ws"), core_tool_names=[])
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
        McpServerConnection.open = real_open
        McpServerConnection.aclose = real_close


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

    await runtime.setup(prepared, MissingAccessor("ws"))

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


async def test_server_open_failures_skip_the_server(monkeypatch):
    """A server, runtime or workspace failure skips the server; the run goes on."""

    async def failing_open(self, accessor):
        raise RunnerAccessorError("runner offline")

    monkeypatch.setattr(McpServerConnection, "open", failing_open)
    runtime = McpRuntime(scope_enabled=False, session_host=False)
    try:
        await runtime.setup(prepared_servers("one"), MissingAccessor("ws"))
        assert [skip["server"] for skip in runtime.skipped] == ["one"]
        assert runtime.connections == []
    finally:
        await runtime.aclose()


async def test_server_open_bug_fails_the_setup(monkeypatch):
    """A programming error is not taken for an unhealthy server."""

    async def broken_open(self, accessor):
        raise TypeError("bug")

    monkeypatch.setattr(McpServerConnection, "open", broken_open)
    runtime = McpRuntime(scope_enabled=False, session_host=False)
    try:
        with pytest.raises(TypeError, match="bug"):
            await runtime.setup(prepared_servers("one"), MissingAccessor("ws"))
        assert runtime.connections == []
    finally:
        await runtime.aclose()
