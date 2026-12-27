"""Contract tests for the pinned Claude Agent SDK internals the engine relies on."""

from __future__ import annotations

from typing import Any

import pytest
from claude_agent_sdk import ClaudeSDKClient, SdkMcpTool

from apps.harness.engines.claude.sdk_internals import (
    add_sdk_server,
    build_input_schema,
    build_tool_server,
    cancel_queued_message,
    convert_tool_content,
    sanitize_project_path,
    set_mcp_servers,
    tool_error_result,
)


async def _handler(arguments: dict[str, Any]) -> dict[str, Any]:
    return {"content": []}


def test_tool_schemas_are_listed_like_the_sdk_server() -> None:
    full = {"type": "object", "properties": {"q": {"type": "string"}}}
    assert build_input_schema(SdkMcpTool("t", "d", full, _handler)) == full
    short = build_input_schema(SdkMcpTool("t", "d", {"q": str, "n": int}, _handler))
    assert short == {
        "type": "object",
        "properties": {"q": {"type": "string"}, "n": {"type": "integer"}},
        "required": ["q", "n"],
    }


def test_tool_content_and_errors_map_like_the_sdk_server() -> None:
    assert convert_tool_content(
        [
            {"type": "text", "text": "hi"},
            {"type": "image", "data": "AAAA", "mimeType": "image/png"},
            {"type": "resource", "resource": {"text": "inline"}},
            {"type": "audio", "data": "x"},
        ]
    ) == [
        {"type": "text", "text": "hi"},
        {"type": "image", "data": "AAAA", "mimeType": "image/png"},
        {"type": "text", "text": "inline"},
    ]
    error = tool_error_result("boom")
    assert error.isError is True
    assert error.content[0].model_dump()["text"] == "boom"


def test_native_paths_get_the_cli_project_key() -> None:
    assert sanitize_project_path("C:\\workspace") == "C--workspace"
    assert sanitize_project_path("/workspace/my repo") == "-workspace-my-repo"
    long = sanitize_project_path("/w/" + "x" * 400)
    assert len(long) < 260
    assert long != sanitize_project_path("/w/" + "x" * 399 + "y")


class Query:
    """The connected control protocol the SDK keeps private."""

    def __init__(self) -> None:
        self.sdk_mcp_servers: dict[str, Any] = {}
        self._sdk_mcp_bridges: dict[str, Any] = {}
        self.sent: list[dict[str, Any]] = []
        self.response: dict[str, Any] = {}

    async def _send_control_request(self, request: dict[str, Any]) -> dict[str, Any]:
        self.sent.append(request)
        return self.response


def _connected() -> tuple[ClaudeSDKClient, Query]:
    client, query = ClaudeSDKClient(), Query()
    vars(client)["_query"] = query  # stands in for connect()
    return client, query


async def test_servers_are_added_to_and_reconnected_by_a_connected_cli() -> None:
    client, query = _connected()
    instance = build_tool_server("plugins", "1.0.0", [], _never_run)
    add_sdk_server(client, "plugins", instance)
    assert query.sdk_mcp_servers == {"plugins": instance}
    assert set(query._sdk_mcp_bridges) == {"plugins"}
    servers = {"plugins": {"type": "sdk", "name": "plugins"}}
    await set_mcp_servers(client, servers)
    assert query.sent == [{"subtype": "mcp_set_servers", "servers": servers}]


async def _never_run(name: str, arguments: dict[str, Any]) -> Any:
    raise AssertionError("not called")


async def test_a_client_must_be_connected() -> None:
    client = ClaudeSDKClient()
    instance = build_tool_server("plugins", "1.0.0", [], _never_run)
    with pytest.raises(RuntimeError, match="not connected"):
        add_sdk_server(client, "plugins", instance)
    with pytest.raises(RuntimeError, match="not connected"):
        await set_mcp_servers(client, {})


@pytest.mark.parametrize(
    ("response", "kept_back"),
    [({"cancelled": True}, True), ({"cancelled": False}, False), ({}, False)],
)
async def test_a_message_is_only_taken_back_when_the_cli_says_so(
    response, kept_back
) -> None:
    client, query = _connected()
    query.response = response
    assert await cancel_queued_message(client, "u-1") is kept_back
    assert query.sent == [{"subtype": "cancel_async_message", "message_uuid": "u-1"}]
