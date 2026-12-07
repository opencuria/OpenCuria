"""Tests for keeping one persisted tool part per call across its stream events."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from typing_extensions import override

from apps.harness.media.tool_media import ToolMediaStore
from apps.harness.models.sessions import HarnessPart
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.runs.tool_call_parts import ToolCallParts
from tests.apps.harness.support.fakes import TINY_PNG

pytestmark = pytest.mark.django_db(transaction=True)


class Media(ToolMediaStore):
    def __init__(self) -> None:
        super().__init__(None)
        self.externalized: list[tuple[str, int]] = []

    @override
    async def externalize(
        self, workspace_id: str, attachments: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        self.externalized.append((workspace_id, len(attachments)))
        return [{"type": "file", "path": "/workspace/.media/a.png"}]


class Setup:
    def __init__(self, session) -> None:
        self.session = session
        self.contexts: dict[str, dict[str, Any]] = {}
        self.media = Media()
        self.parts = ToolCallParts(
            parts=HarnessPartRepository,
            run_context=lambda sid: self.contexts.setdefault(sid, {}),
            media=self.media,
        )
        self.assistant = HarnessMessageRepository.create(
            session_id=session.id, role="assistant"
        )

    @property
    def index(self) -> dict[str, str]:
        return self.contexts.get(str(self.session.id), {}).get("tool_parts", {})


@pytest.fixture
def setup(harness_session) -> Setup:
    return Setup(harness_session)


def _queued(call_id: str, **extra: Any) -> dict[str, Any]:
    return {"type": "tool_queued", "call_id": call_id, "step": 1, **extra}


async def _fresh(part: HarnessPart) -> HarnessPart:
    return await HarnessPart.objects.aget(pk=part.pk)


async def test_a_call_keeps_one_part_from_queue_to_result(setup) -> None:
    queued = await setup.parts.record_queued(
        setup.session,
        setup.assistant,
        _queued("c1", tool="read", title="Read a", arguments='{"p": 1}'),
    )
    assert (queued.state, queued.title) == ("pending", "Read a")
    assert queued.input == {"tool": "read", "arguments": '{"p": 1}'}
    assert setup.index == {"c1": str(queued.id)}
    started = await setup.parts.record_started(
        setup.session, setup.assistant, {"call_id": "c1", "step": 1, "title": "Read"}
    )
    assert started is not None
    assert started.id == queued.id
    assert (await _fresh(queued)).state == "running"
    done = await setup.parts.record_finished(
        setup.assistant,
        {"call_id": "c1", "output": "content"},
        state="completed",
        workspace_id="ws",
    )
    assert done is not None
    stored = await _fresh(queued)
    assert (stored.state, stored.output) == ("completed", "content")
    assert await HarnessPart.objects.filter(message=setup.assistant).acount() == 1


async def test_a_later_announcement_enriches_the_pending_part(setup) -> None:
    first = await setup.parts.record_queued(
        setup.session, setup.assistant, _queued("c1", tool="bash", arguments="")
    )
    again = await setup.parts.record_queued(
        setup.session,
        setup.assistant,
        _queued("c1", arguments='{"command": "ls"}', title="$ ls", step=2),
    )
    assert again.id == first.id
    stored = await _fresh(first)
    assert stored.input == {"tool": "bash", "arguments": '{"command": "ls"}'}
    assert (stored.title, stored.meta["step"]) == ("$ ls", 2)


async def test_terminal_parts_are_never_reopened(setup) -> None:
    part = await setup.parts.record_queued(
        setup.session, setup.assistant, _queued("c1", tool="bash", title="old")
    )
    await setup.parts.record_finished(
        setup.assistant,
        {"call_id": "c1", "error": "boom"},
        state="error",
        workspace_id="w",
    )
    again = await setup.parts.record_queued(
        setup.session, setup.assistant, _queued("c1", title="new")
    )
    stored = await _fresh(again)
    assert (again.id, stored.state, stored.title) == (part.id, "error", "old")
    assert stored.output == "boom"


async def test_provisional_ids_are_rebound_to_the_real_call(setup) -> None:
    part = await setup.parts.record_queued(
        setup.session, setup.assistant, _queued("call-1-0", tool="read")
    )
    started = await setup.parts.record_started(
        setup.session,
        setup.assistant,
        {"call_id": "toolu_real", "queued_id": "call-1-0", "step": 3},
    )
    assert started is not None
    assert started.id == part.id
    stored = await _fresh(part)
    assert (stored.call_id, stored.meta["step"]) == ("toolu_real", 3)
    assert setup.index == {"toolu_real": str(part.id)}


async def test_results_rebind_a_provisional_part_too(setup) -> None:
    part = await setup.parts.record_queued(
        setup.session, setup.assistant, _queued("call-1-0", tool="read")
    )
    setup.index.clear()
    done = await setup.parts.record_finished(
        setup.assistant,
        {"call_id": "toolu_real", "queued_id": "call-1-0", "output": "x"},
        state="completed",
        workspace_id="w",
    )
    assert done is not None
    assert (await _fresh(part)).call_id == "toolu_real"
    assert setup.index == {"toolu_real": str(part.id)}


async def test_events_of_unknown_calls_create_no_parts(setup) -> None:
    assert (
        await setup.parts.record_started(
            setup.session, setup.assistant, {"call_id": "ghost"}
        )
        is None
    )
    assert (
        await setup.parts.record_finished(
            setup.assistant, {"call_id": "ghost"}, state="completed", workspace_id="w"
        )
        is None
    )
    assert not await HarnessPart.objects.filter(message=setup.assistant).aexists()


async def test_anonymous_calls_get_their_own_parts(setup) -> None:
    first = await setup.parts.record_queued(
        setup.session, setup.assistant, _queued("", tool="a")
    )
    second = await setup.parts.record_queued(
        setup.session, setup.assistant, _queued("", tool="b")
    )
    assert first.id != second.id


async def test_completed_media_is_kept_as_workspace_references(setup) -> None:
    await setup.parts.record_queued(setup.session, setup.assistant, _queued("c1"))
    image = {
        "type": "file",
        "mime": "image/png",
        "url": "data:image/png;base64," + base64.b64encode(TINY_PNG).decode(),
    }
    done = await setup.parts.record_finished(
        setup.assistant,
        {"call_id": "c1", "output": "shot", "attachments": [image]},
        state="completed",
        workspace_id="ws-9",
    )
    assert done is not None
    stored = await _fresh(done)
    assert stored.meta["attachments"] == [
        {"type": "file", "path": "/workspace/.media/a.png"}
    ]
    assert setup.media.externalized == [("ws-9", 1)]
    errored = await setup.parts.record_queued(
        setup.session, setup.assistant, _queued("c2")
    )
    await setup.parts.record_finished(
        setup.assistant,
        {"call_id": "c2", "error": "failed", "attachments": [image]},
        state="error",
        workspace_id="ws-9",
    )
    assert "attachments" not in (await _fresh(errored)).meta
    assert setup.media.externalized == [("ws-9", 1)]


async def test_empty_later_values_never_clobber_earlier_ones(setup) -> None:
    part = await setup.parts.record_queued(
        setup.session,
        setup.assistant,
        _queued("c1", tool="bash", arguments='{"command": "ls"}', title="$ ls"),
    )
    await setup.parts.record_queued(
        setup.session, setup.assistant, _queued("c1", arguments="", title="")
    )
    stored = await _fresh(part)
    assert stored.input == {"tool": "bash", "arguments": '{"command": "ls"}'}
    assert stored.title == "$ ls"


async def test_a_result_without_text_keeps_the_streamed_output(setup) -> None:
    part = await setup.parts.record_queued(
        setup.session, setup.assistant, _queued("c1", tool="bash")
    )
    await sync_to_async(HarnessPartRepository.append_output)(part, "streamed")
    await setup.parts.record_finished(
        setup.assistant, {"call_id": "c1"}, state="completed", workspace_id="w"
    )
    assert (await _fresh(part)).output == "streamed"
