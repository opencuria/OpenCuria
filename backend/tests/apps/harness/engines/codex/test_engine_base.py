"""What a running Codex turn asks its host for and what the host keeps of it."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from apps.harness.contracts.engine import RunOptions
from apps.harness.contracts.message_skills import MessageSkills
from apps.harness.engines.codex.auth import CodexAuthConfiguration
from apps.harness.engines.codex.engine_base import CodexEngineBase
from apps.harness.engines.codex.errors import BROKEN_OFF, CodexTurnError
from apps.harness.engines.codex.protocol import CodexRefusedRequestError
from apps.harness.engines.codex.turn import CodexSession
from apps.harness.engines.shared.observers import EngineObservers
from apps.harness.providers.base import ProviderAuthError
from apps.harness.tools.base import ToolRegistry
from apps.plugins.services.skill_documents import SkillPackage
from tests.apps.harness.engines.codex.codex_fixtures import auth
from tests.apps.harness.support.fakes import FakeAccessor
from tests.apps.harness.support.helpers import TERSE, queued_message
from tests.support.rendered_logs import SECRET, rendered_logs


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


async def _failed(engine: CodexEngineBase, **turn: Any) -> CodexTurnError:
    """End the running turn as failed; return what the chat gets to know."""
    params = {"threadId": "thread", "turn": {"id": "turn", "status": "failed", **turn}}
    with pytest.raises(CodexTurnError) as failure:
        await engine._notification({"method": "turn/completed", "params": params})
    assert engine.terminal.is_set()
    return failure.value


@pytest.mark.parametrize(
    ("info", "text"),
    [
        ("usageLimitExceeded", "Your ChatGPT account has reached its usage limit; "),
        ("projectSpendLimitExceeded", "has reached its spending limit or has no"),
        ("unauthorized", "ChatGPT no longer accepts the connected account; "),
        ("serverOverloaded", "The model is overloaded or gets too many requests"),
        ("contextWindowExceeded", "Start a new chat to continue."),
        ("modelNotFound", "ChatGPT does not offer this model to your account; "),
        ("internalServerError", "ChatGPT could not be reached or broke off its"),
        ({"httpConnectionFailed": {"httpStatusCode": 401}}, "Reconnect it under"),
        ({"responseStreamDisconnected": {"httpStatusCode": None}}, "could not be"),
        ("somethingNew", "Codex turn failed; "),
        ({"somethingNew": {"detail": [1]}}, "Codex turn failed; "),
        (None, "Codex turn failed; "),
    ],
)
async def test_a_failed_turn_tells_why_in_our_own_words(info, text):
    said = "Some words of the provider"
    error = {"message": said, "codexErrorInfo": info, "additionalDetails": None}
    failure = await _failed(_engine(), error=error)
    assert text in str(failure)
    assert "what the turn did in the workspace is kept." in str(failure)
    assert said not in str(failure)


@pytest.mark.parametrize(
    "turn", [{}, {"error": None}, {"error": "broken"}, {"error": 7}]
)
async def test_a_turn_that_failed_without_a_reason_says_just_that(turn):
    failure = await _failed(_engine(), **turn)
    assert str(failure) == f"Codex turn failed; {BROKEN_OFF}"


async def test_the_log_keeps_what_the_provider_said_without_credentials():
    engine = _engine()
    engine.opts = RunOptions(session_id="the-chat")
    error = {
        "message": "Refused fake-private-access. " + "." * 5000,
        "codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 403}},
    }
    short = {"message": "No", "additionalDetails": f"Bearer {SECRET}"}
    with rendered_logs() as logs:
        await _failed(engine, error=error)
        await _failed(_engine(), error=short)
    first, second = logs.events("codex_turn_failed")
    assert first["session_id"] == "the-chat"
    assert (first["provider"], first["reason"]) == ("chatgpt", "unknown")
    assert (first["kind"], first["http_status"]) == ("httpConnectionFailed", 403)
    assert str(first["error"]).startswith("Refused [redacted]. ...")
    assert len(str(first["error"])) == 1000
    assert second["error"] == "No Bearer [redacted]"
    assert "fake-private-access" not in logs.text
    assert SECRET not in logs.text


@pytest.mark.parametrize(
    ("kind", "text"),
    [("other", "no longer accepts"), ("contextWindowExceeded", "Start a new chat")],
)
async def test_an_account_that_cannot_sign_in_again_is_the_reason(kind, text):
    """Codex itself only says that its request to the host failed."""

    async def refresh():
        raise ProviderAuthError("Reconnect", provider="chatgpt")

    engine = _engine(CodexSession(auth=auth(), refresh_auth=refresh))
    with pytest.raises(ProviderAuthError):
        await engine._server_request("account/chatgptAuthTokens/refresh", {})
    assert text in str(await _failed(engine, error={"codexErrorInfo": kind}))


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
