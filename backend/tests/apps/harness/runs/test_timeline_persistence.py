"""Native runs persist parts, tool media and replayable history consistently."""

from __future__ import annotations

import json
import os
import uuid
from typing import Any

import pytest
from asgiref.sync import sync_to_async

from apps.harness.contracts.runs import StartRunOptions
from apps.harness.media.tool_media import tool_media_path
from apps.harness.models.sessions import HarnessPart
from apps.harness.providers.base import (
    Delta,
    Usage,
)
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.timeline import FRONTEND_EVENT_PART, tail_remainder
from apps.harness.tools.truncate import MAX_BYTES
from tests.apps.harness.support.fakes import FakeAccessor, FakeProvider, text_step
from tests.apps.harness.support.helpers import (
    acreate_session,
    attach_run_context,
    create_session,
    finish_run,
    make_service,
    parts_for_message,
    parts_for_session,
)

pytestmark = pytest.mark.django_db(transaction=True)


async def test_history_built_from_db_not_params(harness_workspace) -> None:
    """Follow-up runs include earlier persisted turns as history."""
    seen: list[dict[str, Any]] = []

    class RecordingProvider(FakeProvider):
        async def chat_stream(self, model, messages, tools, opts=None):
            seen.append(
                {
                    "roles": [m.role for m in messages],
                    "texts": [m.content for m in messages],
                }
            )
            yield Delta(text="ok", usage=Usage(1, 1, 2))

    recording = RecordingProvider([text_step("ok")])
    service, _, _ = make_service(provider=recording)
    session = await acreate_session(harness_workspace)
    org_id = harness_workspace.organization_id
    await service.start_run(
        session,
        "first",
        StartRunOptions(organization_id=org_id, workspace_id=str(harness_workspace.id)),
    )
    await finish_run(service, session.id)
    await service.start_run(
        session,
        "second",
        StartRunOptions(organization_id=org_id, workspace_id=str(harness_workspace.id)),
    )
    await finish_run(service, session.id)
    assert len(seen) == 2
    # History contains the first turn exactly once; the active prompt is
    # appended by the runner, not replayed from persisted messages as well.
    assert seen[0]["texts"].count("first") == 1
    assert seen[1]["texts"].count("first") == 1
    assert seen[1]["texts"].count("second") == 1


async def test_build_history_truncates_huge_tool_output(harness_workspace) -> None:
    """Persisted oversized tool parts are clipped before the provider sees them."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace)
    HarnessMessageRepository.create(
        session_id=session.id, role="user", content="grep Force"
    )
    assistant = HarnessMessageRepository.create(
        session_id=session.id,
        role="assistant",
        content="searching",
    )
    part = HarnessPartRepository.create(
        message_id=assistant.id,
        type="tool",
        state="completed",
        call_id="call-grep",
        title="grep Force",
        input={"tool": "grep", "arguments": '{"pattern":"Force"}'},
        output="x" * (MAX_BYTES + 8_000),
    )
    history = await service.history.build(session)
    tool_msg = next(message for message in history if message.role == "tool")
    assert isinstance(tool_msg.content, str)
    preview = tool_msg.content.split("\n\n...", 1)[0]
    assert len(preview.encode("utf-8")) <= MAX_BYTES
    assert len(tool_msg.content) < len(part.output)


async def test_tool_completed_event_persists_attachments_in_meta(
    harness_workspace,
) -> None:
    """tool_completed media lands in the workspace; meta keeps only its path."""
    import base64

    os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
    accessor = FakeAccessor()
    service, _, events = make_service(accessor=accessor)
    session = await acreate_session(harness_workspace)
    assistant = HarnessMessageRepository.create(session_id=session.id, role="assistant")
    big = "A" * 100
    await service.on_runner_event(
        session,
        assistant,
        {
            "type": "tool_queued",
            "step": 1,
            "call_id": "call-img",
            "tool": "read",
            "title": "Read cat.png",
            "arguments": "{}",
        },
    )
    await service.on_runner_event(
        session,
        assistant,
        {
            "type": "tool_completed",
            "step": 1,
            "call_id": "call-img",
            "tool": "read",
            "output": "Image read successfully",
            "attachments": [
                {
                    "type": "file",
                    "mime": "image/png",
                    "url": f"data:image/png;base64,{big}",
                    "filename": "cat.png",
                },
                {"type": "file", "mime": "image/png", "url": "not-a-data-url"},
            ],
        },
    )
    parts = [part for part in parts_for_session(session.id) if part.type == "tool"]
    assert len(parts) == 1
    assert parts[0].state == "completed"
    assert parts[0].output == "Image read successfully"
    image = base64.b64decode(big)
    path = tool_media_path("image/png", image)
    assert parts[0].meta.get("attachments") == [
        {"type": "file", "mime": "image/png", "path": path, "filename": "cat.png"}
    ]
    assert accessor.written == {path: image}
    assert big not in json.dumps(parts[0].meta)
    # tool_started meta (step) survives the completed merge (no replace).
    assert parts[0].meta.get("step") == 1
    assert parts[0].display["tool"] == "read"
    completed_deltas = [
        item.get("delta", {})
        for item in events
        if item.get("event") == FRONTEND_EVENT_PART
        and "tool_completed" in (item.get("delta") or {})
    ]
    assert completed_deltas
    assert completed_deltas[0]["tool_completed"] == "read"
    assert completed_deltas[0]["display"]["tool"] == "read"
    assert "output" not in completed_deltas[0]
    assert "attachments" not in completed_deltas[0]
    assert big not in str(events)


async def test_tool_media_write_failure_never_persists_bytes(
    harness_workspace,
) -> None:
    """An unwritable workspace drops the attachment instead of storing base64."""
    accessor = FakeAccessor(error=OSError("workspace stopped"))
    service, _, _ = make_service(accessor=accessor)
    session = await acreate_session(harness_workspace)
    assistant = await sync_to_async(HarnessMessageRepository.create)(
        session_id=session.id, role="assistant", content=""
    )
    attach_run_context(service, session, assistant)
    await service.on_runner_event(
        session,
        assistant,
        {"type": "tool_queued", "step": 1, "call_id": "call-img", "tool": "read"},
    )
    await service.on_runner_event(
        session,
        assistant,
        {
            "type": "tool_completed",
            "step": 1,
            "call_id": "call-img",
            "tool": "read",
            "output": "Image read successfully",
            "attachments": [
                {
                    "type": "file",
                    "mime": "image/png",
                    "url": "data:image/png;base64,AAAA",
                    "filename": "cat.png",
                }
            ],
        },
    )
    part = next(
        part
        for part in await sync_to_async(parts_for_session)(session.id)
        if part.type == "tool"
    )
    assert part.state == "completed"
    assert "attachments" not in part.meta
    assert accessor.written == {}


async def test_large_tool_payloads_are_not_emitted(
    harness_workspace,
) -> None:
    """Live deltas stay small while the persisted part retains full detail."""
    accessor = FakeAccessor()
    service, _, events = make_service(accessor=accessor)
    session = await acreate_session(harness_workspace)
    assistant = await sync_to_async(HarnessMessageRepository.create)(
        session_id=session.id, role="assistant", content=""
    )
    attach_run_context(service, session, assistant)

    secret = "WRITE-CONTENT-SHOULD-STAY-SERVER-SIDE"
    arguments = json.dumps({"path": "/workspace/large.py", "content": secret * 4000})
    attachment_data = "A" * 160_000
    await service.on_runner_event(
        session,
        assistant,
        {
            "type": "tool_queued",
            "step": 1,
            "call_id": "large-call",
            "tool": "write",
            "title": "Write /workspace/large.py",
            "arguments": arguments,
        },
    )
    await service.on_runner_event(
        session,
        assistant,
        {
            "type": "tool_started",
            "step": 1,
            "call_id": "large-call",
            "tool": "write",
            "title": "Write /workspace/large.py",
            "arguments": arguments,
        },
    )
    output = "TOOL-OUTPUT-SECRET-" * 12_000
    await service.on_runner_event(
        session,
        assistant,
        {
            "type": "tool_completed",
            "step": 1,
            "call_id": "large-call",
            "tool": "write",
            "output": output,
            "attachments": [
                {
                    "type": "file",
                    "mime": "image/png",
                    "url": f"data:image/png;base64,{attachment_data}",
                    "filename": "large.png",
                }
            ],
        },
    )

    stored = parts_for_message(assistant.id)
    tool_part = next(part for part in stored if part.type == "tool")
    assert tool_part.input["arguments"] == arguments
    assert tool_part.output == output
    assert tool_part.meta["attachments"][0]["path"] in accessor.written
    assert attachment_data not in json.dumps(tool_part.meta)

    socket_json = json.dumps(events)
    assert len(socket_json) < 20_000
    for private in (secret, attachment_data, output):
        assert private not in socket_json
    tool_deltas = [
        item["delta"]
        for item in events
        if item.get("event") == FRONTEND_EVENT_PART
        and any(
            key in item.get("delta", {}) for key in ("tool_started", "tool_completed")
        )
    ]
    assert [delta["state"] for delta in tool_deltas] == [
        "pending",
        "running",
        "completed",
    ]
    assert all("arguments" not in delta for delta in tool_deltas)
    assert all(
        "output" not in delta and "attachments" not in delta for delta in tool_deltas
    )


async def test_tool_error_socket_payload_is_bounded_and_sanitized(
    harness_workspace,
) -> None:
    """An error does not forward potentially untrusted tool output verbatim."""
    service, _, events = make_service()
    session = await acreate_session(harness_workspace)
    assistant = await sync_to_async(HarnessMessageRepository.create)(
        session_id=session.id, role="assistant", content=""
    )
    attach_run_context(service, session, assistant)
    error = "ERROR-SECRET-" + "x" * 20_000
    await service.on_runner_event(
        session,
        assistant,
        {
            "type": "tool_queued",
            "step": 1,
            "call_id": "failed-call",
            "tool": "bash",
            "title": "Run command",
            "arguments": "{}",
        },
    )
    await service.on_runner_event(
        session,
        assistant,
        {
            "type": "tool_error",
            "step": 1,
            "call_id": "failed-call",
            "tool": "bash",
            "error": error,
        },
    )
    failure = next(
        item["delta"]
        for item in events
        if item.get("event") == FRONTEND_EVENT_PART
        and "tool_error" in item.get("delta", {})
    )
    assert failure["tool_error"] == "Tool failed"
    assert failure["state"] == "error"
    assert len(json.dumps(failure)) < 1000
    assert error not in json.dumps(events)
    part = parts_for_message(assistant.id)[0]
    assert part.output == error
    assert part.state == "error"


async def test_text_part_is_per_step_so_final_answer_stays_after_tools(
    harness_workspace,
) -> None:
    """Text closes DB-side on step_finish; next step gets a fresh part."""
    service, _, _events = make_service()
    session = await acreate_session(harness_workspace)
    assistant = await sync_to_async(HarnessMessageRepository.create)(
        session_id=session.id, role="assistant", content=""
    )
    attach_run_context(service, session, assistant)
    await service.on_runner_event(session, assistant, {"type": "step_start", "step": 1})
    await service.on_runner_event(
        session,
        assistant,
        {"type": "part_updated", "delta": {"text": "I'll look"}, "step": 1},
    )
    first_id = service.run_registry.get_context(str(session.id)).get("text_part_id")
    assert first_id
    await service.on_runner_event(
        session,
        assistant,
        {"type": "step_finish", "step": 1, "tokens": {}, "cost": 0.0},
    )
    assert service.run_registry.get_context(str(session.id)).get("text_part_id") is None
    await service.on_runner_event(
        session,
        assistant,
        {
            "type": "tool_queued",
            "step": 1,
            "call_id": "c1",
            "tool": "read",
            "title": "Read AGENTS.md",
            "arguments": "{}",
        },
    )
    await service.on_runner_event(session, assistant, {"type": "step_start", "step": 2})
    await service.on_runner_event(
        session,
        assistant,
        {"type": "part_updated", "delta": {"text": "Done"}, "step": 2},
    )
    second_id = service.run_registry.get_context(str(session.id)).get("text_part_id")
    assert second_id
    assert second_id != first_id
    parts = parts_for_session(session.id)
    by_id = {str(part.id): part for part in parts if part.type == "text"}
    assert by_id[first_id].state == "completed"
    assert by_id[first_id].output == "I'll look"
    assert by_id[first_id].meta.get("step") == 1
    assert by_id[second_id].state == "running"
    assert by_id[second_id].output == "Done"
    assert by_id[second_id].meta.get("step") == 2
    ordered = [part.type for part in parts if part.type in {"text", "tool"}]
    assert ordered == ["text", "tool", "text"]


async def test_a_step_that_begins_again_before_it_finished_keeps_its_part(
    harness_workspace,
) -> None:
    """The next worker of a run asks for the step the last one had begun."""
    service, _, events = make_service()
    session = await acreate_session(harness_workspace)
    assistant = await sync_to_async(HarnessMessageRepository.create)(
        session_id=session.id, role="assistant", content=""
    )
    attach_run_context(service, session, assistant)
    start = {"type": "step_start", "step": 1}
    finish = {"type": "step_finish", "step": 1, "tokens": {}, "cost": 0.0}
    for event in (start, start, finish, start):
        await service.on_runner_event(session, assistant, event)
    first, finished, new = parts_for_message(assistant.id)
    assert [(part.type, part.state) for part in (first, finished, new)] == [
        ("step-start", "completed"),
        ("step-finish", "completed"),
        ("step-start", "running"),
    ]
    begun = [event["part_id"] for event in events if "step_start" in event["delta"]]
    assert begun == [str(first.id), str(first.id), str(new.id)]


def test_part_positions_sequential_with_tied_timestamps(harness_workspace) -> None:
    """Parts allocate 0..n positions per message in creation order."""
    from django.utils import timezone

    session = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.organization_id,
        title="tied-parts",
        agent_name="build",
        mode="build",
        model="fake-model",
    )
    assistant = HarnessMessageRepository.create(
        session_id=session.id, role="assistant", content=""
    )
    p1 = HarnessPartRepository.create(
        message_id=assistant.id, type="text", state="completed", output="a"
    )
    p2 = HarnessPartRepository.create(
        message_id=assistant.id, type="tool", state="completed", call_id="c1"
    )
    p3 = HarnessPartRepository.create(
        message_id=assistant.id, type="text", state="completed", output="b"
    )
    stamp = timezone.now()
    from apps.harness.models.sessions import HarnessPart as _Part

    _Part.objects.filter(id__in=[p1.id, p2.id, p3.id]).update(created_at=stamp)
    ordered = parts_for_message(assistant.id)
    assert [p.id for p in ordered] == [p1.id, p2.id, p3.id]
    assert [p.position for p in ordered] == [0, 1, 2]


async def test_text_tool_text_observed_order_and_live_ids(harness_workspace) -> None:
    """text/tool/text persists in observed order; live events carry ids."""
    service, _, events = make_service()
    session = await acreate_session(harness_workspace)
    assistant = await sync_to_async(HarnessMessageRepository.create)(
        session_id=session.id, role="assistant", content=""
    )
    attach_run_context(service, session, assistant)

    await service.on_runner_event(
        session,
        assistant,
        {"type": "part_updated", "delta": {"text": "before "}, "step": 1},
    )
    await service.on_runner_event(
        session,
        assistant,
        {
            "type": "tool_queued",
            "step": 1,
            "call_id": "call-1",
            "tool": "read",
            "title": "Read a.txt",
            "arguments": "{}",
        },
    )
    await service.on_runner_event(
        session,
        assistant,
        {
            "type": "tool_started",
            "step": 1,
            "call_id": "call-1",
            "tool": "read",
            "title": "Read a.txt",
            "arguments": "{}",
        },
    )
    await service.on_runner_event(
        session,
        assistant,
        {
            "type": "tool_completed",
            "step": 1,
            "call_id": "call-1",
            "tool": "read",
            "output": "contents",
        },
    )
    await service.on_runner_event(
        session,
        assistant,
        {"type": "part_updated", "delta": {"text": "after"}, "step": 1},
    )

    parts = parts_for_message(assistant.id)
    assert [p.type for p in parts] == ["text", "tool", "text"]
    assert [p.position for p in parts] == [0, 1, 2]
    assert parts[0].output == "before "
    assert parts[1].state == "completed"
    assert parts[1].output == "contents"
    assert parts[2].output == "after"

    part_events = [e for e in events if e.get("event") == FRONTEND_EVENT_PART]
    assert part_events
    for payload in part_events:
        assert payload.get("message_id") == str(assistant.id)
    text_events = [e for e in part_events if "text" in (e.get("delta") or {})]
    assert len(text_events) == 2
    assert text_events[0]["part_id"] == str(parts[0].id)
    assert text_events[1]["part_id"] == str(parts[2].id)
    assert text_events[0]["part_id"] != text_events[1]["part_id"]
    queued = [
        e for e in part_events if (e.get("delta") or {}).get("tool_started") == "read"
    ]
    assert len(queued) == 2  # tool_queued + tool_started, same part_id
    assert queued[0]["part_id"] == str(parts[1].id)
    assert queued[1]["part_id"] == str(parts[1].id)


async def test_execute_run_tail_remainder_creates_text_part_without_duplicates(
    harness_workspace,
) -> None:
    """A non-streamed tail is appended once to content and to a text part."""
    service, _, _events = make_service()
    session = await acreate_session(harness_workspace)
    assistant = await sync_to_async(HarnessMessageRepository.create)(
        session_id=session.id, role="assistant", content="streamed "
    )
    await sync_to_async(HarnessPartRepository.create)(
        message_id=assistant.id, type="text", state="running", output="streamed "
    )
    attach_run_context(service, session, assistant)
    await service.timeline.append_tail_text(session, assistant, "tail words")
    await sync_to_async(HarnessMessageRepository.append_content)(
        assistant, "tail words"
    )
    assistant.refresh_from_db()
    assert assistant.content == "streamed tail words"
    parts = parts_for_message(assistant.id)
    assert "".join(p.output for p in parts if p.type == "text") == "streamed tail words"
    assert tail_remainder("abc", "abc") == ""
    assert tail_remainder("abc", "abcdef") == "def"
    assert tail_remainder("abcdef", "abc") == ""
    assert tail_remainder("", "hello") == "hello"
    assert tail_remainder("already streamed", "different final") == ""


async def test_build_history_keeps_text_between_tool_calls(harness_workspace) -> None:
    """Follow-up replay must keep text/tool/text/tool/final-text in order."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace)
    await sync_to_async(HarnessMessageRepository.create)(
        session_id=session.id, role="user", content="inspect files"
    )
    assistant = await sync_to_async(HarnessMessageRepository.create)(
        session_id=session.id, role="assistant", content="before between after"
    )
    for kind, output, call_id in [
        ("text", "before ", ""),
        ("tool", "first result", "first"),
        ("text", "between ", ""),
        ("tool", "second result", "second"),
        ("text", "after", ""),
    ]:
        await sync_to_async(HarnessPartRepository.create)(
            message_id=assistant.id,
            type=kind,
            state="completed",
            output=output,
            call_id=call_id,
            input={"tool": "read", "arguments": "{}"} if call_id else {},
        )
    history = await service.history.build(session)
    assert [(m.role, m.content, m.tool_call_id) for m in history] == [
        ("user", "inspect files", None),
        ("assistant", "before ", None),
        ("tool", "first result", "first"),
        ("assistant", "between ", None),
        ("tool", "second result", "second"),
        ("assistant", "after", None),
    ]
    assert [m.tool_calls[0]["id"] for m in history if m.tool_calls] == [
        "first",
        "second",
    ]


async def test_emit_frontend_adds_cached_part_position(harness_workspace) -> None:
    """Part deltas carry the persisted part position, cached per run."""
    session = create_session(harness_workspace)
    assistant = HarnessMessageRepository.create(
        session_id=session.id, role="assistant", content=""
    )
    HarnessPartRepository.create(message_id=assistant.id, type="text")
    part = HarnessPartRepository.create(message_id=assistant.id, type="text")
    events: list[dict[str, Any]] = []
    service, _provider, _events = make_service(events=events)
    service.run_registry.attach_context(str(session.id), {})
    payload = {"session_id": str(session.id), "part_id": str(part.id)}

    await service.emit_frontend(FRONTEND_EVENT_PART, dict(payload), "ws")
    HarnessPart.objects.filter(id=part.id).delete()
    await service.emit_frontend(FRONTEND_EVENT_PART, dict(payload), "ws")
    await service.emit_frontend(
        FRONTEND_EVENT_PART,
        {"session_id": str(session.id), "part_id": str(uuid.uuid4())},
        "ws",
    )

    assert [event.get("part_position") for event in events] == [1, 1, None]
