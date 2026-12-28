"""Codex core contracts; never contacts a provider or needs real credentials."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from apps.harness.contracts.message_skills import MessageSkills
from apps.harness.engines.codex.protocol import CodexProtocol, CodexProtocolError
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.tools import default_tool_registry
from apps.plugins.services.skill_documents import SkillPackage
from tests.apps.harness.contracts.steering_fixtures import recording_channel
from tests.apps.harness.engines.codex.codex_fixtures import (
    RESUME_PROMPT,
    QueueStream,
    extension_registry,
    fixture_cancelled_run,
    fixture_run,
    no_server_requests,
)
from tests.apps.harness.engines.codex.handover_fixtures import MovingTurn, ScriptedModel
from tests.apps.harness.support.helpers import poll_until


async def test_real_codex_goes_on_in_its_thread(tmp_path):
    result, events, accessor, requests, permissions, state = await fixture_run(
        tmp_path, resume=True
    )
    assert result.output == "Local done."
    assert result.usage.total_tokens > 0
    assert not permissions
    assert not state["session"]["open"]
    assert sum(e["type"] == "tool_completed" for e in events) == 2, events
    deltas = [e["delta"] for e in events if e["type"] == "part_updated"]
    assert sum("text" in delta for delta in deltas) == 2
    assert sum("context" in delta for delta in deltas) == 4
    assert accessor.path("/workspace/note.txt").read_text() == "codex local test"
    assert all(s.process.returncode is not None for s in accessor.streams)
    assert any("function_call_output" in json.dumps(r) for r in requests)


def _user_texts(request: dict[str, Any]) -> list[str]:
    """Return the texts of a model request's user messages, one per message."""
    return [
        "".join(part.get("text", "") for part in item["content"])
        for item in request["input"]
        if item.get("role") == "user"
    ]


async def test_real_codex_gets_skills_only_with_the_message_that_selected_them(
    tmp_path,
):
    """A prompt and a steer carry their own skill; the next turn adds none."""
    review = MessageSkills(("s1",), (SkillPackage("REVIEW_SKILL: read every file."),))
    brief = MessageSkills(("s2",), (SkillPackage("BRIEF_SKILL: one sentence."),))
    channel, delivered = recording_channel()

    async def steer_first_step(body: dict[str, Any]) -> None:
        if body.get("model") == "~test/model" and not channel.pending():
            if not delivered:
                channel.submit("STEERED_TEXT", skills=brief)
            await poll_until(lambda: bool(delivered))

    _, _, _, requests, _, _ = await fixture_run(
        tmp_path,
        prompt="FIRST_PROMPT",
        message_skills=review,
        steering=channel,
        request_hook=steer_first_step,
        resume=True,
    )

    turns = [request for request in requests if request.get("model") == "~test/model"]
    assert f"{review.context}FIRST_PROMPT" in _user_texts(turns[0])
    last = _user_texts(turns[-1])
    assert last.count(f"{review.context}FIRST_PROMPT") == 1
    assert last.count(f"{brief.context}STEERED_TEXT") == 1
    assert last.count(RESUME_PROMPT) == 1
    assert sum("_SKILL" in text for text in last) == 2
    assert all("_SKILL" not in str(turn.get("instructions")) for turn in turns)


async def test_real_codex_plan_managed_write_denied(tmp_path):
    result, events, accessor, _requests, permissions, _state = await fixture_run(
        tmp_path, mode="plan", agent="plan"
    )
    assert result.output == "Local done."
    assert permissions
    assert not accessor.path("/workspace/note.txt").exists()
    assert any(e["type"] == "tool_error" for e in events)


async def test_real_codex_explore_write_denied(tmp_path):
    _, events, accessor, _, permissions, _ = await fixture_run(
        tmp_path, agent="explore"
    )
    assert not accessor.path("/workspace/note.txt").exists()
    assert not permissions
    # Stored signatures are a ceiling; live dispatch still rejects explore writes.
    assert not any(e["type"] == "tool_started" for e in events)


async def test_rpc_server_request_does_not_block_response_pump():
    stream = QueueStream()
    gate = asyncio.Event()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        await gate.wait()
        return {"success": False}

    rpc = CodexProtocol(stream, handler)
    request = asyncio.create_task(rpc.request("test", {}))
    sent = await stream.output.get()
    await stream.input.put(
        (
            json.dumps({"id": 0, "method": "item/tool/call", "params": {}})
            + "\n"
            + json.dumps({"id": sent["id"], "result": {"ok": True}})
            + "\n"
        ).encode()
    )
    assert await asyncio.wait_for(request, 1) == {"ok": True}
    following = asyncio.create_task(rpc.event())
    gate.set()
    assert (await stream.output.get())["id"] == 0
    await rpc.close()
    await asyncio.gather(following, return_exceptions=True)


@pytest.mark.parametrize(
    "payload", [b"\xff\n", b"[]\n", b"{" + b"x" * (16 * 1024 * 1024)]
)
async def test_rpc_invalid_oversized_frames_fail_pending(payload):
    stream = QueueStream()
    rpc = CodexProtocol(stream, no_server_requests)
    request = asyncio.create_task(rpc.request("test", {}))
    await stream.output.get()
    await stream.input.put(payload)
    with pytest.raises(CodexProtocolError):
        await request
    await rpc.close()


async def test_rpc_timeout_never_retries(monkeypatch):
    monkeypatch.setattr(CodexProtocol, "REPLY_TIMEOUTS", {"turn/start": 0.01})
    stream = QueueStream()
    rpc = CodexProtocol(stream, no_server_requests)
    with pytest.raises(TimeoutError):
        await rpc.request("turn/start", {})
    assert stream.output.qsize() == 1
    assert rpc.failure is not None
    await rpc.close()


async def test_real_codex_build_native_shell_write_no_approvals(tmp_path):
    result, events, accessor, _, permissions, _ = await fixture_run(
        tmp_path,
        tool="exec_command",
        args={"cmd": "printf native-verified > native.txt", "yield_time_ms": 1000},
    )
    assert result.output == "Local done."
    assert not permissions
    assert accessor.path("/workspace/native.txt").exists(), events
    assert accessor.path("/workspace/native.txt").read_text() == "native-verified"
    assert sum(e["type"] == "tool_started" and e["tool"] == "bash" for e in events) == 1
    assert (
        sum(e["type"] == "tool_completed" and e["tool"] == "bash" for e in events) == 1
    )


@pytest.mark.parametrize(
    ("agent", "mode", "deny", "allowed", "asks"),
    [
        ("build", "build", False, True, 0),
        ("build", "plan", False, False, 1),
        ("general", "plan", False, True, 0),
        ("explore", "build", False, False, 0),
        ("build", "build", True, False, 0),
    ],
    ids=["build", "plan", "general-under-plan", "explore", "global-deny"],
)
async def test_real_codex_code_mode_managed_write_respects_permissions(
    tmp_path: Path,
    agent: str,
    mode: str,
    deny: bool,
    allowed: bool,
    asks: int,
) -> None:
    """Model-issued exec calls reach the shared managed-tool permission checks."""
    result, events, accessor, requests, permissions, _ = await fixture_run(
        tmp_path,
        agent=agent,
        mode=mode,
        tool="exec",
        code=(
            "text(await tools.mcp_test_write("
            '{path:"note.txt",content:"code-mode write"}));'
        ),
        evaluator=PermissionEvaluator(global_rules={"edit": "deny"}) if deny else None,
    )
    assert result.output == "Local done."
    assert "code-mode host is disabled" not in json.dumps(requests)
    assert len(permissions) == asks
    if allowed:
        assert accessor.path("/workspace/note.txt").read_text() == "code-mode write"
        assert any(e["type"] == "tool_completed" for e in events)
    else:
        assert not accessor.path("/workspace/note.txt").exists()
        assert any(e["type"] == "tool_error" for e in events)


async def test_real_codex_code_mode_native_shell(tmp_path: Path) -> None:
    """Required code mode also supports native workspace commands in Build."""
    _, events, accessor, requests, permissions, _ = await fixture_run(
        tmp_path,
        tool="exec",
        code=(
            "text(await tools.exec_command({"
            'cmd:"printf code-mode-native > native.txt",yield_time_ms:1000}));'
        ),
    )
    assert not permissions
    assert accessor.path("/workspace/native.txt").read_text() == "code-mode-native"
    assert any(e["type"] == "tool_completed" for e in events)
    assert "code-mode host is disabled" not in json.dumps(requests)


async def test_real_codex_code_mode_script_failure_is_returned(tmp_path: Path) -> None:
    """A script error reaches the model without running unrelated workspace tools."""
    result, events, accessor, requests, _, state = await fixture_run(
        tmp_path, tool="exec", code='throw new Error("local script failure");'
    )
    assert result.output == "Local done."
    assert "local script failure" in json.dumps(requests[-1]["input"])
    assert not any(e["type"] == "tool_started" for e in events)
    assert not accessor.path("/workspace/note.txt").exists()
    assert not state["session"]["open"]


async def test_real_codex_cancel_interrupts_then_releases_process(tmp_path):
    _events, accessor, state = await fixture_cancelled_run(
        tmp_path,
        tool="exec_command",
        args={"cmd": "sleep 30", "yield_time_ms": 1000},
    )
    assert "release" in accessor.actions
    assert all(stream.process.returncode is not None for stream in accessor.streams)
    assert not state["session"]["open"], "Codex told how the turn ended"


async def test_real_codex_keeps_the_tools_its_thread_began_with(tmp_path):
    """Plugins that changed since then never break its next turn."""
    async with MovingTurn(tmp_path, ScriptedModel([])) as turn:
        first = await turn.work(prompt="Hello.", registry=default_tool_registry())
        began_with = turn.state["codex_dynamic_tools"]
        assert "question" in began_with
        later = await turn.work(prompt="Go on.", registry=extension_registry())
        assert later.result.output == "Done."
        assert turn.state["codex_dynamic_tools"] == began_with
    assert "mcp_test_write" not in first.engine.allowed | later.engine.allowed
    assert later.engine.allowed == first.engine.allowed


async def test_real_codex_plan_build_plan_same_thread(tmp_path):
    """Resumes retain primary tool signatures while edit policy changes."""
    result, events, accessor, _requests, permissions, state = await fixture_run(
        tmp_path,
        agent="plan",
        mode="plan",
        resume_modes=[("build", "build"), ("plan", "plan")],
    )
    assert result.output == "Local done."
    assert len(permissions) == 2
    assert sum(e["type"] == "tool_completed" for e in events) == 1
    assert sum(e["type"] == "tool_error" for e in events) == 2
    assert accessor.path("/workspace/note.txt").read_text() == "codex local test"
    assert not state["session"]["open"]


async def test_real_codex_general_native_shell_under_plan_parent(tmp_path):
    """The general subagent remains YOLO even with inherited parent plan mode."""
    _, events, accessor, _, permissions, _ = await fixture_run(
        tmp_path,
        agent="general",
        mode="plan",
        tool="exec_command",
        args={"cmd": "printf general > child.txt", "yield_time_ms": 1000},
    )
    assert not permissions
    assert accessor.path("/workspace/child.txt").read_text() == "general"
    assert any(e["type"] == "tool_completed" for e in events)
