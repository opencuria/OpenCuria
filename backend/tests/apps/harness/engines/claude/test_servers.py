"""OpenCuria's in-process MCP servers: managed tool names and Claude call ids."""

from __future__ import annotations

import pytest

from apps.harness.engines.claude.servers import (
    claude_code_call_id,
    managed_wire_name,
    mcp_request_metadata,
)


@pytest.mark.parametrize(
    ("raw", "wire"),
    [
        ("mcp__opencuria__shell", "shell"),
        ("mcp__opencuria_plugins__mcp_github_api_search", "mcp_github_api_search"),
        ("mcp__other__shell", None),
        ("Bash", None),
        ("mcp__opencuria", None),
    ],
)
def test_only_opencuria_served_calls_have_a_wire_name(raw, wire):
    assert managed_wire_name(raw) == wire


@pytest.mark.parametrize(
    ("extra", "call_id"),
    [
        ({"claudecode/toolUseId": "toolu_1"}, "toolu_1"),
        ({"claudecode": {"toolUseId": "toolu_2"}}, "toolu_2"),
        ({"claudeCode": {"tool_use_id": "toolu_3"}}, "toolu_3"),
        ({"claudecode": "not an object"}, ""),
        ({}, ""),
    ],
)
def test_the_call_id_is_read_from_every_metadata_spelling(extra, call_id):
    assert claude_code_call_id(extra) == call_id


def test_outside_an_mcp_request_there_is_no_metadata():
    assert mcp_request_metadata() == {}
