"""Claude engine policy, launch and real-SDK local SSE tests."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, Field
from typing_extensions import override

from apps.harness.access.base import ProcessProfile, WorkspaceByteStream
from apps.harness.agents.definitions import get_agent
from apps.harness.engines.catalog import (
    CLAUDE_CODE_CLI_VERSION,
)
from apps.harness.engines.claude.engine import ClaudeEngine, ClaudeSession
from apps.harness.engines.claude.policy import ToolScope, decide_tool
from apps.harness.engines.claude.runtime_state import CliLaunch
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.tests.engines.claude.bridge_support import bridge_case
from apps.harness.tests.engines.claude.cli_support import (
    api_final_message,
    api_message_start,
    run_local_cli_fixture,
    sse,
)
from apps.harness.tests.engines.claude.support import (
    BUNDLED_CLAUDE,
    FixtureSessionStore,
    require_pinned_cli,
)
from apps.harness.tests.fakes import FakeAccessor
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import Tool, ToolContext, ToolRegistry, ToolResult

_RUNNER_MANIFEST = (
    Path(__file__).resolve().parents[6] / "runner/src/runtime/artifact_manifest.json"
)


def _sha256_and_size(path: Path) -> tuple[str, int]:
    """Hash a large file in chunks (the bundled CLI is several hundred MB)."""
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


async def test_bundled_cli_matches_runner_artifact_and_sdk_pin() -> None:
    """Real-CLI contracts must exercise exactly the production runner artifact."""
    await require_pinned_cli()
    manifest = json.loads(await asyncio.to_thread(_RUNNER_MANIFEST.read_text))[
        "artifacts"
    ]["claude-agent"]
    assert manifest["version"] == CLAUDE_CODE_CLI_VERSION
    digest, size = await asyncio.to_thread(_sha256_and_size, BUNDLED_CLAUDE)
    assert any(
        pin["sha256"] == digest and pin["size"] == size
        for pin in manifest["platforms"].values()
    )


class WriteNoteArgs(BaseModel):
    """Minimal local MCP fixture input."""

    text: str = Field(min_length=1)


class WriteNoteTool(Tool):
    """Record one test write without touching the filesystem."""

    name = "mcp_demo_server_write_note"
    permission_key = "mcp_demo_server_write_note"
    description = "Write a test note."
    args_schema = WriteNoteArgs

    def __init__(self) -> None:
        self.writes: list[str] = []

    def _note(self, args: BaseModel | dict[str, Any]) -> WriteNoteArgs:
        validated = self.coerce_args(args)
        assert isinstance(validated, WriteNoteArgs)
        return validated

    def title(self, args: BaseModel) -> str:
        return f"Write note: {self._note(args).text}"

    async def execute(
        self, args: BaseModel | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        note = self._note(args)
        self.writes.append(note.text)
        return ToolResult(output=f"saved: {note.text}")


@pytest.fixture
def engine() -> ClaudeEngine:
    return ClaudeEngine(tools=default_tool_registry(), accessor=FakeAccessor())


async def test_missing_resume_transcript_fails_without_fresh_or_local_fallback() -> (
    None
):
    from apps.harness.engines.claude.errors import ClaudeTranscriptError

    external_id = str(uuid.uuid4())
    store = FixtureSessionStore()
    engine = ClaudeEngine(
        tools=default_tool_registry(),
        accessor=FakeAccessor(),
        session=ClaudeSession(external_session_id=external_id, session_store=store),
    )
    engine._project_key = "workspace"
    with pytest.raises(ClaudeTranscriptError, match="Fork this conversation"):
        await engine._restore_transcript(external_id=external_id, config_dir="/unused")
    assert engine.external_session_id == external_id
    assert store.load_calls == [("workspace", external_id, "")]


def test_cli_argv_is_explicit_bounded_and_resume_is_uuid() -> None:
    engine = ClaudeEngine(tools=default_tool_registry(), accessor=FakeAccessor())
    sid = str(uuid.uuid4())
    argv = engine._runtime_state.build_command(
        CliLaunch(
            binary="/opt/opencuria/runtimes/claude-agent/2.1.321/claude",
            prompt_path="/workspace/.opencuria/harness/claude/abc/prompt.md",
            model="claude-sonnet-4-5",
            effort="high",
            permission_mode="default",
            native_tools=["Bash", "Read"],
            external_session_id=sid,
            fresh_session_id=str(uuid.uuid4()),
            has_session_store=True,
        )
    )
    assert "--output-format" in argv
    assert "stream-json" in argv
    assert "--input-format" in argv
    assert "--setting-sources=" in argv
    assert "--strict-mcp-config" in argv
    assert "--include-partial-messages" in argv
    assert "--include-hook-events" in argv
    assert f"--resume={sid}" in argv
    assert "--session-mirror" in argv
    assert "--append-system-prompt-file" in argv
    assert "--system-prompt-file" not in argv
    assert "--disallowedTools" in argv
    assert "Skill" not in argv[argv.index("--disallowedTools") + 1]
    assert argv[argv.index("--permission-mode") + 1] == "default"
    assert "bypassPermissions" not in argv
    assert "--dangerously-skip-permissions" not in argv
    assert all(len(value) < 4096 for value in argv)


async def test_run_rejects_oversized_skills_before_managed_processes() -> None:
    from apps.harness.contracts.engine import RunOptions
    from apps.harness.engines.claude.runtime_state import MAX_SKILL_BODY_BYTES

    class RecordingAccessor(FakeAccessor):
        def __init__(self) -> None:
            super().__init__(str(uuid.uuid4()))
            self.open_process_calls: list[list[str]] = []

        @override
        async def open_process(
            self,
            command: list[str],
            workdir: str = "/workspace",
            env: dict[str, str] | None = None,
            timeout: float | None = None,
            *,
            owner: dict[str, str] | None = None,
            process_profile: ProcessProfile | None = None,
        ) -> WorkspaceByteStream:
            self.open_process_calls.append(command)
            raise AssertionError("no managed process may start")

    accessor = RecordingAccessor()
    engine = ClaudeEngine(tools=default_tool_registry(), accessor=accessor)
    options = RunOptions(
        session_id=str(uuid.uuid4()),
        workspace_id=accessor.workspace_id,
        skills=["x" * (MAX_SKILL_BODY_BYTES + 1)],
    )

    with pytest.raises(ValueError, match="skill body exceeds"):
        await engine.run("prompt", "build", "sonnet", opts=options)

    assert accessor.open_process_calls == []


def test_unknown_native_and_mcp_tools_fail_closed() -> None:
    tools = default_tool_registry()
    evaluator = PermissionEvaluator(global_rules={"*": "allow"})
    for name in ("UnknownTool", "mcp__unknown__tool"):
        decision, *_ = decide_tool(
            name,
            {},
            ToolScope(
                tools=tools,
                agent=get_agent("build"),
                evaluator=evaluator,
                mode="build",
                depth=0,
                max_depth=2,
            ),
        )
        assert decision == "deny"


async def test_real_sdk_cli_mcp_hook_question_and_followup_sse(tmp_path: Path) -> None:
    await require_pinned_cli()
    (
        result,
        events,
        questions,
        requests,
        _permissions,
        _store,
        _accessor,
    ) = await run_local_cli_fixture(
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
    )
    assert result.output == "fixture answer"
    assert len(requests) == 3
    assert not requests[0].get("tools")
    assert any(tool["name"].endswith("question") for tool in requests[1]["tools"])
    assert len(questions) == 1
    assert questions[0]
    finishes = [event for event in events if event["type"] == "step_finish"]
    assert finishes
    assert isinstance(finishes[-1]["tokens"], dict)
    assert len(finishes) == len(
        [event for event in events if event["type"] == "step_start"]
    )
    assert len(finishes) == 2
    assert (
        sum(event["tokens"]["total_tokens"] for event in finishes)
        == result.usage.total_tokens
    )
    assert [event["type"] for event in events].count("tool_queued") == 1
    assert [event["type"] for event in events].count("tool_started") == 1
    assert [event["type"] for event in events].count("tool_completed") == 1


async def test_real_cli_fresh_session_mirror_is_resumable_without_network(
    tmp_path: Path,
) -> None:
    await require_pinned_cli()
    (
        result,
        _events,
        _questions,
        _requests,
        _permissions,
        store,
        accessor,
    ) = await run_local_cli_fixture(
        tmp_path,
        tool_name="",
        tool_arguments={},
        tools=default_tool_registry(),
        prompt="Answer fixture without calling tools.",
        session_id=str(uuid.uuid4()),
        cwd="/workspace",
    )
    external_id = result.metadata["external_session_id"]
    assert uuid.UUID(external_id)
    assert any(key[1] == external_id and rows for key, rows in store.entries.items())
    command = accessor.opened[0]["argv"]
    assert f"--session-id={external_id}" in command
    assert "--session-mirror" in command
    assert "--no-session-persistence" not in command
    project_key = next(key[0] for key in store.entries if key[1] == external_id)
    from claude_agent_sdk import project_key_for_directory

    assert project_key == project_key_for_directory("/workspace")
    load_count = len(store.load_calls)
    (
        resumed,
        _events,
        _questions,
        resume_requests,
        _permissions,
        _store,
        resume_accessor,
    ) = await run_local_cli_fixture(
        tmp_path,
        tool_name="",
        tool_arguments={},
        tools=default_tool_registry(),
        prompt="Continue the fixture conversation and answer fixture.",
        store=store,
        session_id=str(uuid.uuid4()),
        external_session_id=external_id,
        cwd="/workspace",
    )
    assert resumed.output == "fixture answer"
    assert resumed.metadata["external_session_id"] == external_id
    assert any(call[1] == external_id for call in store.load_calls[load_count:])
    assert f"--resume={external_id}" in resume_accessor.opened[0]["argv"]
    assert any(
        "Answer fixture without calling tools." in json.dumps(req)
        for req in resume_requests
    )


async def test_real_sdk_cli_local_bash_task_does_not_emit_subtask_events(
    tmp_path: Path,
) -> None:
    """A foreground Bash task has CLI task frames but is not an Agent subtask."""
    await require_pinned_cli()

    (
        result,
        events,
        _questions,
        _requests,
        _permissions,
        _store,
        accessor,
    ) = await run_local_cli_fixture(
        tmp_path,
        tool_name="Bash",
        tool_arguments={"command": "sleep 3; printf 'local-bash-completed\\n'"},
        tools=default_tool_registry(),
        prompt=(
            "Run this foreground Bash command without delegating it: "
            "sleep 3; printf 'local-bash-completed\\n'. "
            "Then report its output."
        ),
        cwd="/workspace",
    )

    assert result.output == "fixture answer"
    completed = [
        event
        for event in events
        if event.get("type") == "tool_completed" and event.get("tool") == "bash"
    ]
    assert len(completed) == 1
    assert "local-bash-completed" in completed[0]["output"]

    # Observe raw pinned-CLI frames: absence of projected child events is only
    # meaningful if the CLI actually reported its local Bash task lifecycle.
    local_bash_starts = [
        frame
        for frame in accessor.opened[0]["stream"].frames
        if frame.get("type") == "system"
        and frame.get("subtype") == "task_started"
        and frame.get("task_type") == "local_bash"
    ]
    assert local_bash_starts
    assert not any(
        event.get("type") in {"subtask_started", "subtask_updated", "subtask_finished"}
        for event in events
    )


def _api_thinking_tool_message(
    chunks: list[str], name: str, tool_id: str, arguments: dict[str, Any]
) -> bytes:
    """Stream one API message: a chunked thinking block, then a tool call."""

    def block(event: str, index: int, **payload: Any) -> bytes:
        return sse(event, {"type": event, "index": index, **payload})

    return b"".join(
        [
            api_message_start(f"msg-{tool_id}"),
            block(
                "content_block_start",
                0,
                content_block={"type": "thinking", "thinking": ""},
            ),
            *(
                block(
                    "content_block_delta",
                    0,
                    delta={"type": "thinking_delta", "thinking": chunk},
                )
                for chunk in chunks
            ),
            block(
                "content_block_delta",
                0,
                delta={"type": "signature_delta", "signature": "fixture"},
            ),
            block("content_block_stop", 0),
            block(
                "content_block_start",
                1,
                content_block={
                    "type": "tool_use",
                    "id": tool_id,
                    "name": name,
                    "input": {},
                },
            ),
            block(
                "content_block_delta",
                1,
                delta={
                    "type": "input_json_delta",
                    "partial_json": json.dumps(arguments),
                },
            ),
            block("content_block_stop", 1),
            sse(
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "tool_use", "stop_sequence": None},
                    "usage": {"output_tokens": 2},
                },
            ),
            sse("message_stop", {"type": "message_stop"}),
        ]
    )


async def test_real_sdk_cli_slow_sink_keeps_thinking_whole_before_tool(
    tmp_path: Path,
) -> None:
    """Hook callbacks must not overtake thinking deltas still in the SDK buffer."""
    await require_pinned_cli()
    chunks = [f"thought {index} " for index in range(60)]
    sent = False

    def responder(payload: dict[str, Any], _index: int) -> bytes:
        nonlocal sent
        tools = {str(tool.get("name") or "") for tool in payload.get("tools") or []}
        # The CLI also sends tool-less side queries; answer only the agent turn.
        if sent or "Read" not in tools:
            return api_final_message()
        sent = True
        return _api_thinking_tool_message(
            chunks, "Read", "call-thinking", {"file_path": "/workspace/a.txt"}
        )

    result, events, *_rest = await run_local_cli_fixture(
        tmp_path,
        tool_name="Read",
        tool_arguments={},
        tools=default_tool_registry(),
        evaluator=PermissionEvaluator(global_rules={"read": "allow"}),
        fixture_files={"a.txt": b"fixture\n"},
        responder=responder,
        emit_delay=0.01,
    )

    assert result.output == "fixture answer"
    reasoning = [
        index
        for index, event in enumerate(events)
        if event.get("type") == "part_updated" and "reasoning" in event.get("delta", {})
    ]
    first_tool = next(
        index
        for index, event in enumerate(events)
        if event.get("type") in {"tool_queued", "tool_started"}
    )
    assert "".join(events[index]["delta"]["reasoning"] for index in reasoning) == (
        "".join(chunks)
    )
    assert max(reasoning) < first_tool


async def test_real_sdk_cli_plan_native_write_uses_open_curia_approval(
    tmp_path: Path,
) -> None:
    await require_pinned_cli()
    target = tmp_path / "workspace" / "approved-note.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    (
        result,
        events,
        _questions,
        _requests,
        permissions,
        _store,
        _accessor,
    ) = await run_local_cli_fixture(
        tmp_path,
        tool_name="Write",
        tool_arguments={"file_path": str(target), "content": "approved"},
        tools=default_tool_registry(),
        evaluator=PermissionEvaluator(global_rules={"write": "ask"}),
        prompt="Write the approved note, then answer fixture.",
        mode="plan",
        cwd="/workspace",
    )
    assert result.output == "fixture answer"
    assert target.read_text() == "approved"
    assert len(permissions) == 1
    assert permissions[0]["tool"] == "write"
    assert any(event["type"] == "tool_completed" for event in events)


async def test_real_sdk_cli_mcp_ask_is_approved_once_before_dispatch(
    tmp_path: Path,
) -> None:
    await require_pinned_cli()
    registry = ToolRegistry()
    note = WriteNoteTool()
    registry.register(note)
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
        tool_name=f"mcp__opencuria__{note.name}",
        tool_arguments={"text": "approved fixture"},
        tools=registry,
        evaluator=PermissionEvaluator(
            global_rules={"mcp_demo_server_write_note": "ask"}
        ),
        prompt=(
            "Use mcp_demo_server_write_note with text=approved fixture, "
            "then answer fixture."
        ),
    )
    assert result.output == "fixture answer"
    assert note.writes == ["approved fixture"]
    assert len(requests) == 3
    queued = next(event for event in events if event["type"] == "tool_queued")
    assert queued["tool"] == note.name
    assert queued["arguments"] == '{"text": "approved fixture"}'
    assert [event["type"] for event in events].count("tool_started") == 1
    assert [event["type"] for event in events].count("tool_completed") == 1
    assert len(permissions) == 1
    assert permissions[0]["call_id"] == queued["call_id"]
    assert permissions[0]["action"] == ""


async def test_real_sdk_cli_folds_steer_into_the_running_turn(tmp_path: Path) -> None:
    """A message queued while a tool runs reaches the model with the tool result."""
    await require_pinned_cli()
    from apps.harness.contracts.steering import SteeringChannel

    delivered: list[str] = []

    async def deliver(entries: list[Any]) -> None:
        delivered.extend(entry.content for entry in entries)

    channel = SteeringChannel(deliver=deliver)

    async def steer_while_tool_waits() -> None:
        channel.submit("Please call the file steered.txt instead")
        # Give the input feed time to hand the message to the CLI.
        await asyncio.sleep(1)

    (
        result,
        _events,
        questions,
        requests,
        _perm,
        _store,
        _acc,
    ) = await run_local_cli_fixture(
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
        steering=channel,
        question_hook=steer_while_tool_waits,
    )
    assert len(questions) == 1
    assert delivered == ["Please call the file steered.txt instead"]
    assert result.output == "fixture answer"
    # Title generation also sees the text; only the agent conversation counts.
    conversation = [request for request in requests if request.get("tools")]
    # One request per model turn: the steer joined the tool-result turn instead
    # of starting a separate turn after the answer.
    assert len(conversation) == 2
    folded = [
        message
        for message in conversation[-1]["messages"]
        if message["role"] == "user" and "tool_result" in json.dumps(message["content"])
    ]
    assert len(folded) == 1
    assert "steered.txt" in json.dumps(folded[0]["content"])
    assert channel.pending() == []


async def test_claude_mcp_child_scope_uses_approved_parent_identity(
    fake_accessor, monkeypatch
):
    from unittest.mock import AsyncMock

    tools = default_tool_registry()
    execute = AsyncMock(return_value=ToolResult(output="ok"))
    monkeypatch.setattr(tools, "execute", execute)
    engine, bridge, _options, _events = bridge_case(fake_accessor, registry=tools)
    bridge.queue_mcp_call(
        "mcp_computer-use_cua_repl_desktop", {"action": "start"}, "child-call"
    )
    engine.tool_events["child-call"] = {
        "permission_decision": "allow",
        "parent_tool_use_id": "delegate-call",
        "agent_name": "general",
        "depth": 1,
    }
    result = await engine._mcp_handler("mcp_computer-use_cua_repl_desktop")(
        {"action": "start"}
    )
    assert not result["is_error"]
    assert execute.call_args.args[2].agent_scope == "claude:delegate-call"
    ended = AsyncMock()
    monkeypatch.setattr(
        "apps.harness.engines.claude.engine.close_desktop_agent_scope", ended
    )
    await engine._send(
        {"type": "subtask_finished", "parent_tool_use_id": "delegate-call"}
    )
    ended.assert_awaited_once_with(tools, "claude:delegate-call")


def test_project_key_follows_the_guest_native_cwd() -> None:
    """Restore and the session mirror bind to the key the guest CLI uses."""
    from claude_agent_sdk import project_key_for_directory

    from apps.harness.access.guest import LINUX_GUEST, WINDOWS_GUEST
    from apps.harness.engines.claude.session_files import claude_project_key

    assert claude_project_key("/workspace", LINUX_GUEST) == (
        project_key_for_directory("/workspace")
    )
    assert claude_project_key("/workspace", WINDOWS_GUEST) == "C--workspace"
    assert claude_project_key("/workspace/my app", WINDOWS_GUEST) == (
        "C--workspace-my-app"
    )
    with pytest.raises(ValueError, match="outside"):
        claude_project_key("/srv", WINDOWS_GUEST)


async def test_native_edit_snapshots_map_windows_paths() -> None:
    """Native Write/Edit diffs survive the Windows CLI's path spelling."""
    from apps.harness.access.guest import WINDOWS_GUEST
    from apps.harness.engines.claude.message_projection import (
        NativeFileChangeTracker,
    )
    from apps.harness.tests.fakes import FakeAccessor

    accessor = FakeAccessor(files={"/workspace/src/a.py": b"old"})
    accessor.guest = WINDOWS_GUEST
    tracker = NativeFileChangeTracker(accessor)
    before = await tracker.capture_before(
        "Edit", {"file_path": "C:\\workspace\\src\\a.py"}
    )
    assert before is not None
    assert before.path == "/workspace/src/a.py"
    assert before.text == "old"
    assert await tracker.capture_before("Write", {"file_path": "C:\\a.py"}) is None
    assert NativeFileChangeTracker.safe_workspace_path("C:\\workspace\\a") == (
        "/workspace/C:\\workspace\\a"
    )
    assert (
        NativeFileChangeTracker.safe_workspace_path("/c/workspace/a", WINDOWS_GUEST)
        == "/workspace/a"
    )
