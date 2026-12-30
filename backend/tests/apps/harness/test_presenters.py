"""Tests for mapping harness rows, settings and engine models to responses."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from apps.harness.interactions.service import PendingInteractions
from apps.harness.models.provider_accounts import ProviderConfig
from apps.harness.models.sessions import HarnessMessage, HarnessPart
from apps.harness.presenters import (
    TimelineBounds,
    TimelineSources,
    engine_model_to_out,
    part_to_out,
    provider_config_to_out,
    session_to_out,
    timeline_to_out,
)
from apps.harness.providers.models_catalog import ProviderModel
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.sessions.conversations import ConversationService, SessionAttention


def test_unconfigured_helper_models_are_empty() -> None:
    assert provider_config_to_out(None).model_dump() == {
        "small_model": "",
        "small_effort": "",
        "speech_model": "",
        "voice_cleanup_model": "",
    }
    config = ProviderConfig(small_model="openrouter/mini", small_effort="low")
    out = provider_config_to_out(config)
    assert (out.small_model, out.small_effort, out.speech_model) == (
        "openrouter/mini",
        "low",
        "",
    )


@pytest.mark.django_db
def test_sessions_map_with_their_flags(harness_session) -> None:
    harness_session.cost = None
    out = session_to_out(harness_session)
    assert (out.unread, out.needs_attention, out.attention_kind) == (False, False, "")
    # A selection belongs to its message; the chat has none.
    assert out.skill_ids == []
    assert out.cost == 0.0
    flagged = session_to_out(
        harness_session,
        unread=True,
        manual_unread=True,
        attention=SessionAttention(needs_attention=True, attention_kind="question"),
    )
    assert (flagged.unread, flagged.manual_unread) == (True, True)
    assert (flagged.needs_attention, flagged.attention_kind) == (True, "question")


def test_part_details_hide_private_patch_and_reasoning_fields() -> None:
    patch = HarnessPart(
        id=uuid.UUID(int=1),
        message_id=uuid.UUID(int=2),
        type="patch",
        state="completed",
        meta={"path": "/w/a", "old_content": "secret", "new_content": "new"},
        display={"line": "x", "_reasoning_line": "hidden"},
    )
    out = part_to_out(patch)
    assert out["meta"] == {"path": "/w/a"}
    assert out["display"] == {"line": "x"}
    assert out["detail_loaded"] is True
    tool = HarnessPart(
        id=uuid.UUID(int=3),
        message_id=uuid.UUID(int=2),
        type="tool",
        state="completed",
        meta={"old_content": "kept for tools"},
    )
    assert part_to_out(tool)["meta"] == {"old_content": "kept for tools"}


def test_steer_details_name_their_skills_without_the_instructions() -> None:
    steer = HarnessPart(
        id=uuid.UUID(int=1),
        message_id=uuid.UUID(int=2),
        type="steer",
        state="completed",
        output="shorter",
        meta={"steer_id": "q1", "skill_ids": ["s1"], "skill_context": "Be brief."},
    )
    assert part_to_out(steer)["meta"] == {"steer_id": "q1", "skill_ids": ["s1"]}


def test_engine_models_map_their_capabilities() -> None:
    model = ProviderModel(
        id="openrouter/x",
        name="X",
        provider="openrouter",
        reasoning_efforts=("low", "high"),
        default_effort="high",
        supports_tools=True,
        context_length=1000,
        max_output_tokens=100,
    )
    out = engine_model_to_out(model)
    assert out.reasoning_efforts == ["low", "high"]
    assert (out.context_length, out.max_output_tokens) == (1000, 100)


class Interactions:
    def __init__(self) -> None:
        self.asked: list[tuple[uuid.UUID, bool]] = []

    def list_pending_interactions(
        self, session_id: uuid.UUID, *, include_descendants: bool = False
    ) -> PendingInteractions:
        self.asked.append((session_id, include_descendants))
        return PendingInteractions(
            permissions=[{"id": "p1"}],
            questions=[
                {
                    "id": "q1",
                    "questions": [{"question": "Which?", "options": [{"label": "A"}]}],
                }
            ],
        )


def _sources(interactions: Interactions, **extra: Any) -> TimelineSources:
    return TimelineSources(
        interactions=interactions, pending_steers=lambda session_id: [], **extra
    )


@pytest.mark.django_db
def test_timelines_join_history_parts_and_live_gates(harness_session) -> None:
    user = HarnessMessageRepository.create(
        session_id=harness_session.id, role="user", content="Hi"
    )
    answer = HarnessMessageRepository.create(
        session_id=harness_session.id, role="assistant"
    )
    HarnessPartRepository.create(message_id=answer.id, type="text", output="Hello")
    interactions = Interactions()
    timeline = timeline_to_out(
        ConversationService(),
        harness_session,
        _sources(interactions, scheduled_messages=lambda session_id: []),
    )
    assert [m["id"] for m in timeline["messages"]] == [str(user.id), str(answer.id)]
    assert timeline["messages"][0]["parts"] == []
    (part,) = timeline["messages"][1]["parts"]
    assert part["message_position"] == answer.position
    assert timeline["permissions"] == [{"id": "p1"}]
    assert timeline["questions"][0]["id"] == "q1"
    assert interactions.asked == [(harness_session.id, True)]
    assert (timeline["older_count"], timeline["steers"]) == (0, [])
    assert timeline["session"]["id"] == str(harness_session.id)


@pytest.mark.django_db
def test_a_message_tells_when_the_limit_that_ended_it_resets(harness_session) -> None:
    resets_at = datetime(2030, 1, 2, 3, 4, tzinfo=UTC)
    for position, retry_at in enumerate((resets_at, None)):
        HarnessMessage.objects.create(
            session=harness_session,
            role="assistant",
            position=position,
            error="limit",
            retry_at=retry_at,
        )
    sources = _sources(Interactions())
    out = timeline_to_out(ConversationService(), harness_session, sources)
    told = [message["retry_at"] for message in out["messages"]]
    assert told == ["2030-01-02T03:04:00Z", None]


@pytest.mark.django_db
def test_timeline_windows_count_older_messages(harness_session) -> None:
    for text in ("one", "two", "three"):
        HarnessMessageRepository.create(
            session_id=harness_session.id, role="user", content=text
        )
    timeline = timeline_to_out(
        ConversationService(),
        harness_session,
        _sources(Interactions()),
        TimelineBounds(limit=2),
    )
    assert [m["content"] for m in timeline["messages"]] == ["two", "three"]
    assert timeline["older_count"] == 1
    assert timeline["scheduled_messages"] == []
