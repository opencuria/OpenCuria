"""Tests for projecting one Codex turn's text, usage, plan and items."""

from __future__ import annotations

from typing import Any

import pytest

from apps.harness.engines.codex import turn_stream
from apps.harness.engines.codex.carry import CodexState
from apps.harness.engines.codex.events import CodexEventProjector
from apps.harness.engines.codex.turn_stream import CodexTurnStream, token_usage
from apps.harness.providers.base import Usage

SECRET = "sk-live-0123456789abcdef"


class Recorder:
    """Collects the turn's events and the projector's tool events."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.projected: list[dict[str, Any]] = []

    async def send(self, event: dict[str, Any]) -> None:
        self.sent.append(event)

    async def emit(self, event: dict[str, Any], parent: str | None) -> None:
        self.projected.append(event)

    async def no_images(self, item: dict[str, Any]) -> list[dict[str, Any]]:
        return []

    def deltas(self, field: str) -> str:
        return "".join(
            event["delta"].get(field, "")
            for event in self.sent
            if event["type"] == "part_updated"
        )


def _stream(
    recorder: Recorder,
    usage_total: dict[str, Any] | None = None,
    *,
    resumed: CodexState | None = None,
) -> CodexTurnStream:
    projector = CodexEventProjector(
        emit=recorder.emit,
        model=lambda: "chatgpt/gpt-6.1-sol",
        is_managed_tool=lambda name: False,
        image_attachments=recorder.no_images,
    )
    return CodexTurnStream(
        send=recorder.send,
        projector=projector,
        secret_values=[SECRET],
        usage_total=usage_total,
        resumed=resumed,
    )


def _snapshot(prompt: int, completion: int, total: int) -> dict[str, int]:
    return {"inputTokens": prompt, "outputTokens": completion, "totalTokens": total}


@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        {"inputTokens": 1, "outputTokens": 2},
        {**_snapshot(1, 2, 3), "inputTokens": -1},
        {**_snapshot(1, 2, 3), "totalTokens": True},
        {**_snapshot(1, 2, 3), "outputTokens": 2.0},
    ],
)
def test_token_snapshots_need_three_non_negative_integers(value) -> None:
    assert token_usage(value) is None


def test_token_snapshots_read_inclusive_counts() -> None:
    assert token_usage(_snapshot(10, 2, 12)) == Usage(
        prompt_tokens=10, completion_tokens=2, total_tokens=12
    )


async def test_text_and_reasoning_deltas_stream_redacted() -> None:
    recorder = Recorder()
    stream = _stream(recorder)
    await stream.notification(
        "item/agentMessage/delta", {"itemId": "a", "delta": "key " + SECRET[:6]}
    )
    await stream.notification(
        "item/agentMessage/delta", {"itemId": "a", "delta": SECRET[6:] + " done"}
    )
    await stream.notification(
        "item/reasoning/summaryTextDelta", {"itemId": "r", "delta": "thinking"}
    )
    await stream.notification("item/agentMessage/delta", {"itemId": 1, "delta": "x"})
    await stream.item(
        {"id": "a", "type": "agentMessage", "text": "ignored"}, completed=True
    )
    assert SECRET not in str(recorder.sent)
    assert recorder.deltas("text") == "key [redacted] done"
    assert recorder.deltas("reasoning").startswith("thinkin")


async def test_item_and_turn_text_are_bounded(monkeypatch) -> None:
    monkeypatch.setattr(turn_stream, "MAX_ITEM_TEXT_BYTES", 4)
    monkeypatch.setattr(turn_stream, "MAX_TURN_TEXT_BYTES", 6)
    stream = _stream(Recorder())
    delta = "item/agentMessage/delta"
    await stream.notification(delta, {"itemId": "a", "delta": "ééx"[:2]})
    with pytest.raises(ValueError, match="item text exceeds limit"):
        await stream.notification(delta, {"itemId": "a", "delta": "x"})
    stream = _stream(Recorder())
    await stream.notification(delta, {"itemId": "a", "delta": "abcd"})
    with pytest.raises(ValueError, match="aggregate text exceeds limit"):
        await stream.notification(delta, {"itemId": "b", "delta": "abc"})
    with pytest.raises(ValueError, match="completed item exceeds limit"):
        await stream.item(
            {"id": "c", "type": "agentMessage", "text": "abcde"}, completed=True
        )


async def test_completed_text_adds_only_the_unstreamed_suffix() -> None:
    recorder = Recorder()
    stream = _stream(recorder)
    await stream.notification(
        "item/agentMessage/delta", {"itemId": "a", "delta": "Hello"}
    )
    await stream.item(
        {"id": "a", "type": "agentMessage", "text": "Hello world"}, completed=True
    )
    assert recorder.deltas("text") == "Hello world"
    assert stream.output() == "Hello world"
    # A repeated completion never appends the text again.
    await stream.item(
        {"id": "a", "type": "agentMessage", "text": "Hello world"}, completed=True
    )
    assert recorder.deltas("text") == "Hello world"


async def test_a_revised_answer_replaces_the_output_without_duplicate_text() -> None:
    recorder = Recorder()
    stream = _stream(recorder)
    await stream.notification(
        "item/agentMessage/delta", {"itemId": "a", "delta": "Draft"}
    )
    await stream.item(
        {"id": "a", "type": "agentMessage", "text": "Final answer"}, completed=True
    )
    assert stream.output() == "Final answer"
    assert recorder.deltas("text") == "Draft"


async def test_completed_items_without_deltas_stream_their_snapshot() -> None:
    recorder = Recorder()
    stream = _stream(recorder)
    await stream.item(
        {"id": "r", "type": "reasoning", "summary": ["one", "two"]}, completed=True
    )
    await stream.item(
        {"id": "a", "type": "agentMessage", "text": "Answer"}, completed=True
    )
    assert recorder.deltas("reasoning") == "one\ntwo"
    assert recorder.deltas("text") == "Answer"
    assert stream.output() == "Answer"


async def test_memory_citations_become_memory_items() -> None:
    recorder = Recorder()
    stream = _stream(recorder)
    await stream.item(
        {
            "id": "a",
            "type": "agentMessage",
            "text": "Using memory",
            "memoryCitation": {"path": "memories/notes.md"},
        },
        completed=True,
    )
    completed = [e for e in recorder.projected if e["type"] == "tool_completed"]
    assert [(e["call_id"], e["tool"]) for e in completed] == [("a:memory", "memory")]
    assert recorder.deltas("text") == "Using memory"


async def test_compaction_user_messages_and_anonymous_items() -> None:
    recorder = Recorder()
    stream = _stream(recorder)
    await stream.item({"id": "c", "type": "contextCompaction"}, completed=False)
    assert recorder.sent == []
    await stream.item({"id": "c", "type": "contextCompaction"}, completed=True)
    assert recorder.sent == [{"type": "compaction", "auto": True}]
    await stream.item({"id": "u", "type": "userMessage", "text": "hi"}, completed=True)
    await stream.item({"type": "commandExecution"}, completed=True)
    assert recorder.projected == []
    assert stream.items == {}


async def test_tool_items_reach_the_projector_until_the_item_limit(
    monkeypatch,
) -> None:
    recorder = Recorder()
    stream = _stream(recorder)
    command = {"id": "t1", "type": "commandExecution", "command": "ls"}
    await stream.notification("item/started", {"item": command})
    assert [(e["type"], e["tool"]) for e in recorder.projected] == [
        ("tool_queued", "bash"),
        ("tool_started", "bash"),
    ]
    monkeypatch.setattr(turn_stream, "MAX_TURN_ITEMS", 1)
    await stream.item({"id": "a", "type": "agentMessage", "text": "x"}, completed=True)
    with pytest.raises(ValueError, match="item count limit"):
        await stream.item(
            {"id": "b", "type": "agentMessage", "text": "y"}, completed=True
        )


async def test_turn_usage_is_the_difference_to_the_thread_baseline() -> None:
    recorder = Recorder()
    stream = _stream(recorder, usage_total=_snapshot(100, 10, 110))
    await stream.notification(
        "thread/tokenUsage/updated",
        {"tokenUsage": {"total": _snapshot(130, 25, 155)}},
    )
    assert stream.usage == Usage(
        prompt_tokens=30, completion_tokens=15, total_tokens=45
    )
    assert stream.usage_total == _snapshot(130, 25, 155)
    assert recorder.sent == []
    await stream.notification(
        "thread/tokenUsage/updated", {"tokenUsage": {"total": _snapshot(5, 5, 10)}}
    )
    assert stream.usage == Usage()
    assert stream.step_finish_event() == {
        "type": "step_finish",
        "step": 1,
        "tokens": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "cost": 0.0,
    }


@pytest.mark.parametrize(
    ("window", "length"), [(200_000, 200_000), (0, None), (True, None)]
)
async def test_the_last_request_measures_context_occupancy(window, length) -> None:
    recorder = Recorder()
    stream = _stream(recorder)
    await stream.notification(
        "thread/tokenUsage/updated",
        {"tokenUsage": {"last": _snapshot(40, 2, 42), "modelContextWindow": window}},
    )
    context = {"prompt_tokens": 40, "completion_tokens": 2, "total_tokens": 42}
    if length is not None:
        context["context_length"] = length
    assert recorder.sent == [
        {"type": "part_updated", "step": 1, "delta": {"context": context}}
    ]
    assert stream.step_finish_event()["context"] == context
    await stream.notification("thread/tokenUsage/updated", {"tokenUsage": "garbage"})
    assert len(recorder.sent) == 1


async def test_the_native_plan_becomes_the_todo_list() -> None:
    recorder = Recorder()
    stream = _stream(recorder)
    await stream.plan(
        {
            "plan": [
                {"step": "Read", "status": "completed"},
                {"step": "Edit", "status": "inProgress"},
                {"step": "Test", "status": "unknown"},
                "not a step",
            ]
        }
    )
    assert recorder.sent == [
        {
            "type": "todo_updated",
            "step": 1,
            "native": True,
            "todos": [
                {"content": "Read", "status": "completed"},
                {"content": "Edit", "status": "in_progress"},
                {"content": "Test", "status": "pending"},
                {},
            ],
        }
    ]


async def test_only_a_plan_without_steps_clears_the_todo_list() -> None:
    recorder = Recorder()
    stream = _stream(recorder)
    await stream.plan({})
    await stream.plan({"plan": None})
    assert recorder.sent == []
    await stream.plan({"plan": []})
    assert recorder.sent == [
        {"type": "todo_updated", "step": 1, "native": True, "todos": []}
    ]


async def test_a_turn_from_another_worker_goes_on_with_its_text_and_usage() -> None:
    recorder = Recorder()
    before = CodexState("thread", "note", Usage(10, 5, 15, 0.0), output="Before. ")
    stream = _stream(recorder, _snapshot(110, 55, 165), resumed=before)
    assert stream.output() == "Before. "
    assert stream.usage == before.usage
    await stream.notification(
        "item/completed",
        {"item": {"id": "m", "type": "agentMessage", "text": "After."}},
    )
    await stream.notification(
        "thread/tokenUsage/updated", {"tokenUsage": {"total": _snapshot(120, 60, 180)}}
    )
    assert stream.output() == "Before. After."
    assert recorder.deltas("text") == "After."
    assert stream.usage == Usage(20, 10, 30, 0.0)


async def test_the_total_a_thread_was_resumed_with_is_not_used_again() -> None:
    """It lacks what Codex did not report before the interrupt."""
    before = CodexState("thread", "note", Usage(20, 10, 30, 0.0))
    stream = _stream(Recorder(), _snapshot(110, 55, 165), resumed=before)
    stream.count_from(_snapshot(100, 50, 150))
    assert stream.usage == before.usage
    assert stream.usage_total == _snapshot(100, 50, 150)
    await stream.notification(
        "thread/tokenUsage/updated", {"tokenUsage": {"total": _snapshot(110, 55, 165)}}
    )
    assert stream.usage == Usage(30, 15, 45, 0.0)


async def test_a_response_counts_once_when_the_turn_leaves() -> None:
    """Codex may report its total although it was interrupted, or not."""
    stream = _stream(Recorder())
    total = {"tokenUsage": {"total": _snapshot(10, 5, 15)}}
    await stream.notification("thread/tokenUsage/updated", total)
    stream.leave([Usage(20, 10, 30), Usage(1, 1, 2)])
    late = {"tokenUsage": {"total": _snapshot(31, 16, 47)}}
    await stream.notification("thread/tokenUsage/updated", late)
    assert stream.usage == Usage(31, 16, 47)
    assert stream.usage_total == _snapshot(10, 5, 15), "the thread tells it again"


async def test_a_turn_that_leaves_shows_no_text_it_does_not_finish() -> None:
    """The model writes it again in the next worker."""
    recorder = Recorder()
    stream = _stream(recorder)
    await stream.notification(
        "item/agentMessage/delta", {"itemId": "m", "delta": "Finished "}
    )
    stream.whole_text_only = True
    await stream.notification("item/agentMessage/delta", {"itemId": "m", "delta": "te"})
    await stream.notification("item/agentMessage/delta", {"itemId": "n", "delta": "Un"})
    # The end of what is streamed is held back in case a secret begins there.
    assert recorder.deltas("text") == "Finished"
    await stream.notification(
        "item/completed",
        {"item": {"id": "m", "type": "agentMessage", "text": "Finished text."}},
    )
    assert recorder.deltas("text") == "Finished text."
    assert stream.output() == "Finished text."
