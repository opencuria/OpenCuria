"""Streaming durability, event ordering and bounded database work per delta."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from typing import Any

import pytest
from asgiref.sync import async_to_sync, sync_to_async
from django.db import connection, connections
from structlog.testing import capture_logs

from apps.harness.models.sessions import HarnessMessage, HarnessPart
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs import stream_buffer
from apps.harness.runs.timeline import FRONTEND_EVENT_PART, tail_remainder
from apps.harness.services import HarnessService
from common.exceptions import ConflictError
from tests.apps.harness.support.helpers import parts_for_message

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
async def close_worker_connections(transactional_db: None) -> AsyncIterator[None]:
    """Close the async tests' thread-local connections before database teardown."""
    yield
    await sync_to_async(connections.close_all)()


def _stream(workspace: Any) -> tuple[Any, HarnessMessage, HarnessPart, HarnessService]:
    session = HarnessSessionRepository.create(
        workspace_id=workspace.id, organization_id=workspace.organization_id
    )
    message = HarnessMessageRepository.create(
        session_id=session.id, role="assistant", content="existing "
    )
    part = HarnessPartRepository.create(
        message_id=message.id,
        type="text",
        state="running",
        output=message.content,
        meta={"step": 3},
    )
    service = HarnessService()
    service.run_registry.attach_context(str(session.id), {"text_part_id": str(part.id)})
    return session, message, part, service


async def test_stream_is_committed_before_emit_and_preserves_kind_boundaries(
    harness_workspace: Any,
) -> None:
    """Every forwarded delta is already durable; reasoning stays out of content."""
    session, message, part, service = await sync_to_async(_stream)(harness_workspace)
    observed = []

    def snapshot(part_id: str) -> tuple[str, str, bool]:
        return (
            HarnessMessage.objects.get(id=message.id).content,
            HarnessPart.objects.get(id=part_id).output,
            connection.in_atomic_block,
        )

    async def emit(event: str, data: dict[str, Any]) -> None:
        assert event == FRONTEND_EVENT_PART
        observed.append(await sync_to_async(snapshot)(data["part_id"]))

    service._emit = emit
    for delta in ({"text": "one"}, {"reasoning": "think\n"}, {"text": "two"}):
        await service.on_runner_event(
            session, message, {"type": "part_updated", "delta": delta, "step": 3}
        )
    await service.timeline.settle_stream(session)
    assert observed == [
        ("existing one", "existing one", False),
        ("existing one", "think\n", False),
        ("existing onetwo", "two", False),
    ]
    parts = await sync_to_async(parts_for_message)(message.id)
    assert [(row.type, row.state) for row in parts] == [
        ("text", "completed"),
        ("reasoning", "completed"),
        ("text", "running"),
    ]
    assert parts[0].id == part.id
    assert parts[1].display["summary"] == "think"


@pytest.mark.parametrize("failed_table", ["harness_message", "harness_part"])
def test_text_stream_failure_rolls_back_both_writes(
    harness_workspace: Any, failed_table: str
) -> None:
    """A failed message write leaves neither a partial delta nor an emitted event."""
    session, message, part, service = _stream(harness_workspace)
    emitted = []

    async def emit(event: str, data: dict[str, Any]) -> None:
        emitted.append(data)

    def fail_write(
        execute: Any, sql: str, params: Any, many: bool, context: Any
    ) -> Any:
        result = execute(sql, params, many, context)
        if sql.startswith("UPDATE") and f'"{failed_table}"' in sql:
            raise RuntimeError("synthetic write failure")
        return result

    service._emit = emit
    with (
        connection.execute_wrapper(fail_write),
        pytest.raises(RuntimeError, match="synthetic write failure"),
    ):
        async_to_sync(service.on_runner_event)(
            session, message, {"type": "part_updated", "delta": {"text": "lost"}}
        )
    assert message.content == "existing "
    message.refresh_from_db()
    part.refresh_from_db()
    assert message.content == part.output == "existing "
    assert not emitted


async def test_cancel_during_text_write_keeps_part_and_message_consistent(
    harness_workspace: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancellation cannot land between independently committed text writes."""
    session, message, part, service = await sync_to_async(_stream)(harness_workspace)
    entered, release = threading.Event(), threading.Event()
    original_save = HarnessMessage.save
    emitted = []

    def paused_save(self: HarnessMessage, *args: Any, **kwargs: Any) -> None:
        entered.set()
        assert release.wait(timeout=5)
        original_save(self, *args, **kwargs)

    async def emit(event: str, data: dict[str, Any]) -> None:
        emitted.append(data)

    service._emit = emit
    monkeypatch.setattr(HarnessMessage, "save", paused_save)
    task = asyncio.create_task(
        service.on_runner_event(
            session, message, {"type": "part_updated", "delta": {"text": "tail"}}
        )
    )
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
    finally:
        release.set()
        result = await asyncio.gather(task, return_exceptions=True)
    assert isinstance(result[0], asyncio.CancelledError)
    # Queue a read on the same thread-sensitive worker, after its write completes.
    await sync_to_async(message.refresh_from_db)()
    await sync_to_async(part.refresh_from_db)()
    assert message.content == part.output == "existing tail"
    assert not emitted


async def test_concurrent_text_events_remain_ordered(harness_workspace: Any) -> None:
    """The existing session event lock still serializes concurrent producers."""
    session, message, part, service = await sync_to_async(_stream)(harness_workspace)
    emitted = []

    async def emit(event: str, data: dict[str, Any]) -> None:
        emitted.append(data["delta"]["text"])

    service._emit = emit
    deltas = [f"{index}," for index in range(30)]
    await asyncio.gather(
        *[
            service.on_runner_event(
                session, message, {"type": "part_updated", "delta": {"text": delta}}
            )
            for delta in deltas
        ]
    )
    await service.timeline.settle_stream(session)
    await sync_to_async(message.refresh_from_db)()
    await sync_to_async(part.refresh_from_db)()
    assert message.content == part.output == "existing " + "".join(deltas)
    assert "".join(emitted) == "".join(deltas)


async def test_each_piece_says_where_it_belongs_in_its_part(
    harness_workspace: Any,
) -> None:
    """Also after another worker began the part, and counted like the clients do."""
    session, message, _part, service = await sync_to_async(_stream)(harness_workspace)
    pieces = []

    async def emit(event: str, data: dict[str, Any]) -> None:
        pieces.append((*data["delta"].items(), data["text_offset"]))

    service._emit = emit
    for delta in (
        {"text": "done \U0001f389"},
        {"text": " and"},
        {"reasoning": "hm"},
        {"reasoning": "."},
        {"text": "next"},
    ):
        await service.on_runner_event(
            session, message, {"type": "part_updated", "delta": delta, "step": 3}
        )
        await service.timeline.settle_stream(session)
    assert pieces == [
        (("text", "done \U0001f389"), len("existing ")),
        (("text", " and"), len("existing done ") + 2),
        (("reasoning", "hm"), 0),
        (("reasoning", "."), 2),
        (("text", "next"), 0),
    ]


async def test_a_burst_of_deltas_costs_two_writes(
    harness_workspace: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cost of streaming follows time, not the number of tokens."""
    monkeypatch.setattr(stream_buffer, "WRITE_INTERVAL", 3600.0)
    session, message, part, service = await sync_to_async(_stream)(harness_workspace)
    original_save = HarnessMessage.save
    written: list[str] = []
    emitted: list[str] = []

    def counted_save(self: HarnessMessage, *args: Any, **kwargs: Any) -> None:
        written.append(self.content)
        original_save(self, *args, **kwargs)

    async def emit(event: str, data: dict[str, Any]) -> None:
        emitted.append(data["delta"]["text"])

    monkeypatch.setattr(HarnessMessage, "save", counted_save)
    service._emit = emit
    deltas = [f"{index}," for index in range(200)]
    for delta in deltas:
        await service.on_runner_event(
            session, message, {"type": "part_updated", "delta": {"text": delta}}
        )
    await service.timeline.settle_stream(session)

    assert written == ["existing 0,", "existing " + "".join(deltas)]
    assert emitted == ["0,", "".join(deltas[1:])]
    await sync_to_async(part.refresh_from_db)()
    assert part.output == written[-1]


async def test_another_event_first_stores_the_text_before_it(
    harness_workspace: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tool call never appears before the text the model wrote ahead of it."""
    monkeypatch.setattr(stream_buffer, "WRITE_INTERVAL", 3600.0)
    session, message, _, service = await sync_to_async(_stream)(harness_workspace)
    emitted: list[dict[str, Any]] = []

    async def emit(event: str, data: dict[str, Any]) -> None:
        emitted.append(data["delta"])

    service._emit = emit
    for text in ("I ", "look "):
        await service.on_runner_event(
            session, message, {"type": "part_updated", "delta": {"text": text}}
        )
    await service.on_runner_event(
        session, message, {"type": "tool_queued", "call_id": "c1", "tool": "read"}
    )

    assert [next(iter(delta)) for delta in emitted] == ["text", "text", "tool_started"]
    parts = await sync_to_async(parts_for_message)(message.id)
    assert [(row.type, row.state, row.output) for row in parts] == [
        ("text", "completed", "existing I look "),
        ("tool", "pending", ""),
    ]


async def test_text_no_database_takes_holds_up_nothing(
    harness_workspace: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Half an emoji or NUL costs that character, not the rest of the run."""
    monkeypatch.setattr(stream_buffer, "WRITE_INTERVAL", 3600.0)
    session, message, _, service = await sync_to_async(_stream)(harness_workspace)
    emitted: list[dict[str, Any]] = []

    async def emit(event: str, data: dict[str, Any]) -> None:
        emitted.append(data["delta"])

    service._emit = emit
    deltas = ["Hi ", "\ud83d", "\ude00", " a\x00b", "\ud83d"]
    for text in deltas:
        await service.on_runner_event(
            session, message, {"type": "part_updated", "delta": {"text": text}}
        )
    await service.on_runner_event(
        session, message, {"type": "tool_queued", "call_id": "c1", "tool": "read"}
    )

    assert emitted[:2] == [{"text": "Hi "}, {"text": "\U0001f600 a\ufffdb\ufffd"}]
    assert next(iter(emitted[2])) == "tool_started"
    await sync_to_async(message.refresh_from_db)()
    assert message.content == "existing Hi \U0001f600 a\ufffdb\ufffd"
    # The raw final answer adds nothing that could fail to be stored.
    assert tail_remainder(message.content, "existing " + "".join(deltas)) == ""


async def test_a_superseded_worker_stores_no_buffered_text(
    harness_workspace: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The write guard is asked at the write, and its refusal ends the run's text."""
    monkeypatch.setattr(stream_buffer, "WRITE_INTERVAL", 3600.0)
    session, message, _, service = await sync_to_async(_stream)(harness_workspace)
    refused = False

    async def guard() -> None:
        if refused:
            raise ConflictError("run ownership was superseded")

    context = service.run_registry.get_context(str(session.id))
    context["write_guard"] = guard
    for text in ("mine ", "too late"):
        await service.on_runner_event(
            session, message, {"type": "part_updated", "delta": {"text": text}}
        )
    refused = True

    with pytest.raises(ConflictError):
        await service.on_runner_event(
            session, message, {"type": "step_start", "step": 4}
        )
    with capture_logs() as logs:
        await service.timeline.settle_stream(session)

    assert [log["event"] for log in logs] == ["harness_stream_not_settled"]
    await sync_to_async(message.refresh_from_db)()
    assert message.content == "existing mine "
