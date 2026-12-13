"""MCP tool names: deterministic, provider-safe and at most 64 characters."""

from __future__ import annotations

import pytest

from apps.harness.tool_names import TOOL_NAME_RE, mcp_tool_name, slugify_tool_part


@pytest.mark.parametrize(
    ("value", "slug"),
    [
        ("Git Hub", "Git_Hub"),
        ("  a.b/c  ", "a_b_c"),
        ("__x__", "x"),
        ("!!!", "fb"),
        ("", "fb"),
    ],
)
def test_parts_keep_only_safe_characters(value, slug):
    assert slugify_tool_part(value, fallback="fb") == slug


def test_short_names_read_naturally():
    assert (
        mcp_tool_name("github", "api", "create_issue") == "mcp_github_api_create_issue"
    )
    assert mcp_tool_name("", "", "") == "mcp_plugin_server_tool"


def test_long_names_are_cut_with_a_stable_hash():
    long_tool = "list_" + "very_long_" * 10 + "items"
    first = mcp_tool_name("plugin", "server", long_tool)
    assert first == mcp_tool_name("plugin", "server", long_tool)
    assert len(first) <= 64
    assert TOOL_NAME_RE.match(first)
    assert first.startswith("mcp_plugin_server_list_very_long_")
    other = mcp_tool_name("plugin", "server", long_tool + "2")
    assert other != first


def test_long_plugin_and_server_slugs_are_trimmed_but_the_tool_survives():
    name = mcp_tool_name("p" * 60, "s" * 60, "search")
    assert len(name) <= 64
    assert TOOL_NAME_RE.match(name)
    assert name.startswith("mcp_ppp")
    assert "_search_" in name


def test_names_that_differ_only_in_unsafe_characters_stay_apart():
    first = mcp_tool_name("p", "s", "a" * 70 + ".x")
    second = mcp_tool_name("p", "s", "a" * 70 + "/x")
    assert first != second
