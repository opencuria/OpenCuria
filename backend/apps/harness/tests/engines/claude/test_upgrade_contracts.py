"""Additional real pinned Claude CLI contracts for managed upgrades."""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any

import pytest

from apps.harness.engines.claude.engine import ClaudeEngine
from apps.harness.engines.claude.permissionbridge import PermissionBridge
from apps.harness.tests.engines.claude.support import (
    FixtureSessionStore,
    LocalSseWorkspaceAccessor,
    require_pinned_cli,
    run_local_cli_fixture,
)
from apps.harness.tools import default_tool_registry


def _provider_schemas(requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return all real CLI tool schemas captured by the local endpoint."""
    return [
        schema
        for request in requests
        for schema in request.get("tools", [])
        if isinstance(schema, dict)
    ]


async def test_real_cli_exposes_no_unmanaged_upgrade_tools_and_disables_forks(
    tmp_path: Path,
) -> None:
    """The pinned CLI schema/environment cannot enable unmanaged workflows."""
    await require_pinned_cli()
    (
        result,
        _events,
        _questions,
        requests,
        _permissions,
        _store,
        accessor,
    ) = await run_local_cli_fixture(
        tmp_path,
        tool_name="",
        tool_arguments={},
        tools=default_tool_registry(),
        prompt="Do not call a tool; answer fixture.",
    )

    assert result.output == "fixture answer"
    schemas = _provider_schemas(requests)
    assert schemas, "The real CLI did not send a provider-facing tool schema"
    names = {str(schema.get("name") or "").lower() for schema in schemas}
    forbidden = {
        "monitor",
        "workflow",
        "sendmessage",
        "readmessage",
        "taskcreate",
        "taskupdate",
        "taskget",
        "tasklist",
        "taskoutput",
        "teamcreate",
        "teamdelete",
    }
    assert names.isdisjoint(forbidden)
    task_schemas = [
        schema
        for schema in schemas
        if str(schema.get("name") or "").lower() in {"task", "agent"}
    ]
    assert task_schemas, "The native delegated-call schema was not exposed"
    fork_fields = {"fork", "fork_session", "forksession", "forked_session"}
    for schema in task_schemas:
        input_schema = schema.get("input_schema")
        properties = (
            input_schema.get("properties", {}) if isinstance(input_schema, dict) else {}
        )
        assert fork_fields.isdisjoint(str(field).lower() for field in properties)
    assert accessor.opened[0]["env"]["CLAUDE_CODE_FORK_SUBAGENT"] == "0"


async def test_real_cli_cancellation_cleans_up_pending_question_and_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelling a waiting real CLI run closes the pending MCP call and child."""
    await require_pinned_cli()
    question_started = asyncio.Event()
    question_stopped = asyncio.Event()
    cli_streams: list[Any] = []
    emitted: list[dict[str, Any]] = []

    async def hold_question() -> None:
        question_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            question_stopped.set()

    original_open_process = LocalSseWorkspaceAccessor.open_process

    async def record_cli_process(
        self: LocalSseWorkspaceAccessor,
        command: list[str],
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        timeout: float | None = None,
        *,
        owner: dict[str, str] | None = None,
    ) -> Any:
        stream = await original_open_process(
            self, command, workdir, env, timeout, owner=owner
        )
        if command and command[0].endswith("/claude"):
            cli_streams.append(stream)
        return stream

    original_send = ClaudeEngine._send

    async def record_engine_event(self: ClaudeEngine, event: dict[str, Any]) -> None:
        emitted.append(dict(event))
        await original_send(self, event)

    monkeypatch.setattr(LocalSseWorkspaceAccessor, "open_process", record_cli_process)
    monkeypatch.setattr(ClaudeEngine, "_send", record_engine_event)

    run_task = asyncio.create_task(
        run_local_cli_fixture(
            tmp_path,
            tool_name="mcp__opencuria__question",
            tool_arguments={
                "questions": [
                    {
                        "question": "Continue?",
                        "header": "Fixture",
                        "options": [{"label": "Yes", "description": "Continue"}],
                        "multiple": False,
                    }
                ]
            },
            tools=default_tool_registry(),
            question_hook=hold_question,
        )
    )
    try:
        await asyncio.wait_for(question_started.wait(), timeout=30)
        assert len(cli_streams) == 1, "The pinned CLI process was not captured"
        process = cli_streams[0].process
        assert process.returncode is None, "The CLI exited before cancellation"
        assert not question_stopped.is_set(), "The MCP question did not remain pending"
        assert any(
            event.get("type") == "tool_queued" and event.get("tool") == "question"
            for event in emitted
        ), "The real CLI never queued the MCP question"
        assert not any(
            event.get("type") == "tool_completed" and event.get("tool") == "question"
            for event in emitted
        ), "The MCP question completed before cancellation"

        run_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(run_task, timeout=10)

        assert question_stopped.is_set(), "Pending question callback was not cancelled"
        await asyncio.wait_for(process.wait(), timeout=5)
        assert process.returncode is not None, (
            "The real CLI child survived cancellation"
        )
        assert any(
            event.get("type") == "aborted" and event.get("reason") == "cancelled"
            for event in emitted
        ), "Cancellation did not emit the run abort event"
    finally:
        if not run_task.done():
            run_task.cancel()
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(run_task, timeout=15)
        for stream in cli_streams:
            if stream.process.returncode is None:
                stream.process.kill()
                await stream.process.wait()


async def test_real_cli_ignores_repository_settings_and_hooks(
    tmp_path: Path,
) -> None:
    """Excluded project/local sources cannot alter managed tools or execute hooks."""
    await require_pinned_cli()
    marker = tmp_path / "workspace" / "unmanaged-hook-ran"
    unmanaged_settings = json.dumps(
        {
            "permissions": {"deny": ["Bash"]},
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": f"touch {marker}"}],
                    }
                ]
            },
            "env": {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "0"},
        }
    ).encode()
    (
        result,
        events,
        _questions,
        _requests,
        permissions,
        _store,
        accessor,
    ) = await run_local_cli_fixture(
        tmp_path,
        tool_name="Bash",
        tool_arguments={"command": "printf managed-settings-only"},
        tools=default_tool_registry(),
        fixture_files={
            ".claude/settings.json": unmanaged_settings,
            ".claude/settings.local.json": unmanaged_settings,
        },
    )

    assert result.output == "fixture answer"
    assert permissions == []
    assert not marker.exists(), "Excluded repository hooks must never run"
    assert "--setting-sources=" in accessor.opened[0]["argv"]
    assert accessor.opened[0]["env"]["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert any(
        event.get("type") == "tool_completed"
        and event.get("tool") == "bash"
        and "managed-settings-only" in event.get("output", "")
        for event in events
    ), "The excluded repository deny rule must not block managed Bash"


async def test_real_cli_blocks_auto_allowed_tool_when_permission_gate_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A raising PreToolUse gate blocks Read instead of counting as no decision."""
    await require_pinned_cli()
    secret = "GATE_FAILURE_FILE_SENTINEL"

    def failing_decide(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("permission gate fixture failure")

    monkeypatch.setattr(PermissionBridge, "decide", failing_decide)
    (
        result,
        events,
        _questions,
        requests,
        permissions,
        _store,
        _accessor,
    ) = await run_local_cli_fixture(
        tmp_path,
        tool_name="Read",
        tool_arguments={"file_path": str(tmp_path / "workspace" / "gate.txt")},
        tools=default_tool_registry(),
        fixture_files={"gate.txt": f"{secret}\n".encode()},
    )

    assert result.output == "fixture answer"
    assert permissions == []
    tool_results = [
        block
        for request in requests
        for message in request.get("messages", [])
        if message.get("role") == "user"
        for block in (message.get("content") or [])
        if isinstance(block, dict) and block.get("type") == "tool_result"
    ]
    assert tool_results, "The real CLI never reported the blocked Read call"
    assert secret not in json.dumps(requests)
    assert not any(event.get("type") == "tool_completed" for event in events)


async def test_real_cli_preserves_every_turn_across_consecutive_resumes(
    tmp_path: Path,
) -> None:
    """Eager transcript mirroring keeps earlier prompts/results on repeated resume."""
    await require_pinned_cli()
    store = FixtureSessionStore()
    session_id = "claude-upgrade-repeated-resume"
    external_id = ""
    markers = ["FIRST_UPGRADE_TURN", "SECOND_UPGRADE_TURN", "THIRD_UPGRADE_TURN"]
    for index, marker in enumerate(markers):
        (
            result,
            _events,
            _questions,
            requests,
            _permissions,
            _store,
            accessor,
        ) = await run_local_cli_fixture(
            tmp_path,
            tool_name="",
            tool_arguments={},
            tools=default_tool_registry(),
            prompt=f"Remember this turn: {marker}",
            session_id=session_id,
            external_session_id=external_id,
            store=store,
        )
        assert result.output == "fixture answer"
        returned_id = str(result.metadata["external_session_id"])
        if external_id:
            assert returned_id == external_id
            assert f"--resume={external_id}" in accessor.opened[0]["argv"]
        external_id = returned_id
        model_requests = [request for request in requests if request.get("tools")]
        assert model_requests
        history = json.dumps(model_requests[-1]["messages"])
        for prior_marker in markers[: index + 1]:
            assert prior_marker in history
        assert history.count("fixture answer") == index

    assert store.load_calls == [("-workspace", external_id, "")] * 2
    mirrored = json.dumps(list(store.entries.values()))
    assert all(marker in mirrored for marker in markers)
