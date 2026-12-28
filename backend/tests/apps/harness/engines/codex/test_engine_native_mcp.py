"""The engine keeps native MCP direct through the pinned Codex binary, fenced per thread."""

import base64
import json
import struct
import zlib
from typing import Any
from unittest.mock import AsyncMock

import pytest
from mcp.types import CallToolResult, ImageContent, TextContent

from apps.harness.computer_use.desktop import AgentDesktop
from apps.harness.mcp_client.discovery import DiscoveredMcpTool, McpTool
from apps.harness.mcp_client.results import normalize_call_result
from apps.harness.permissions.approvals import Approval
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.tools.base import ToolError, ToolResult
from apps.plugins.bundled.computer_use import TOOL_POLICY
from tests.apps.harness.engines.codex.codex_fixtures import (
    extension_registry,
    fixture_run,
)
from tests.apps.harness.support.fakes import FakeAccessor


class _Connection:
    """The bundled Computer Use server connection with a mocked tool call."""

    tool_policy = TOOL_POLICY
    plugin_slug = "computer-use"
    server_slug = "cua_repl"

    def __init__(self, result: ToolResult) -> None:
        self.calls = AsyncMock(return_value=result)

    async def approval(self, tool: str, arguments: dict[str, Any]) -> Approval | None:
        return None

    async def call_tool(self, original_name: str, args: dict[str, Any]) -> ToolResult:
        return await self.calls(original_name, args)


@pytest.mark.parametrize(
    ("mode", "deny", "expected", "fails"),
    [
        ("build", False, 1, False),
        ("plan", False, 0, False),
        ("build", True, 0, False),
        ("build", False, 1, True),
    ],
)
async def test_native_mcp_stays_direct_and_preserves_media_and_permissions(
    tmp_path, mode, deny, expected, fails
):
    def chunk(name, data):
        return (
            struct.pack("!I", len(data))
            + name
            + data
            + struct.pack("!I", zlib.crc32(name + data))
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack("!2I5B", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00"))
        + chunk(b"IEND", b"")
    )
    encoded = base64.b64encode(png).decode()
    result = normalize_call_result(
        CallToolResult(
            content=[
                TextContent(type="text", text="documentation"),
                TextContent(type="text", text="state"),
                ImageContent(type="image", mimeType="image/png", data=encoded),
                TextContent(type="text", text="after image"),
            ],
            _meta={"codex/nodeReplExecutionDurationMs": 1},
        )
    )
    connection = _Connection(result)
    if fails:
        connection.calls.side_effect = ToolError(
            "example", content=[{"type": "text", "text": "example"}]
        )
    registry = extension_registry()
    registry.register(
        McpTool(
            DiscoveredMcpTool(
                name="js",
                namespaced_name="mcp_computer-use_cua_repl_js",
                description="Direct Computer Use",
                input_schema={
                    "type": "object",
                    "properties": {"code": {"type": "string"}},
                    "required": ["code"],
                },
                title="Computer Use",
            ),
            connection,
        )
    )
    _, events, accessor, requests, permissions, _ = await fixture_run(
        tmp_path,
        registry=registry,
        mode=mode,
        code_mode_only=True,
        tool="js",
        namespace="mcp__opencuria_computer_use_cua_repl",
        args={"code": "await cua.getState()"},
        evaluator=PermissionEvaluator(global_rules={"*": "deny"}) if deny else None,
    )
    (tmp_path / "requests.json").write_text(json.dumps(requests, indent=2))
    assert connection.calls.await_count == expected, {
        "tools": requests[0].get("tools"),
        "input": requests[-1].get("input"),
        "events": [
            e for e in events if e.get("type") in {"tool_error", "tool_completed"}
        ],
    }
    # Native MCP remains alongside exec for a code-mode-only provider model.
    advertised = next(r["tools"] for r in requests if r.get("model") == "~test/model")
    assert any(
        tool.get("name") == "mcp__opencuria_computer_use_cua_repl"
        and tool["tools"][0]["name"] == "js"
        for tool in advertised
    )
    assert not any(
        tool.get("name") == "mcp_computer-use_cua_repl_js" for tool in advertised
    )
    if expected and not fails:
        wire = requests[-1]["input"]
        rendered = str(wire)
        assert encoded in rendered
        assert (
            rendered.index("documentation")
            < rendered.index("state")
            < rendered.index(encoded)
            < rendered.index("after image")
        )
        assert any(
            e["type"] == "tool_completed"
            and e["tool"] == "mcp_computer-use_cua_repl_js"
            for e in events
        )
        assert len([e for e in events if e["type"] == "tool_completed"]) == 1
    elif fails:
        output = str(requests[-1]["input"][-1])
        assert "example" in output
        assert "args:" not in output
        assert "failed:" not in output
        assert len([e for e in events if e["type"] == "tool_error"]) == 1
    if mode == "plan" and not deny:
        assert len(permissions) == 1
    assert all(stream.process.returncode is not None for stream in accessor.streams)


async def test_native_mcp_child_identity_and_replay_are_fenced(monkeypatch):
    from apps.harness.agents.definitions import get_agent
    from apps.harness.contracts.engine import RunOptions
    from apps.harness.engines.codex.turn import CodexSession
    from apps.harness.tools.base import ToolResult
    from apps.harness.tools.desktop import DesktopTool
    from tests.apps.harness.engines.codex.codex_fixtures import auth, codex_engine

    seen = []

    class Probe(DesktopTool):
        async def execute(self, args, ctx):
            seen.append(ctx.agent_scope)
            return ToolResult(output=ctx.agent_scope)

    registry = extension_registry()
    tool = Probe(AgentDesktop(FakeAccessor(), "probe"))
    registry.register(tool)
    engine = codex_engine(registry, session=CodexSession(auth=auth()))
    engine.thread_id, engine.turn_id = "root-thread", "root-turn"
    engine.agent, engine.mode, engine.opts = get_agent("build"), "build", RunOptions()
    engine.model = "chatgpt/gpt-6.1-sol"
    engine.allowed = {tool.name}
    engine.native_managed_tools = {f"mcp__{tool.native_mcp_server}__desktop"}
    engine.projector.children["child-thread"] = {
        "finished": False,
        "turn_id": "child-turn",
        "parent_tool_use_id": "delegate-call",
        "subtask_id": "child-thread",
    }
    await engine._notification(
        {
            "method": "item/started",
            "params": {
                "threadId": "child-thread",
                "turnId": "child-turn",
                "item": {
                    "id": "native-call",
                    "type": "mcpToolCall",
                    "server": tool.native_mcp_server,
                    "tool": "desktop",
                },
            },
        }
    )
    params = {
        "sourceCallId": "native-call",
        "sourceThreadId": "child-thread",
        "sourceTurnId": "child-turn",
        "callId": "backend-call",
        "tool": tool.name,
        "arguments": {"action": "status"},
    }
    import asyncio

    pending = asyncio.create_task(engine._invoke_managed_mcp(params))
    await asyncio.sleep(0)
    assert not pending.done()
    await engine._send({"type": "subtask_started", "subtask_id": "child-thread"})
    result = await pending
    assert not result["isError"]
    assert seen == ["codex:child-thread:child-turn"]
    with pytest.raises(RuntimeError, match="already dispatched"):
        await engine._invoke_managed_mcp(params)
    # Provider call IDs may repeat across threads; native thread/turn metadata
    # must distinguish them rather than attributing the parent's call to a child.
    await engine._notification(
        {
            "method": "item/started",
            "params": {
                "threadId": "root-thread",
                "turnId": "root-turn",
                "item": {
                    "id": "native-call",
                    "type": "mcpToolCall",
                    "server": tool.native_mcp_server,
                    "tool": "desktop",
                },
            },
        }
    )
    await engine._invoke_managed_mcp(
        {
            **params,
            "callId": "backend-root",
            "sourceThreadId": "root-thread",
            "sourceTurnId": "root-turn",
        }
    )
    assert seen == ["codex:child-thread:child-turn", ""]
    ended = AsyncMock()
    monkeypatch.setattr(
        "apps.harness.engines.codex.engine_base.close_desktop_agent_scope", ended
    )
    await engine._notification(
        {
            "method": "turn/completed",
            "params": {
                "threadId": "child-thread",
                "turn": {"id": "child-turn", "status": "completed", "items": []},
            },
        }
    )
    ended.assert_awaited_once_with(registry, "codex:child-thread:child-turn")
