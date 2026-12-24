"""Real pinned Claude CLI contract tests against the local SSE fixture only."""

from __future__ import annotations

import asyncio
import base64
import json
import shlex
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from apps.harness.access.guest import LINUX_GUEST
from apps.harness.agents.definitions import get_agent
from apps.harness.engines.claude.message_projector import CONTROL_CHANNEL_REFUSAL
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.prompts.opencuria import opencuria_context
from apps.harness.tools import default_tool_registry
from tests.apps.harness.engines.claude.claude_fixtures import FixtureSessionStore
from tests.apps.harness.engines.claude.claude_fixtures import (
    require_pinned_cli as _require_pinned_cli,
)
from tests.apps.harness.engines.claude.cli_fixtures import (
    CliRun,
    api_final_message,
    api_tool_message,
    run_local_cli_fixture,
)
from tests.apps.harness.support.fakes import TINY_PNG


def _system_text(request: dict[str, Any]) -> str:
    """Flatten the system prompt as sent to Anthropic by the real CLI."""
    system = request.get("system")
    if isinstance(system, str):
        return system
    if isinstance(system, list):
        return "\n".join(
            str(block.get("text") or "") for block in system if isinstance(block, dict)
        )
    return ""


def _tool_schemas(request: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the provider-facing schemas captured by the local endpoint."""
    tools = request.get("tools")
    return (
        [item for item in tools if isinstance(item, dict)]
        if isinstance(tools, list)
        else []
    )


def _assert_cli_permission_mode(accessor: Any, mode: str) -> None:
    """Ensure the real CLI retains OpenCuria's mode without permission bypasses."""
    argv = accessor.opened[0]["argv"]
    assert argv[argv.index("--permission-mode") + 1] == (
        "plan" if mode == "plan" else "default"
    )
    assert "bypassPermissions" not in argv
    assert "--dangerously-skip-permissions" not in argv
    settings_path = argv[argv.index("--settings") + 1]
    settings = json.loads(accessor.guest_path(settings_path).read_text())
    assert "bypassPermissions" not in json.dumps(settings)
    assert "auto_approve" not in json.dumps(settings)


def _bash_write_command(path: Path, content: str, output: str) -> str:
    """Build a Python-plus-shell command with observable output and a file write."""
    python_script = "print(6)"
    return " ".join(
        [
            " ".join(shlex.quote(item) for item in ("python3", "-c", python_script)),
            "&&",
            "printf",
            shlex.quote(content),
            ">",
            shlex.quote(str(path)),
            "&&",
            "printf",
            shlex.quote(output),
        ]
    )


def _minimal_pdf() -> bytes:
    """Build a tiny one-page PDF with a valid cross-reference table."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 1 1] >>",
    ]
    payload = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(len(payload))
        payload.extend(f"{index} 0 obj\n".encode())
        payload.extend(body)
        payload.extend(b"\nendobj\n")
    xref_offset = len(payload)
    payload.extend(b"xref\n0 4\n0000000000 65535 f \n")
    for offset in offsets[1:]:
        payload.extend(f"{offset:010d} 00000 n \n".encode())
    payload.extend(
        b"trailer\n<< /Root 1 0 R /Size 4 >>\nstartxref\n"
        + f"{xref_offset}\n".encode()
        + b"%%EOF\n"
    )
    return bytes(payload)


async def test_real_cli_reuses_binding_with_minimal_extension_in_plan(
    tmp_path: Path,
) -> None:
    """Native history resumes without adding OpenCuria-composed project context."""
    await _require_pinned_cli()
    session_id = "c391aac1-8040-46ce-bcac-ff26a7f66324"
    store = FixtureSessionStore()
    context_path = tmp_path / "workspace" / "AGENTS.md"
    context_path.parent.mkdir(parents=True, exist_ok=True)
    context_path.write_text("BUILD_CONTEXT_MARKER: original project rules\n")

    build = await run_local_cli_fixture(
        tmp_path,
        tool_name="",
        tool_arguments={},
        tools=default_tool_registry(),
        prompt="Remember the build-history marker: ORIGINAL_USER_TURN.",
        store=store,
        session_id=session_id,
        cwd="/workspace",
    )
    external_id = str(build.result.metadata["external_session_id"])
    assert external_id
    uuid.UUID(external_id)
    _assert_cli_permission_mode(build.accessor, "build")
    assert not any(
        "BUILD_CONTEXT_MARKER" in _system_text(item) for item in build.requests
    )

    context_path.write_text("PLAN_CONTEXT_MARKER: revised project rules\n")
    plan_target = "resumed-plan-bash.txt"
    plan = await run_local_cli_fixture(
        tmp_path,
        tool_name="Bash",
        tool_arguments={
            "command": _bash_write_command(
                Path(plan_target),
                "resumed plan file contents",
                "resumed plan command output",
            )
        },
        tools=default_tool_registry(),
        prompt="Continue the build-history marker and execute the scoped check.",
        store=store,
        session_id=session_id,
        external_session_id=external_id,
        cwd="/workspace",
        mode="plan",
    )

    assert plan.result.metadata["external_session_id"] == external_id
    _assert_cli_permission_mode(plan.accessor, "plan")
    assert plan.permissions == []
    assert plan.accessor.guest_path(f"/workspace/{plan_target}").read_text() == (
        "resumed plan file contents"
    )
    plan_bash = [
        event
        for event in plan.events
        if event.get("type") == "tool_completed" and event.get("tool") == "bash"
    ]
    assert len(plan_bash) == 1
    assert "resumed plan command output" in plan_bash[0]["output"]
    _assert_resumed_from_one_store(build, plan, store, external_id, session_id)
    _assert_plan_resume_prompt(build, plan)


def _assert_resumed_from_one_store(
    build: CliRun,
    plan: CliRun,
    store: FixtureSessionStore,
    external_id: str,
    session_id: str,
) -> None:
    """The plan turn resumed the build turn's transcript from the same store."""
    assert build.store is store
    assert plan.store is store
    assert f"--resume={external_id}" in plan.accessor.opened[0]["argv"]
    assert store.load_calls == [("-workspace", external_id, "")]
    assert any(
        key[1] == external_id
        and any("ORIGINAL_USER_TURN" in json.dumps(entry) for entry in rows)
        for key, rows in store.entries.items()
    )
    managed_session_root = f"/harness/claude/{session_id}/"
    assert managed_session_root in " ".join(build.accessor.opened[0]["argv"])
    assert managed_session_root in " ".join(plan.accessor.opened[0]["argv"])
    assert build.accessor.opened[0]["guest_cwd"] == plan.accessor.opened[0]["guest_cwd"]


def _assert_plan_resume_prompt(build: CliRun, plan: CliRun) -> None:
    """Resumed history carries the turns, not composed OpenCuria project context."""

    system_text = "\n".join(_system_text(item) for item in plan.requests)
    assert "# Available tools" not in system_text
    assert "PLAN_CONTEXT_MARKER" not in system_text
    assert "BUILD_CONTEXT_MARKER" not in system_text
    assert "Remember the build-history marker" not in system_text
    assert "ORIGINAL_USER_TURN" in json.dumps(plan.requests)
    assert "Continue the build-history marker" in json.dumps(plan.requests)
    root_requests = [
        request for request in build.requests + plan.requests if _tool_schemas(request)
    ]
    assert root_requests
    for request in root_requests:
        system = _system_text(request)
        assert system.count(opencuria_context(get_agent("build"), LINUX_GUEST)) == 1
        assert "Claude Code" in system
        assert get_agent("build").system_prompt not in system
        assert get_agent("plan").system_prompt not in system


async def test_real_cli_explicit_bash_deny_blocks_without_approval_or_execution(
    tmp_path: Path,
) -> None:
    """An explicit Bash deny blocks dispatch without asking for approval."""
    await _require_pinned_cli()
    target = "explicit-deny-must-not-write.txt"
    command = _bash_write_command(Path(target), "must not exist", "denied output")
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
        tool_arguments={"command": command},
        tools=default_tool_registry(),
        evaluator=PermissionEvaluator(global_rules={"bash": {command: "deny"}}),
        prompt="Try the explicitly denied command.",
        cwd="/workspace",
        mode="plan",
    )

    assert result.output == "fixture answer"
    _assert_cli_permission_mode(accessor, "plan")
    assert permissions == []
    assert not accessor.guest_path(f"/workspace/{target}").exists()
    assert not any(
        event.get("type") in {"tool_started", "tool_completed"}
        and event.get("tool") == "bash"
        for event in events
    )


@pytest.mark.parametrize("mode", ["plan", "build"])
@pytest.mark.parametrize("permission_response", ["once", "reject"])
async def test_real_cli_explicit_bash_ask_calls_back_and_honors_response(
    tmp_path: Path, mode: str, permission_response: str
) -> None:
    """Explicit scoped Bash ask invokes approval and honors approve or reject."""
    await _require_pinned_cli()
    target = "explicit-ask-must-not-write.txt"
    command = _bash_write_command(Path(target), "must not exist", "denied output")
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
        tool_arguments={"command": command},
        tools=default_tool_registry(),
        evaluator=PermissionEvaluator(global_rules={"bash": {command: "ask"}}),
        prompt="Try the explicitly approval-gated command.",
        cwd="/workspace",
        mode=mode,
        permission_response=permission_response,
    )

    assert result.output == "fixture answer"
    _assert_cli_permission_mode(accessor, mode)
    assert len(permissions) == 1
    assert permissions[0]["tool"] == "bash"
    assert permissions[0]["key"] == "permission"
    assert permissions[0]["action"] == command
    if permission_response == "once":
        assert accessor.guest_path(f"/workspace/{target}").read_text() == (
            "must not exist"
        )
        assert any(
            event.get("type") == "tool_started" and event.get("tool") == "bash"
            for event in events
        )
        assert any(
            event.get("type") == "tool_completed" and event.get("tool") == "bash"
            for event in events
        )
        assert "6" in next(
            event["output"]
            for event in events
            if event.get("type") == "tool_completed" and event.get("tool") == "bash"
        )
        return
    assert not accessor.guest_path(f"/workspace/{target}").exists()
    assert any(
        event.get("type") == "tool_error" and event.get("tool") == "bash"
        for event in events
    )
    assert not any(
        event.get("type") in {"tool_started", "tool_completed"}
        and event.get("tool") == "bash"
        for event in events
    )


async def test_real_cli_root_plan_write_still_requires_explicit_approval(
    tmp_path: Path,
) -> None:
    """Plan-mode native Write keeps its approval gate absent global overrides."""
    await _require_pinned_cli()
    target = tmp_path / "workspace" / "root-plan-write.txt"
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
        tool_name="Write",
        tool_arguments={
            "file_path": str(target),
            "content": "approved plan write",
        },
        tools=default_tool_registry(),
        prompt="Write the requested plan scratch file.",
        cwd="/workspace",
        mode="plan",
    )

    assert result.output == "fixture answer"
    _assert_cli_permission_mode(accessor, "plan")
    assert len(permissions) == 1
    assert permissions[0]["tool"] == "write"
    assert permissions[0]["action"] == str(target)
    assert accessor.guest_path(str(target)).read_text() == "approved plan write"
    assert any(
        event.get("type") == "tool_completed" and event.get("tool") == "write"
        for event in events
    )


def _content_blocks(request: dict[str, Any]) -> list[dict[str, Any]]:
    """Return every content block of a model request's messages."""
    return [
        block
        for message in request.get("messages", [])
        for block in (message.get("content") or [])
        if isinstance(block, dict)
    ]


def _has_document(request: dict[str, Any]) -> bool:
    """Return whether a model request carries a document block."""
    return any(block.get("type") == "document" for block in _content_blocks(request))


async def test_real_cli_hydrates_png_and_pdf_file_references_once(
    tmp_path: Path,
) -> None:
    """File references arrive as native Anthropic media blocks without tools."""
    await _require_pinned_cli()
    pdf = _minimal_pdf()
    prompt = (
        "Inspect @file:/workspace/screenshot.png and "
        "@file:/workspace/report.pdf attached"
    )
    run = await run_local_cli_fixture(
        tmp_path,
        tool_name="",
        tool_arguments={},
        tools=default_tool_registry(),
        prompt=prompt,
        cwd="/workspace",
        fixture_files={"screenshot.png": TINY_PNG, "report.pdf": pdf},
    )

    assert run.result.output == "fixture answer"
    user_requests = [request for request in run.requests if _has_document(request)]
    assert len(user_requests) == 1
    media_names = [
        str(item.get("name") or "") for item in _tool_schemas(user_requests[0])
    ]
    assert "Read" in media_names
    assert len(media_names) == len(set(media_names))
    media_blocks = _content_blocks(user_requests[0])
    images = [block for block in media_blocks if block.get("type") == "image"]
    documents = [block for block in media_blocks if block.get("type") == "document"]
    assert len(images) == len(documents) == 1
    assert images[0]["source"]["media_type"] == "image/png"
    assert base64.b64decode(images[0]["source"]["data"]) == TINY_PNG
    assert documents[0]["source"]["media_type"] == "application/pdf"
    assert base64.b64decode(documents[0]["source"]["data"]) == pdf
    flattened_text = "".join(
        str(block.get("text") or "")
        for block in media_blocks
        if block.get("type") == "text"
    )
    assert "/workspace/screenshot.png" in flattened_text
    assert "/workspace/report.pdf" in flattened_text
    assert all(block.get("type") != "tool_use" for block in media_blocks)


async def _delegated_child_run(
    tmp_path: Path, task_args: dict[str, str], mode: str
) -> tuple[CliRun, dict[str, Any]]:
    """Run until the real CLI starts the native Task child; return its request.

    The pinned CLI may expose the delegated-call wire name as Task or Agent;
    both real schemas are tried with the helper's local SSE fixture.
    """
    for candidate in ("Task", "Agent"):
        run = await run_local_cli_fixture(
            tmp_path / candidate,
            tool_name=candidate,
            tool_arguments=task_args,
            tools=default_tool_registry(),
            prompt=f"Delegate this fixture request to {task_args['subagent_type']}.",
            cwd="/workspace",
            mode=mode,
            fixture_files={
                "AGENTS.md": b"CHILD_PROJECT_CONTEXT_MARKER: scoped rules\n"
            },
        )
        for request in run.requests:
            user_messages = [
                message
                for message in request.get("messages", [])
                if message.get("role") == "user"
            ]
            if task_args["prompt"] in json.dumps(user_messages):
                return run, request
    pytest.fail("The real CLI did not start the native Task child")


@pytest.mark.parametrize("subagent_type", ["general", "explore"])
@pytest.mark.parametrize("mode", ["build", "plan"])
async def test_real_cli_task_child_gets_shared_context_and_scoped_tools(
    tmp_path: Path,
    subagent_type: str,
    mode: str,
) -> None:
    """Native Task/Agent children receive product context within their tool scope."""
    await _require_pinned_cli()
    task_args = {
        "description": f"Inspect the {subagent_type} fixture scope.",
        "prompt": "CHILD_TASK_MARKER: Read the fixture context and summarize it.",
        "subagent_type": subagent_type,
    }
    run, child_request = await _delegated_child_run(tmp_path, task_args, mode)
    assert run.result.output == "fixture answer"
    system = _system_text(child_request)
    task_calls = [
        event
        for event in run.events
        if event.get("type") == "tool_started" and event.get("tool") == "task"
    ]
    assert len(task_calls) == 1
    task_call = json.loads(task_calls[0]["arguments"])
    assert task_call["description"] == task_args["description"]
    assert task_call["prompt"] == task_args["prompt"]
    assert task_call["subagent_type"] == subagent_type
    assert "CHILD_PROJECT_CONTEXT_MARKER" not in system
    assert system.count(opencuria_context(get_agent(subagent_type), LINUX_GUEST)) == 1
    assert "# OpenCuria tools" not in system
    assert "# Environment" not in system

    names = [str(item.get("name") or "") for item in _tool_schemas(child_request)]
    assert "Read" in names
    # The todo list belongs to the main agent.
    assert not any("todo" in name.lower() for name in names)
    assert {"TaskCreate", "TaskUpdate", "TaskList", "TaskGet"}.isdisjoint(names)
    if subagent_type == "explore":
        assert "starting development servers" not in system
        forbidden = {"Write", "Edit", "NotebookEdit", "Task", "Agent"}
        assert forbidden.isdisjoint(names)
        assert not any(name.startswith("mcp__") for name in names)
        assert not any(
            name.lower() in {"question", "askuserquestion"}
            or name.lower().startswith("process_")
            for name in names
        )


_WORKFLOW_SCRIPT = """export const meta = {
  name: 'count-notes', description: 'Count notes', phases: [{ title: 'Count' }],
}
phase('Count')
return await parallel([
  () => agent('WORKFLOW-AGENT-A read a.txt', { label: 'count-a' }),
  () => agent('WORKFLOW-AGENT-B read b.txt', { label: 'count-b' }),
])
"""


def _ultracode_responder(payload: dict[str, Any], index: int) -> bytes:
    """Root launches one Workflow; each of its two agents reads one file."""
    messages = payload.get("messages") or []
    history = json.dumps(messages)
    first = json.dumps(messages[:1])
    tools = {str(item.get("name") or "") for item in payload.get("tools") or []}
    for marker, name in (("WORKFLOW-AGENT-A", "a.txt"), ("WORKFLOW-AGENT-B", "b.txt")):
        if marker in first:
            if '"tool_result"' in history:
                return api_final_message(f"agent-{index}")
            return api_tool_message(
                "Read",
                f"read-{marker[-1]}-{index}",
                {"file_path": f"/workspace/{name}"},
            )
    if "Workflow" in tools and '"tool_result"' not in history:
        return api_tool_message(
            "Workflow", "workflow-call", {"script": _WORKFLOW_SCRIPT}
        )
    return api_final_message(f"root-{index}")


async def test_real_cli_ultracode_projects_each_workflow_agent_as_scoped_child(
    tmp_path: Path,
) -> None:
    """Ultracode offers Workflow and admits its agents with general scope."""
    await _require_pinned_cli()
    child_events: list[tuple[str, dict[str, Any]]] = []
    (
        result,
        events,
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
        prompt="Count both notes.",
        cwd="/workspace",
        effort="ultracode",
        responder=_ultracode_responder,
        child_events=child_events,
        fixture_files={"a.txt": b"one\ntwo\n", "b.txt": b"three\n"},
    )

    argv = accessor.opened[0]["argv"]
    assert argv[argv.index("--effort") + 1] == "ultracode"
    assert "Workflow" in argv[argv.index("--tools") + 1].split(",")
    assert result.metadata["reasoning_effort"] == "ultracode"
    assert result.output == "fixture answer"

    # The streamed tool_use is queued before its input arrives; the hook-time
    # start carries the resolved title.
    workflow = [
        event
        for event in events
        if event.get("type") == "tool_started"
        and event.get("call_id") == "workflow-call"
    ]
    assert workflow
    assert workflow[0]["title"] == "Workflow: count-notes"
    assert any(
        event.get("type") == "tool_completed"
        and event.get("call_id") == "workflow-call"
        for event in events
    )

    started = [event for event in events if event.get("type") == "subtask_started"]
    finished = [event for event in events if event.get("type") == "subtask_finished"]
    agent_ids = {event["subtask_id"] for event in started}
    assert len(agent_ids) == 2
    assert all(event["agent"] == "general" for event in started)
    assert all(event["parent_tool_use_id"] == event["subtask_id"] for event in started)
    assert {event["description"] for event in started} == {
        "count-notes · agent 1",
        "count-notes · agent 2",
    }
    assert {event["subtask_id"] for event in finished} == agent_ids
    assert all(event["status"] == "completed" for event in finished)

    # Each agent's Read passes OpenCuria's gate in its own child transcript
    # (the host-side fixture CLI then reports the guest path as missing).
    reads = [
        (parent, event)
        for parent, event in child_events
        if event.get("type") == "tool_started"
        and str(event.get("call_id", "")).startswith("read-")
    ]
    assert {parent for parent, _event in reads} == agent_ids
    assert not [
        event
        for _parent, event in child_events
        if event.get("type") == "tool_error"
        and any(
            reason in str(event.get("error", ""))
            for reason in ("Unmapped", "Denied", "unavailable")
        )
    ]
    agent_requests = [
        request
        for request in requests
        if "WORKFLOW-AGENT" in json.dumps(request["messages"][:1])
    ]
    assert len(agent_requests) == 4


_AFTER_COMMAND = "echo AFTER_NOTIFICATION"


def _background_responder(
    background: str, *, after: str = _AFTER_COMMAND
) -> Callable[[dict[str, Any], int], bytes]:
    """Start *background* in the background and end the turn; once the CLI
    reports the task, run *after* in a follow-up turn (empty: just answer)."""

    def respond(payload: dict[str, Any], index: int) -> bytes:
        history = json.dumps(payload.get("messages") or [])
        if not payload.get("tools"):
            return api_final_message(f"title-{index}")
        if "bg-call" not in history:
            return api_tool_message(
                "Bash",
                "bg-call",
                {"command": background, "run_in_background": True},
            )
        if after and "task-notification" in history and "after-call" not in history:
            return api_tool_message("Bash", "after-call", {"command": after})
        return api_final_message(f"answer-{index}")

    return respond


async def test_real_cli_follow_up_turn_after_a_background_shell_is_gated(
    tmp_path: Path,
) -> None:
    """The turn a finished background shell wakes still runs OpenCuria's gate."""
    await _require_pinned_cli()
    run = await run_local_cli_fixture(
        tmp_path,
        tool_name="",
        tool_arguments={},
        tools=default_tool_registry(),
        evaluator=PermissionEvaluator(global_rules={"bash": {_AFTER_COMMAND: "ask"}}),
        prompt="Run the check in the background, then report.",
        cwd="/workspace",
        responder=_background_responder("sleep 1; echo BG_DONE"),
    )

    assert CONTROL_CHANNEL_REFUSAL not in json.dumps(run.requests)
    assert [p["action"] for p in run.permissions] == [_AFTER_COMMAND]
    after = [
        event
        for event in run.events
        if event.get("call_id") == "after-call"
        and event.get("type") in {"tool_started", "tool_completed", "tool_error"}
    ]
    assert [event["type"] for event in after] == ["tool_started", "tool_completed"]
    assert "AFTER_NOTIFICATION" in after[-1]["output"]


async def test_real_cli_delivers_a_steer_while_a_background_shell_runs(
    tmp_path: Path,
) -> None:
    """A message typed while the agent waits wakes it at once, in the same run."""
    await _require_pinned_cli()
    from apps.harness.contracts.steering import SteeringChannel

    delivered: list[str] = []

    async def deliver(entries: list[Any]) -> None:
        delivered.extend(entry.content for entry in entries)

    channel = SteeringChannel(deliver=deliver)
    respond = _background_responder("sleep 4; echo BG_DONE", after="")

    def steer_after_the_turn(payload: dict[str, Any], index: int) -> bytes:
        body = respond(payload, index)
        history = json.dumps(payload.get("messages") or [])
        if b"answer-" in body and "STEER_MARKER" not in history:
            # The turn ends now; the shell keeps running for seconds.
            asyncio.get_running_loop().call_later(
                0.5, channel.submit, "STEER_MARKER how far is it?"
            )
        return body

    run = await run_local_cli_fixture(
        tmp_path,
        tool_name="",
        tool_arguments={},
        tools=default_tool_registry(),
        prompt="Run the suite in the background.",
        cwd="/workspace",
        steering=channel,
        responder=steer_after_the_turn,
    )

    assert delivered == ["STEER_MARKER how far is it?"]
    assert channel.pending() == []
    conversation = [json.dumps(r["messages"]) for r in run.requests if r.get("tools")]
    steered = next(i for i, text in enumerate(conversation) if "STEER_MARKER" in text)
    notified = next(
        i for i, text in enumerate(conversation) if "task-notification" in text
    )
    # The steer reached the agent before the shell finished, not after the run.
    assert steered < notified
    assert "task-notification" not in conversation[steered]


async def test_real_cli_stops_background_tasks_that_outlive_the_wait(
    tmp_path: Path, settings: Any
) -> None:
    """A task running past the wait is stopped while the channel is open."""
    await _require_pinned_cli()
    settings.CLAUDE_BACKGROUND_TASK_WAIT_SECONDS = 1
    loop = asyncio.get_running_loop()
    started = loop.time()
    with capture_logs() as logs:
        run = await run_local_cli_fixture(
            tmp_path,
            tool_name="",
            tool_arguments={},
            tools=default_tool_registry(),
            prompt="Start the server in the background.",
            cwd="/workspace",
            responder=_background_responder("sleep 120", after=""),
        )

    assert loop.time() - started < 30
    assert run.result.finish_reason == "stop"
    events = [log["event"] for log in logs]
    assert "claude_background_task_wait_exceeded" in events
    assert "claude_background_tasks_unsettled" not in events


async def test_real_cli_stop_while_waiting_for_a_background_task_is_immediate(
    tmp_path: Path,
) -> None:
    """Stopping a run that waits for a background shell ends it at once."""
    await _require_pinned_cli()
    loop = asyncio.get_running_loop()
    respond = _background_responder("sleep 120", after="")
    stop_at: list[float] = []

    def stop_after_the_turn(payload: dict[str, Any], index: int) -> bytes:
        body = respond(payload, index)
        if b"answer-" in body:
            stop_at.append(loop.time() + 0.5)
            loop.call_later(0.5, run.cancel)
        return body

    run = asyncio.ensure_future(
        run_local_cli_fixture(
            tmp_path,
            tool_name="",
            tool_arguments={},
            tools=default_tool_registry(),
            prompt="Start the server in the background.",
            cwd="/workspace",
            responder=stop_after_the_turn,
        )
    )
    with pytest.raises(asyncio.CancelledError):
        await run
    assert stop_at
    assert loop.time() - stop_at[0] < 10
