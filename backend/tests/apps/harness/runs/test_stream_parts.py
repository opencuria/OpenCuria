"""Streamed text goes into the open part of its run, wherever the run is."""

from __future__ import annotations

from typing import Any

import pytest
from asgiref.sync import sync_to_async

from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.repositories.run_fence import RunOwnershipLostError
from apps.harness.runs.stream_buffer import StreamChunk, StreamKind
from apps.harness.runs.stream_parts import StreamParts
from tests.apps.harness.support.helpers import create_session

pytestmark = pytest.mark.django_db(transaction=True)


class Answer:
    """One streaming answer and the contexts its run has in each worker."""

    def __init__(self, workspace: Any) -> None:
        self.session: HarnessSession = create_session(workspace)
        self.message: HarnessMessage = HarnessMessageRepository.create(
            session_id=self.session.id, role="assistant"
        )
        self.context: dict[str, Any] = {}
        self.streams = StreamParts(
            messages=HarnessMessageRepository,
            parts=HarnessPartRepository,
            run_context=lambda _id: self.context,
        )

    async def stream(self, text: str, kind: StreamKind = "text") -> tuple[str, int]:
        """Store *text*; return its part and where it starts there."""
        chunk = StreamChunk(self.session, self.message, kind, 1, text)
        return await self.streams.store(chunk), chunk.offset

    def parts(self) -> list[tuple[str, str, str]]:
        rows = HarnessPart.objects.filter(message=self.message).order_by("created_at")
        return [(row.type, row.output, row.state) for row in rows]


@pytest.fixture
async def answer(harness_workspace: Any) -> Answer:
    return await sync_to_async(Answer)(harness_workspace)


async def test_text_and_reasoning_never_share_a_part(answer: Answer) -> None:
    first, _ = await answer.stream("one ")
    assert await answer.stream("two") == (first, 4)
    await answer.stream("why", "reasoning")
    later, offset = await answer.stream("three")
    assert (later != first, offset) == (True, 0)
    assert await sync_to_async(answer.parts)() == [
        ("text", "one two", "completed"),
        ("reasoning", "why", "completed"),
        ("text", "three", "running"),
    ]


async def test_offsets_count_as_the_clients_do(answer: Answer) -> None:
    await answer.stream("a\N{GRINNING FACE}")
    _, offset = await answer.stream("b")
    assert offset == 3


async def test_the_next_worker_goes_on_in_the_open_part(answer: Answer) -> None:
    part, _ = await answer.stream("said there, ")
    # What a run takes along: which part is open, not how far it got.
    answer.context = {"text_part_id": part}
    assert await answer.stream("said ") == (part, 12)
    assert await answer.stream("here") == (part, 17)
    assert await sync_to_async(answer.parts)() == [
        ("text", "said there, said here", "running")
    ]


async def test_closing_ends_the_open_parts_once(answer: Answer) -> None:
    part, _ = await answer.stream("over")
    await answer.streams.close(str(answer.session.id))
    assert await sync_to_async(answer.parts)() == [("text", "over", "completed")]
    await answer.streams.close(str(answer.session.id))
    following, _ = await answer.stream("next")
    assert following != part


async def test_a_part_that_was_deleted_meanwhile_stops_nothing(answer: Answer) -> None:
    part, _ = await answer.stream("gone", "reasoning")
    await HarnessPart.objects.filter(id=part).adelete()
    answer.context.pop("stream_end")
    assert await answer.stream("lost", "reasoning") == (part, 0)
    await answer.streams.close(str(answer.session.id))
    assert await sync_to_async(answer.parts)() == []


async def test_a_worker_that_lost_the_run_stores_nothing(answer: Answer) -> None:
    async def guard() -> None:
        raise RunOwnershipLostError

    answer.context = {"write_guard": guard}
    with pytest.raises(RunOwnershipLostError):
        await answer.stream("late")
    assert await sync_to_async(answer.parts)() == []
