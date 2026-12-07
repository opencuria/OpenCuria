"""Claude tool hooks against queued and buffered stream events."""

from __future__ import annotations

import asyncio
from typing import Any

from apps.harness.engines.claude.engine import ClaudeEngine
from apps.harness.engines.claude.hooks import ClaudeToolHooks
from apps.harness.engines.claude.permissionbridge import PermissionBridge, ToolPolicy
from apps.harness.engines.shared.observers import EngineObservers
from apps.harness.tools import default_tool_registry
from tests.apps.harness.engines.claude.bridge_fixtures import permission_decision
from tests.apps.harness.engines.claude.events_fixtures import stream_event


def _policy_engine(
    accessor: Any, rules: dict[str, str], on_permission: Any = None
) -> tuple[ClaudeEngine, PermissionBridge, list[dict[str, Any]]]:
    """Build an engine with the per-run permission bridge but no SDK process."""
    from apps.harness.agents.definitions import get_agent
    from apps.harness.contracts.engine import RunOptions
    from apps.harness.permissions.evaluator import PermissionEvaluator

    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    engine = ClaudeEngine(
        tools=default_tool_registry(),
        accessor=accessor,
        observers=EngineObservers(emit=emit),
        evaluator=PermissionEvaluator(global_rules=rules),
    )
    options = RunOptions(
        session_id="policy-hook",
        workspace_id=accessor.workspace_id,
        on_permission=on_permission,
    )
    engine._options = options
    engine._agent = get_agent("build")
    bridge = PermissionBridge(
        ToolPolicy(
            tools=engine.tools,
            evaluator=engine.evaluator,
            agent=get_agent("build"),
            mode="build",
            max_depth=2,
        ),
        options=options,
        engine=engine,
    )
    engine._bridge = bridge
    engine.wire_to_registry = {"Read": "read"}
    return engine, bridge, events


async def test_early_tool_queue_is_updated_by_policy_hook_without_duplicate_queue(
    fake_accessor,
) -> None:
    from claude_agent_sdk import PermissionResultAllow, ToolPermissionContext

    approvals: list[str] = []

    async def approve(**kwargs: Any) -> str:
        approvals.append(str(kwargs["call_id"]))
        return "once"

    engine, bridge, events = _policy_engine(fake_accessor, {"read": "ask"}, approve)
    await engine._emit_partial(
        stream_event(
            {"type": "message_start", "message": {"id": "api-tool", "content": []}}
        )
    )
    await engine._emit_partial(
        stream_event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {
                    "type": "tool_use",
                    "id": "early-read",
                    "name": "Read",
                    "input": {},
                },
            }
        )
    )
    hook = ClaudeToolHooks(bridge, engine).pre_tool_use
    result = await hook(
        {"tool_name": "Read", "tool_input": {"file_path": "/workspace/doc.md"}},
        "early-read",
        None,
    )

    queued = [event for event in events if event.get("type") == "tool_queued"]
    assert len(queued) == 1
    assert queued[0]["call_id"] == "early-read"
    assert queued[0]["arguments"] == ""
    assert engine.tool_events["early-read"]["event_arguments"] == {
        "path": "/workspace/doc.md"
    }
    assert permission_decision(result) == "ask"
    approval = await bridge.can_use_tool(
        engine,
        "Read",
        {"file_path": "/workspace/doc.md"},
        ToolPermissionContext(tool_use_id="early-read"),
    )
    assert isinstance(approval, PermissionResultAllow)
    assert approvals == ["early-read"]
    started = [event for event in events if event.get("type") == "tool_started"]
    assert len(started) == 1
    assert started[0]["arguments"] == '{"path": "/workspace/doc.md"}'


async def test_tool_hook_waits_until_buffered_reasoning_is_projected(
    fake_accessor,
) -> None:
    """A hook overtaking buffered deltas must not split the thinking block."""
    engine, bridge, events = _policy_engine(fake_accessor, {"read": "allow"})
    chunks = ["The frontend opens a block per part_id th", "e backend sends."]

    async def stream(event: dict[str, Any]) -> None:
        await engine._emit_partial(stream_event(event))

    await stream({"type": "message_start", "message": {"id": "api-race"}})
    await stream(
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "thinking", "thinking": ""},
        }
    )
    await stream(
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "thinking_delta", "thinking": chunks[0]},
        }
    )
    # The SDK dispatches the hook while later stream messages are still queued.
    hook = ClaudeToolHooks(bridge, engine).pre_tool_use
    pending = asyncio.create_task(
        hook(
            {"tool_name": "Read", "tool_input": {"file_path": "/workspace/a.txt"}},
            "race-read",
            None,
        )
    )
    for _ in range(5):
        await asyncio.sleep(0)
    assert not pending.done()
    assert not [e for e in events if e["type"] in {"tool_queued", "tool_started"}]

    await stream(
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "thinking_delta", "thinking": chunks[1]},
        }
    )
    await stream({"type": "content_block_stop", "index": 0})
    await stream(
        {
            "type": "content_block_start",
            "index": 1,
            "content_block": {
                "type": "tool_use",
                "id": "race-read",
                "name": "Read",
                "input": {},
            },
        }
    )
    result = await asyncio.wait_for(pending, 1)

    assert permission_decision(result) == "allow"
    kinds = [
        "reasoning" if event["type"] == "part_updated" else event["type"]
        for event in events
        if event["type"] in {"part_updated", "tool_queued", "tool_started"}
    ]
    assert kinds == ["reasoning", "reasoning", "tool_queued", "tool_started"]
    reasoning = [e["delta"]["reasoning"] for e in events if e["type"] == "part_updated"]
    assert "".join(reasoning) == "".join(chunks)
