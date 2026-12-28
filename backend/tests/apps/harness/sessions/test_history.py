"""Provider-history ordering, compaction isolation and bounded database work."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from asgiref.sync import async_to_sync
from django.db.models.signals import post_init
from django.utils import timezone

from apps.harness.compaction import CHECKPOINT_PREFIX
from apps.harness.media.tool_media import tool_media_notice, tool_media_path
from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.sessions.history import (
    ProviderHistoryService,
)
from tests.apps.harness.support.helpers import create_session

pytestmark = pytest.mark.django_db


def _session(workspace: Any) -> HarnessSession:
    return HarnessSessionRepository.create(
        workspace_id=workspace.id,
        organization_id=workspace.organization_id,
    )


def _message(session: HarnessSession, position: int, **fields: Any) -> HarnessMessage:
    return HarnessMessage.objects.create(session=session, position=position, **fields)


def _part(message: HarnessMessage, position: int, **fields: Any) -> HarnessPart:
    return HarnessPart.objects.create(message=message, position=position, **fields)


def test_history_restores_pdf_attachment_among_invalid_entries(
    harness_workspace: Any,
) -> None:
    """PDF references survive persisted tool replay as a path notice."""
    session = _session(harness_workspace)
    assistant = _message(session, 0, role="assistant")
    pdf = {
        "type": "file",
        "mime": "application/pdf",
        "path": tool_media_path("application/pdf", b"%PDF-1.4"),
        "filename": "report.pdf",
    }
    _part(
        assistant,
        0,
        type="tool",
        state="completed",
        call_id="pdf",
        output="PDF result",
        meta={"attachments": [None, "invalid", {**pdf, "extra": "discard"}]},
    )
    history = async_to_sync(ProviderHistoryService().build)(session)
    assert history[-1].content == "PDF result" + tool_media_notice(pdf)


@pytest.mark.parametrize("summary", ["new checkpoint", "  "])
def test_history_selects_last_completed_checkpoint_in_timeline_order(
    harness_workspace: Any, summary: str
) -> None:
    """Message/part positions, not insertion timestamps, choose the checkpoint."""
    session = _session(harness_workspace)
    old = _message(session, 0, role="assistant", content="old")
    tail = _message(session, 1, role="user", content="retained user")
    latest = _message(session, 2, role="assistant", content="retained answer")
    _part(latest, 11, type="text", output="retained answer")
    _part(
        latest,
        8,
        type="compaction",
        state="completed",
        output=summary,
        meta={"tail_start_id": str(tail.id)},
    )
    _part(latest, 7, type="compaction", state="completed", output="superseded")
    _part(old, 99, type="compaction", state="completed", output="old checkpoint")
    _part(latest, 9, type="compaction", state="pending", output="not completed")
    _part(latest, 10, type="compaction", state="error", output="failed")
    _part(tail, 0, type="compaction", state="completed", output="not assistant")
    foreign = _message(_session(harness_workspace), 0, role="assistant")
    _part(foreign, 0, type="compaction", state="completed", output="other session")
    HarnessMessage.objects.filter(id=old.id).update(
        created_at=timezone.now() + timedelta(days=1)
    )
    history = async_to_sync(ProviderHistoryService().build)(session)
    expected = ["retained user", "retained answer"]
    if summary.strip():
        expected.insert(0, f"{CHECKPOINT_PREFIX}\n{summary}")
    assert [row.content for row in history] == expected


def test_history_keeps_what_an_engine_compacted_for_itself(
    harness_workspace: Any,
) -> None:
    """A compaction without a summary (Codex) replaces no message."""
    session = _session(harness_workspace)
    _message(session, 0, role="user", content="the code word is heron")
    answer = _message(session, 1, role="assistant", content="noted")
    _part(answer, 0, type="text", output="noted")
    _part(answer, 1, type="compaction", state="completed")
    _message(session, 2, role="user", content="and now?")
    history = async_to_sync(ProviderHistoryService().build)(session)
    assert [row.content for row in history] == [
        "the code word is heron",
        "noted",
        "and now?",
    ]


@pytest.mark.parametrize(
    "exclude_keyword",
    ["exclude_message_id", "exclude_user_message_id", "exclude_message_ids"],
)
def test_history_excludes_messages_before_checkpoint_selection(
    harness_workspace: Any, exclude_keyword: str
) -> None:
    """An excluded checkpoint cannot drop earlier messages from provider replay."""
    session = _session(harness_workspace)
    first = _message(session, 0, role="user", content="first retained")
    old = _message(session, 1, role="assistant", content="old summary")
    _part(
        old,
        0,
        type="compaction",
        state="completed",
        output="old summary",
        meta={"tail_start_id": str(first.id)},
    )
    _message(session, 2, role="user", content="next retained")
    latest = _message(session, 3, role="assistant", content="excluded")
    _part(latest, 0, type="compaction", state="completed", output="excluded summary")
    excluded = [latest.id] if exclude_keyword == "exclude_message_ids" else latest.id
    exclusion: dict[str, Any] = {exclude_keyword: excluded}
    history = async_to_sync(ProviderHistoryService().build)(session, **exclusion)
    assert [row.content for row in history] == [
        f"{CHECKPOINT_PREFIX}\nold summary",
        "first retained",
        "next retained",
    ]


@pytest.mark.parametrize("tail", ["malformed", "missing", "excluded", "foreign"])
def test_history_checkpoint_missing_tail_falls_back_to_assistant(
    harness_workspace: Any, tail: str
) -> None:
    """Invalid, absent, excluded and foreign tails retain the checkpoint assistant."""
    session = _session(harness_workspace)
    user = _message(session, 0, role="user", content="omit this user")
    assistant = _message(session, 1, role="assistant", content="summary")
    foreign = _message(_session(harness_workspace), 0, role="user", content="private")
    tail_id = {
        "malformed": "not-a-uuid",
        "missing": str(uuid.uuid4()),
        "excluded": str(user.id),
        "foreign": str(foreign.id),
    }[tail]
    _part(
        assistant,
        0,
        type="compaction",
        state="completed",
        output="summary",
        meta={"tail_start_id": tail_id},
    )
    _part(assistant, 1, type="text", output="retained answer")
    history = async_to_sync(ProviderHistoryService().build)(
        session, exclude_user_message_id=user.id if tail == "excluded" else None
    )
    assert [row.content for row in history] == [
        f"{CHECKPOINT_PREFIX}\nsummary",
        "retained answer",
    ]
    assert history[-1].message_id == str(assistant.id)


def test_history_replay_keeps_text_tools_and_steers_in_position_order(
    harness_workspace: Any,
) -> None:
    """Checkpoint discovery must not change tool, steer or text replay."""
    session = _session(harness_workspace)
    first = _message(session, 0, role="assistant", content="stale aggregate")
    _part(first, 0, type="text", output="first ")
    _part(first, 1, type="text", output="answer")
    second = _message(session, 1, role="assistant", content="flattened text")
    # Insert rows out of position order; unused parts must not affect replay.
    _part(second, 9, type="text", output="after")
    _part(second, 4, type="steer", output="user correction")
    _part(
        second,
        5,
        type="tool",
        state="error",
        call_id="failed",
        output="failure",
        input={"tool": "bash", "arguments": {"command": "false"}},
    )
    _part(
        second,
        2,
        type="tool",
        state="completed",
        call_id="read",
        output="body",
        input={"tool": "read", "arguments": '{"path":"a.txt"}'},
    )
    _part(second, 0, type="reasoning", output="not provider history")
    _part(second, 1, type="text", output="before")
    _part(second, 3, type="tool", state="running", call_id="running", output="omit")
    _part(second, 6, type="tool", state="completed", output="missing call id")
    _part(second, 7, type="subtask", output="omit subtask")
    HarnessMessage.objects.filter(id=first.id).update(
        created_at=timezone.now() + timedelta(days=1)
    )
    history = async_to_sync(ProviderHistoryService().build)(session)
    assert [(row.role, row.content) for row in history] == [
        ("assistant", "first answer"),
        ("assistant", "before"),
        ("tool", "body"),
        ("user", "user correction"),
        ("assistant", None),
        ("tool", "failure"),
        ("assistant", "after"),
    ]
    assert [row.tool_call_id for row in history if row.role == "tool"] == [
        "read",
        "failed",
    ]
    assert history[4].tool_calls == [
        {"id": "failed", "name": "bash", "arguments": '{"command": "false"}'}
    ]


def test_history_tail_at_position_zero_and_position_gaps(
    harness_workspace: Any,
) -> None:
    """An eligible tail may precede its checkpoint, including at position zero."""
    session = _session(harness_workspace)
    user = _message(session, 0, role="user", content="keep first")
    assistant = _message(session, 9, role="assistant", content="checkpoint")
    _part(
        assistant,
        0,
        type="compaction",
        state="completed",
        output="checkpoint",
        meta={"tail_start_id": str(user.id)},
    )
    _message(session, 20, role="user", content="keep last")
    history = async_to_sync(ProviderHistoryService().build)(session)
    assert [row.content for row in history] == [
        f"{CHECKPOINT_PREFIX}\ncheckpoint",
        "keep first",
        "keep last",
    ]


def test_history_range_failure_aborts_before_replay(
    harness_workspace: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Database failures cannot silently change the replay boundary."""
    from django.db import DatabaseError

    session = _session(harness_workspace)
    assistant = _message(session, 0, role="assistant", content="checkpoint")
    _part(
        assistant,
        0,
        type="compaction",
        state="completed",
        output="checkpoint",
        meta={"tail_start_id": str(assistant.id)},
    )
    service = ProviderHistoryService()

    def fail_range(*args: Any, **kwargs: Any) -> list[HarnessMessage]:
        raise DatabaseError("synthetic range failure")

    monkeypatch.setattr(service.messages, "list_for_history", fail_range)
    loaded: list[HarnessMessage] = []

    def record_loaded(sender: Any, instance: HarnessMessage, **kwargs: Any) -> None:
        loaded.append(instance)

    post_init.connect(record_loaded, sender=HarnessMessage)
    try:
        with pytest.raises(DatabaseError, match="synthetic range failure"):
            async_to_sync(service.build)(session)
    finally:
        post_init.disconnect(record_loaded, sender=HarnessMessage)
    assert loaded == []


def test_history_batch_cannot_load_excluded_or_foreign_messages(
    harness_workspace: Any,
) -> None:
    """Batch inputs come only from the retained, session-scoped message list."""
    session = _session(harness_workspace)
    retained = _message(session, 0, role="assistant")
    excluded = _message(session, 1, role="assistant")
    foreign = _message(_session(harness_workspace), 0, role="assistant")
    for message in (retained, excluded, foreign):
        _part(message, 0, type="text", output=str(message.id))
    loaded: list[uuid.UUID] = []

    def record_loaded(sender: Any, instance: HarnessPart, **kwargs: Any) -> None:
        loaded.append(instance.message_id)

    post_init.connect(record_loaded, sender=HarnessPart)
    try:
        history = async_to_sync(ProviderHistoryService().build)(
            session, exclude_message_id=excluded.id
        )
    finally:
        post_init.disconnect(record_loaded, sender=HarnessPart)
    assert loaded == [retained.id]
    assert [row.content for row in history] == [str(retained.id)]


def test_last_assistant_step_tokens_reads_prior_turn(harness_workspace) -> None:
    """The newest step-finish of the previous assistant turn is the baseline."""
    session = create_session(harness_workspace)
    assert ProviderHistoryService().last_assistant_step_tokens(
        session.id, uuid.uuid4()
    ) == (
        0,
        0,
        0,
    )

    previous = HarnessMessageRepository.create(
        session_id=session.id, role="assistant", content=""
    )
    HarnessMessageRepository.add_usage(
        previous, prompt_tokens=7, completion_tokens=8, total_tokens=15, cost=0.0
    )
    current = HarnessMessageRepository.create(
        session_id=session.id, role="assistant", content=""
    )
    assert ProviderHistoryService().last_assistant_step_tokens(
        session.id, current.id
    ) == (
        7,
        8,
        15,
    )

    for prompt in (1, 40):
        HarnessPartRepository.create(
            message_id=previous.id,
            type="step-finish",
            state="completed",
            meta={
                "tokens": {
                    "prompt_tokens": prompt,
                    "completion_tokens": 2,
                    "total_tokens": prompt + 2,
                }
            },
        )
    assert ProviderHistoryService().last_assistant_step_tokens(
        session.id, current.id
    ) == (
        40,
        2,
        42,
    )
    # The excluded (current) turn never serves as its own baseline.
    assert ProviderHistoryService().last_assistant_step_tokens(
        session.id, previous.id
    ) == (
        0,
        0,
        0,
    )


def test_history_replay_keeps_skills_with_their_messages(
    harness_workspace: Any,
) -> None:
    """Later turns see each selection where it was made, and nowhere else."""
    session = _session(harness_workspace)
    _message(session, 0, role="user", content="review", skill_context="Read all.\n\n")
    answer = _message(session, 1, role="assistant")
    _part(answer, 0, type="text", output="Reviewing")
    _part(
        answer,
        1,
        type="steer",
        output="shorter",
        meta={"skill_ids": ["s1"], "skill_context": "Be brief.\n\n"},
    )
    _part(answer, 2, type="steer", output="thanks")
    _message(session, 2, role="user", content="next")

    history = async_to_sync(ProviderHistoryService().build)(session)

    assert [(row.content, row.skill_context) for row in history] == [
        ("review", "Read all.\n\n"),
        ("Reviewing", ""),
        ("shorter", "Be brief.\n\n"),
        ("thanks", ""),
        ("next", ""),
    ]
