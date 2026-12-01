"""Tests for ``RunTimeline`` and ``ToolCallParts``.

Characterization tests pin the part lookups used while persisting runner
events; the boundary test keeps run-event persistence below the
``HarnessService`` orchestration that composes it.
"""

from __future__ import annotations

from typing import Any

import pytest

from apps.harness.media.tool_media import ToolMediaStore
from apps.harness.models import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.runs.timeline import RunTimeline
from apps.harness.runs.tool_call_parts import ToolCallParts
from apps.harness.sessions.message_repository import HarnessMessageRepository
from apps.harness.sessions.part_repository import HarnessPartRepository
from apps.harness.sessions.session_repository import HarnessSessionRepository
from apps.harness.tests.fakes import FakeAccessor

pytestmark = pytest.mark.django_db(transaction=True)


def _session(harness_workspace) -> HarnessSession:  # type: ignore[no-untyped-def]
    return HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
        title="timeline",
        agent_name="build",
        mode="build",
        model="fake-model",
    )


def _assistant(session: HarnessSession) -> HarnessMessage:
    return HarnessMessageRepository.create(
        session_id=session.id, role="assistant", content=""
    )


def _tool_calls(runs: dict[str, dict[str, Any]]) -> ToolCallParts:
    return ToolCallParts(
        parts=HarnessPartRepository,
        run_context=lambda key: runs.get(key, {}),
        media=ToolMediaStore(lambda _workspace_id: FakeAccessor()),
    )


def _timeline() -> RunTimeline:
    async def _emit(event: str, data: dict[str, Any], workspace_id: str) -> None:
        return None

    return RunTimeline(
        messages=HarnessMessageRepository,
        parts=HarnessPartRepository,
        run_context=lambda key: {},
        emit=_emit,
        media=ToolMediaStore(lambda _workspace_id: FakeAccessor()),
    )


async def test_tool_part_lookup_prefers_run_context_then_call_id(
    harness_workspace,
) -> None:
    """Run-context ids win; otherwise the call id is matched in the message."""
    session = _session(harness_workspace)
    assistant = _assistant(session)
    indexed = HarnessPartRepository.create(
        message_id=assistant.id, type="tool", call_id="other"
    )
    by_call = HarnessPartRepository.create(
        message_id=assistant.id, type="tool", call_id="call-1"
    )
    tool_calls = _tool_calls({})

    found = await tool_calls._lookup_tool_part(
        {"tool_parts": {"call-1": str(indexed.id)}}, assistant, "call-1"
    )
    assert found is not None
    assert found.id == indexed.id
    found = await tool_calls._lookup_tool_part({}, assistant, "call-1")
    assert found is not None
    assert found.id == by_call.id
    assert await tool_calls._lookup_tool_part({}, assistant, "missing") is None


async def test_tool_start_does_not_rebind_an_unrelated_queued_call(
    harness_workspace,
) -> None:
    """A same-name pending tool is never evidence of a call's identity."""
    session = _session(harness_workspace)
    assistant = _assistant(session)
    tool_calls = _tool_calls({})
    queued = await tool_calls.record_queued(
        session, assistant, {"call_id": "queued", "step": 1, "tool": "read"}
    )

    started = await tool_calls.record_started(
        session, assistant, {"call_id": "other", "step": 1, "tool": "read"}
    )

    queued.refresh_from_db()
    assert started is None
    assert queued.call_id == "queued"
    assert queued.state == "pending"


async def test_tool_finish_adopts_queued_part_call_id(
    harness_workspace,
) -> None:
    """A completion carrying ``queued_id`` rebinds the queued row's call id."""
    session = _session(harness_workspace)
    assistant = _assistant(session)
    queued = HarnessPartRepository.create(
        message_id=assistant.id, type="tool", state="pending", call_id="tmp-1"
    )
    runs: dict[str, dict[str, Any]] = {str(session.id): {"tool_parts": {}}}

    part = await _tool_calls(runs).record_finished(
        assistant,
        {"call_id": "real-1", "queued_id": "tmp-1", "output": "ok"},
        state="completed",
        workspace_id=str(session.workspace_id),
    )

    queued.refresh_from_db()
    assert part.id == queued.id
    assert queued.call_id == "real-1"
    assert queued.state == "completed"
    assert queued.output == "ok"
    assert runs[str(session.id)]["tool_parts"]["real-1"] == str(queued.id)
    assert HarnessPart.objects.filter(message_id=assistant.id).count() == 1


async def test_settle_open_stream_parts_only_closes_text_and_reasoning(
    harness_workspace,
) -> None:
    """Leftover streams complete; open tools and finished parts are untouched."""
    session = _session(harness_workspace)
    assistant = _assistant(session)
    text = HarnessPartRepository.create(
        message_id=assistant.id, type="text", state="running"
    )
    reasoning = HarnessPartRepository.create(
        message_id=assistant.id, type="reasoning", state="pending"
    )
    tool = HarnessPartRepository.create(
        message_id=assistant.id, type="tool", state="running"
    )
    errored = HarnessPartRepository.create(
        message_id=assistant.id, type="text", state="error"
    )

    await _timeline().settle_open_stream_parts(assistant)

    states = {
        part.id: part.state
        for part in HarnessPart.objects.filter(message_id=assistant.id)
    }
    assert states == {
        text.id: "completed",
        reasoning.id: "completed",
        tool.id: "running",
        errored.id: "error",
    }
