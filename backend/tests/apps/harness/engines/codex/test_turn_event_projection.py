"""Characterize native projection routing, live run inputs and media failures."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from typing_extensions import override

from apps.harness.access.file_types import FileContent
from apps.harness.agents.definitions import get_agent
from apps.harness.contracts.engine import RunOptions
from apps.harness.engines.codex.turn import CodexSession
from apps.harness.tools.base import ToolRegistry
from tests.apps.harness.engines.codex.codex_fixtures import auth, codex_engine
from tests.apps.harness.support.fakes import TINY_PNG, FakeAccessor


@pytest.mark.parametrize("child_handler", [False, True])
@pytest.mark.parametrize("route", ["root", "explicit_child", "scoped_child"])
async def test_projection_routes_events_and_redacts_current_secrets(
    child_handler: bool, route: str
) -> None:
    """Explicit children cannot leak to root; managed scopes keep their fallback."""
    root, child = AsyncMock(), AsyncMock()
    engine = codex_engine(
        ToolRegistry(),
        session=CodexSession(auth=auth()),
        emit=root,
        on_child_event=child if child_handler else None,
    )
    # Refreshed credentials replace the inputs after projector construction.
    engine.secret_values = ["refreshed-private-value"]
    token = engine._child_scope.set("spawn" if route == "scoped_child" else None)
    try:
        await engine.projector.item(
            {
                "id": "search",
                "type": "webSearch",
                "query": "refreshed-private-value",
                "results": ["refreshed-private-value"],
            },
            completed=True,
            parent="spawn" if route == "explicit_child" else None,
        )
    finally:
        engine._child_scope.reset(token)
    if route != "root" and child_handler:
        root.assert_not_awaited()
        assert child.await_count == 4
        assert all(call.args[0] == "spawn" for call in child.await_args_list)
        events = [call.args[1] for call in child.await_args_list]
    else:
        child.assert_not_awaited()
        if route == "explicit_child":
            root.assert_not_awaited()
            return
        assert root.await_count == 4
        events = [call.args[0] for call in root.await_args_list]
    assert events[-1]["type"] == "tool_completed"
    assert events[-1]["output"] == '{"results": ["[redacted]"], "action": null}'
    assert "refreshed-private-value" not in str(events)


async def test_projection_uses_current_run_inputs_and_replays_early_children() -> None:
    """Projection observes run setup and binds early text to the native child."""
    root, child = AsyncMock(), AsyncMock()
    engine = codex_engine(
        ToolRegistry(),
        session=CodexSession(auth=auth()),
        emit=root,
        on_child_event=child,
    )
    engine.allowed = {"question"}
    await engine.projector.item(
        {"id": "managed", "type": "dynamicToolCall", "tool": "question"},
        completed=True,
    )
    root.assert_not_awaited()
    assert engine.projector.calls == {}
    await engine.projector.child_notification(
        {
            "method": "item/completed",
            "params": {
                "threadId": "native-child",
                "item": {"id": "answer", "type": "agentMessage", "text": "Found it"},
            },
        }
    )
    engine.model = "openrouter/parent-model"
    await engine.projector.collaboration(
        {
            "id": "spawn",
            "receiverThreadIds": ["native-child"],
            "model": "~child-model",
            "prompt": "Research",
        }
    )
    started = root.await_args_list[0].args[0]
    assert started["type"] == "subtask_started"
    assert started["model"] == "openrouter/child-model"
    child.assert_awaited_once_with(
        "spawn", {"type": "part_updated", "step": 1, "delta": {"text": "Found it"}}
    )
    assert engine.projector.early == []
    await engine.projector.finish_child("native-child", "completed", "Done")
    await engine.projector.finish_child("native-child", "completed", "Duplicate")
    assert root.await_count == 2
    assert root.await_args_list[-1].args[0]["summary"] == "Done"


@pytest.mark.parametrize("failure", ["read_error", "truncated", "oversized", "mime"])
async def test_projection_omits_failed_image_previews(failure: str) -> None:
    """A failed preview must preserve the successful native tool completion."""
    root = AsyncMock()
    reader = AsyncMock()
    if failure == "read_error":
        reader.side_effect = OSError("workspace unavailable")
    else:
        content = b"x" * 6_000_001 if failure == "oversized" else TINY_PNG
        reader.return_value = FileContent(
            content=content, size=len(content), truncated=failure == "truncated"
        )

    class Accessor(FakeAccessor):
        @override
        async def read_file_no_follow(
            self, path: str, max_size: int | None = None
        ) -> FileContent:
            return await reader(path, max_size=max_size)

    engine = codex_engine(
        ToolRegistry(), Accessor(), session=CodexSession(auth=auth()), emit=root
    )
    engine.agent, engine.mode, engine.opts = get_agent("build"), "build", RunOptions()
    await engine.projector.item(
        {
            "id": "image",
            "type": "imageGeneration",
            "savedPath": (
                "/workspace/image.txt" if failure == "mime" else "/workspace/image.png"
            ),
        },
        completed=True,
    )
    reader.assert_awaited_once()
    completed = root.await_args_list[-1].args[0]
    assert completed["type"] == "tool_completed"
    assert completed["attachments"] == []
