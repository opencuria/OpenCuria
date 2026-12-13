"""Tests for the in-process MCP server whose tool list changes mid-run."""

from __future__ import annotations

from typing import Any

from claude_agent_sdk import SdkMcpTool
from mcp.types import ToolAnnotations

from apps.harness.engines.claude.sdk_server import DynamicSdkServer
from apps.harness.engines.claude.servers import SERVER_NAME
from tests.support.rendered_logs import SECRET, rendered_logs

SCHEMA = {
    "type": "object",
    "properties": {"path": {"type": "string"}},
    "required": ["path"],
}


def _tool(
    name: str,
    answer: dict[str, Any] | Exception | None = None,
    *,
    description: str = "Read a file.",
    calls: list[dict[str, Any]] | None = None,
) -> SdkMcpTool[Any]:
    async def handler(arguments: dict[str, Any]) -> dict[str, Any]:
        if calls is not None:
            calls.append(arguments)
        if isinstance(answer, Exception):
            raise answer
        return answer or {"content": [{"type": "text", "text": "ok"}]}

    return SdkMcpTool(
        name,
        description,
        SCHEMA,
        handler,
        annotations=ToolAnnotations(readOnlyHint=True),
    )


def test_the_listed_tools_follow_the_definitions() -> None:
    server = DynamicSdkServer()
    assert server.name == SERVER_NAME
    assert server.config["type"] == "sdk"
    assert server.config["name"] == SERVER_NAME
    assert server.tool_names == []
    assert server.set_tools([_tool("read"), _tool("grep")]) is True
    assert server.tool_names == ["read", "grep"]
    listed = server._wire_tools[0]
    assert listed.inputSchema == SCHEMA
    assert listed.annotations == ToolAnnotations(readOnlyHint=True)


def test_only_real_changes_are_reported() -> None:
    server = DynamicSdkServer("plugins")
    wire = server._wire_tools
    assert server.set_tools([_tool("read")]) is True
    assert server.set_tools([_tool("read")]) is False
    assert server.set_tools([_tool("read", description="Read better.")]) is True
    assert server.set_tools([]) is True
    # The CLI lists the same list object; it is replaced in place.
    assert server._wire_tools is wire
    assert wire == []


async def test_calls_run_the_current_definition() -> None:
    calls: list[dict[str, Any]] = []
    server = DynamicSdkServer()
    server.set_tools([_tool("read", calls=calls)])
    result = await server._run("read", {"path": "/workspace/a"})
    assert result.isError is False
    assert [block.model_dump(exclude_none=True) for block in result.content] == [
        {"type": "text", "text": "ok"}
    ]
    assert calls == [{"path": "/workspace/a"}]
    server.set_tools([])
    gone = await server._run("read", {"path": "/workspace/a"})
    assert gone.isError is True
    assert gone.content[0].model_dump()["text"] == "Tool 'read' not found"
    assert calls == [{"path": "/workspace/a"}]


async def test_invalid_arguments_never_reach_the_handler() -> None:
    calls: list[dict[str, Any]] = []
    server = DynamicSdkServer()
    server.set_tools([_tool("read", calls=calls)])
    result = await server._run("read", {"path": 3})
    assert result.isError is True
    text = result.content[0].model_dump()["text"]
    assert text.startswith("Input validation error: ")
    assert calls == []


async def test_handler_errors_and_failures_become_error_results() -> None:
    server = DynamicSdkServer()
    error_answer = {"content": [{"type": "text", "text": "denied"}], "is_error": True}
    server.set_tools(
        [
            _tool("denied", error_answer),
            _tool("broken", RuntimeError(f"disk gone: {SECRET}")),
        ]
    )
    denied = await server._run("denied", {"path": "a"})
    assert denied.isError is True
    assert denied.content[0].model_dump()["text"] == "denied"
    with rendered_logs() as logs:
        broken = await server._run("broken", {"path": "a"})
    assert broken.isError is True
    assert broken.content[0].model_dump()["text"] == f"disk gone: {SECRET}"
    logs.assert_secret_safe("claude_sdk_tool_failed")
