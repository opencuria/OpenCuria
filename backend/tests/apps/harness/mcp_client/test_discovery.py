"""Tests for MCP discovery caps, namespacing, schemas, and normalization."""

from __future__ import annotations

import pytest

from apps.harness.mcp_client.discovery import (
    McpServerHealthError,
    check_name_collisions,
    validate_mcp_args,
)
from apps.harness.tool_names import (
    MAX_TOOL_NAME_LEN,
    TOOL_NAME_RE,
    mcp_tool_name,
)
from apps.harness.tools.base import ToolError, ToolRegistry
from tests.apps.harness.mcp_client.mcp_fixtures import mcp_tool


def test_tool_namespacing_deterministic_and_bounded():
    first = mcp_tool_name("my-plugin", "main-server", "do_thing")
    assert first == mcp_tool_name("my-plugin", "main-server", "do_thing")
    assert first == "mcp_my-plugin_main-server_do_thing"
    assert TOOL_NAME_RE.match(first)
    long_name = mcp_tool_name("p" * 40, "s" * 40, "t" * 40)
    assert len(long_name) <= MAX_TOOL_NAME_LEN
    assert TOOL_NAME_RE.match(long_name)
    weird = mcp_tool_name("plug in!", "srv@x", "tool with spaces & stuff")
    assert TOOL_NAME_RE.match(weird)


def test_name_collisions_fail_closed():
    with pytest.raises(McpServerHealthError):
        check_name_collisions(["mcp_a_b_c", "mcp_a_b_c"])
    with pytest.raises(McpServerHealthError):
        check_name_collisions(["mcp_a_b_c"], existing=["Read", "MCP_A_B_C"])
    check_name_collisions(["mcp_a_b_c"], existing=["read", "bash"])


def test_args_validated_against_original_schema_not_lossy():
    schema = {
        "type": "object",
        "properties": {
            "count": {"type": "integer", "minimum": 2, "maximum": 5},
            "mode": {"type": "string", "enum": ["a", "b"]},
        },
        "required": ["count"],
        "additionalProperties": False,
    }
    validate_mcp_args(schema, {"count": 3, "mode": "a"})
    with pytest.raises(ToolError):
        validate_mcp_args(schema, {"count": 9, "mode": "a"})
    with pytest.raises(ToolError):
        validate_mcp_args(schema, {"mode": "a"})
    with pytest.raises(ToolError):
        validate_mcp_args(schema, {"count": 3, "extra": 1})


def test_provider_schema_is_original_input_schema():
    tool = mcp_tool(
        "mcp_p_s_echo",
        schema={"type": "object", "properties": {"x": {"type": "integer"}}},
    )
    assert tool.permission_key == "mcp_p_s_echo"
    assert tool.title(tool.coerce_args({})) == "P / S / echo"
    assert tool.parameters_schema() == {
        "type": "object",
        "properties": {"x": {"type": "integer"}},
    }
    registry = ToolRegistry()
    registry.register(tool)
    schemas = registry.schemas()
    assert schemas[0].parameters["properties"]["x"] == {"type": "integer"}
