"""What a running Codex turn asks its host for and what the host keeps of it."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest

from apps.harness.contracts.engine import RunOptions
from apps.harness.contracts.message_skills import MessageSkills
from apps.harness.engines.codex.auth import CodexAuthConfiguration
from apps.harness.engines.codex.engine_base import CodexEngineBase
from apps.harness.engines.codex.errors import CodexRecoveryError
from apps.harness.engines.codex.protocol import CodexRefusedRequestError
from apps.harness.engines.codex.turn import CodexSession
from apps.harness.engines.shared.observers import EngineObservers
from apps.harness.tools.base import ToolRegistry
from apps.plugins.services.skill_documents import SkillPackage
from common.exceptions import ConflictError
from tests.apps.harness.engines.codex.codex_fixtures import MemoryStore, auth
from tests.apps.harness.support.fakes import FakeAccessor
from tests.apps.harness.support.helpers import TERSE, queued_message


def _engine(session: CodexSession | None = None, **observers: Any) -> CodexEngineBase:
    """Return an engine in the middle of the turn "turn" of the thread "thread"."""
    engine = CodexEngineBase(
        tools=ToolRegistry(),
        accessor=FakeAccessor(),
        session=session or CodexSession(auth=auth()),
        observers=EngineObservers(**observers),
    )
    engine.thread_id, engine.turn_id = "thread", "turn"
    return engine


@pytest.mark.parametrize(
    ("thread", "turn", "answered"),
    [
        ("thread", "turn", True),
        ("thread", "earlier", False),
        ("another", "turn", False),
        ("new child", "first", True),
        ("new child", "", False),
        ("child", "its turn", True),
        ("child", "turn", False),
        ("ended child", "its turn", False),
    ],
)
async def test_only_a_turn_that_runs_may_ask(thread, turn, answered):
    engine = _engine()
    engine.projector.children.update(
        {
            "new child": {"finished": False},
            "child": {"finished": False, "turn_id": "its turn"},
            "ended child": {"finished": True, "turn_id": "its turn"},
        }
    )
    asked = engine._server_request(
        "mcpServer/elicitation/request", {"threadId": thread, "turnId": turn}
    )
    if answered:
        assert await asked == {"action": "decline"}, "no consent for the user"
    else:
        with pytest.raises(CodexRefusedRequestError, match="Stale"):
            await asked


async def test_codex_gets_no_approval_and_asks_the_user_through_the_managed_tool():
    engine, where = _engine(), {"threadId": "thread", "turnId": "turn"}
    asked = await engine._server_request("item/fileChange/requestApproval", where)
    assert asked == {"decision": "decline"}
    with pytest.raises(CodexRefusedRequestError, match="managed tool"):
        await engine._server_request("item/tool/requestUserInput", where)


async def test_a_forgotten_thread_leaves_nothing_the_next_message_goes_on_from():
    bound = AsyncMock()
    engine = _engine(on_binding=bound)
    await engine._bind(codex_dirty=True, codex_generation="g", codex_usage_total={})
    dirty = {"codex_dirty": True, "codex_generation": "g", "codex_usage_total": {}}
    bound.assert_awaited_once_with("thread", dirty)
    await engine._forget_thread()
    clean = {"codex_dirty": False, "codex_generation": "", "codex_usage_total": {}}
    bound.assert_awaited_with("", clean)
    assert engine.engine_state == clean
    assert engine.thread_id == "thread", "the turn itself goes on"


async def test_a_binding_that_is_refused_is_not_believed():
    engine = _engine(on_binding=AsyncMock(side_effect=ConflictError("superseded")))
    with pytest.raises(ConflictError):
        await engine._bind(codex_dirty=True)
    assert engine.engine_state == {}


async def test_a_durable_conversation_needs_a_binding():
    engine = _engine(CodexSession(auth=auth(), session_store=MemoryStore()))
    with pytest.raises(RuntimeError, match="owner-fenced"):
        await engine._bind(codex_dirty=True)


async def test_a_message_of_the_running_turn_carries_only_its_own_skills():
    """The skills of the prompt are not repeated."""
    engine = _engine()
    prompt = MessageSkills(("s-2",), (SkillPackage("Read all."),))
    engine.opts = RunOptions(message_skills=prompt)
    for entry, expected in (
        (queued_message("plain"), "plain"),
        (queued_message("with a skill", TERSE), f"{TERSE.context}with a skill"),
    ):
        sent = await engine._message_input(entry)
        assert "".join(item["text"] for item in sent) == expected


async def test_a_turn_that_failed_has_no_result():
    engine = _engine()
    end = {"threadId": "thread", "turn": {"id": "turn", "status": "failed"}}
    with pytest.raises(CodexRecoveryError, match="Codex turn failed"):
        await engine._notification({"method": "turn/completed", "params": end})
    assert engine.terminal.is_set()


async def test_refresh_is_exact_account_bounded_and_private():
    original = auth()
    refreshed = CodexAuthConfiguration(
        "chatgpt",
        original.connection_id,
        {"access": "fresh-private-access", "account_id": "fake-account"},
    )
    events = []

    async def refresh():
        return refreshed

    async def emit(event):
        events.append(event)

    engine = _engine(CodexSession(auth=original, refresh_auth=refresh), emit=emit)
    response = await engine._server_request("account/chatgptAuthTokens/refresh", {})
    assert response == {
        "accessToken": "fresh-private-access",
        "chatgptAccountId": "fake-account",
    }
    await engine._send(
        {"type": "part_updated", "text": "fresh-private-access fake-private-access"}
    )
    assert "private-access" not in str(events)
    assert engine.engine_state == {}

    async def wrong_account():
        return auth()

    engine.refresh_auth = wrong_account
    with pytest.raises(RuntimeError, match="identity changed"):
        await engine._server_request("account/chatgptAuthTokens/refresh", {})


async def test_refresh_and_stale_tool_requests_deny_without_callback():
    engine = _engine()
    with pytest.raises(RuntimeError, match="refresh unavailable"):
        await engine._server_request("account/chatgptAuthTokens/refresh", {})
    with pytest.raises(RuntimeError, match="Stale"):
        await engine._server_request(
            "item/tool/call", {"threadId": "old", "turnId": "turn"}
        )
    engine._stopping = True
    with pytest.raises(RuntimeError, match="Stale"):
        await engine._server_request(
            "item/tool/call", {"threadId": "thread", "turnId": "turn"}
        )


@pytest.mark.parametrize("stopping", [False, True])
@pytest.mark.parametrize("child", [False, True])
@pytest.mark.parametrize("failure", [asyncio.CancelledError, RuntimeError])
async def test_stop_drain_only_tolerates_timeline_cancellation(
    stopping, child, failure
):
    async def reject(*args):
        raise failure()

    engine = _engine(emit=reject, on_child_event=reject)
    engine._stopping = stopping
    parent = "native-child" if child else None
    if stopping and failure is asyncio.CancelledError:
        await engine._send({"type": "step_finish"}, parent)
    else:
        with pytest.raises(failure):
            await engine._send({"type": "step_finish"}, parent)


async def test_stop_drain_still_propagates_its_own_task_cancellation():
    entered = asyncio.Event()

    async def emit(event):
        entered.set()
        await asyncio.Event().wait()

    engine = _engine(emit=emit)
    engine._stopping = True
    task = asyncio.create_task(engine._send({"type": "step_finish"}))
    await asyncio.wait_for(entered.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_snapshot_authoritative_text_ignores_stale_and_duplicate_completion():
    events = []

    async def emit(event):
        events.append(event)

    engine = _engine(emit=emit)
    item = {"type": "agentMessage", "id": "message", "text": "Hello world"}
    await engine._notification(
        {
            "method": "item/agentMessage/delta",
            "params": {
                "threadId": "old",
                "turnId": "turn",
                "itemId": "message",
                "delta": "WRONG",
            },
        }
    )
    await engine._notification(
        {
            "method": "item/agentMessage/delta",
            "params": {
                "threadId": "thread",
                "turnId": "turn",
                "itemId": "message",
                "delta": "Hello ",
            },
        }
    )
    await engine.stream.item(item, completed=True)
    await engine.stream.item(item, completed=True)
    assert "".join(e.get("delta", {}).get("text", "") for e in events) == "Hello world"
    assert engine.stream.items["message"]["text"] == "Hello world"
