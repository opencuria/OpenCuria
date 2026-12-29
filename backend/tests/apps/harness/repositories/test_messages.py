"""Tests for persisting harness messages, forks and paged history."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.harness.json_types import JsonObject
from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.providers.base import Usage
from apps.harness.repositories import messages as messages_module
from apps.harness.repositories.messages import HarnessMessageRepository as Messages
from apps.harness.repositories.parts import HarnessPartRepository as Parts
from apps.harness.repositories.sessions import HarnessSessionRepository

pytestmark = pytest.mark.django_db


def _session_like(session: HarnessSession) -> HarnessSession:
    return HarnessSessionRepository.create(
        workspace_id=session.workspace_id, organization_id=session.organization_id
    )


def _chat(session: HarnessSession, *roles: str) -> list[HarnessMessage]:
    """Create messages with the given roles; user messages carry text."""
    return [
        Messages.create(
            session_id=session.id,
            role=role,
            content=f"{role} {index}" if role == "user" else "assistant text",
        )
        for index, role in enumerate(roles)
    ]


def _last_message_at(session: HarnessSession):
    return HarnessSession.objects.get(id=session.id).last_message_at


def test_messages_get_sequential_positions_and_clean_defaults(harness_session) -> None:
    skills = ["s1"]
    meta: JsonObject = {"delegation": {"prompt_available": True}}

    first = Messages.create(session_id=harness_session.id, role="assistant")
    second = Messages.create(
        session_id=harness_session.id,
        role="assistant",
        harness_id="  claude ",
        skill_ids=skills,
        skill_context="Be terse.",
        engine_meta=meta,
    )
    skills.append("s2")
    meta["extra"] = 1

    assert (first.position, second.position) == (0, 1)
    stored = HarnessMessage.objects.get(id=second.id)
    assert (stored.harness_id, stored.skill_ids) == ("claude", ["s1"])
    assert (first.skill_context, stored.skill_context) == ("", "Be terse.")
    assert stored.engine_meta == {"delegation": {"prompt_available": True}}
    assert HarnessMessage.objects.get(id=first.id).harness_id == "native"


def test_only_user_messages_mark_the_session_active(harness_session) -> None:
    before = _last_message_at(harness_session)

    Messages.create(session_id=harness_session.id, role="assistant")
    assert _last_message_at(harness_session) == before

    user = Messages.create(session_id=harness_session.id, role="user", content="hi")
    assert _last_message_at(harness_session) == user.created_at


def test_history_starts_at_a_position_or_an_eligible_anchor(harness_session) -> None:
    messages = _chat(harness_session, "user", "assistant", "user", "assistant")
    excluded = messages[3]

    from_position = Messages.list_for_history(
        harness_session.id, from_position=1, exclude_message_ids={excluded.id}
    )
    anchored = Messages.list_for_history(
        harness_session.id,
        from_message_id=messages[2].id,
        exclude_message_ids=set(),
    )
    foreign = _chat(_session_like(harness_session), "user")[0]
    fallback = Messages.list_for_history(
        harness_session.id,
        from_position=1,
        from_message_id=foreign.id,
        exclude_message_ids=set(),
    )
    excluded_anchor = Messages.list_for_history(
        harness_session.id,
        from_message_id=messages[2].id,
        exclude_message_ids={messages[2].id},
    )

    assert [row.id for row in from_position] == [messages[1].id, messages[2].id]
    assert [row.history_content for row in from_position] == ["", "user 2"]
    assert [row.id for row in anchored] == [messages[2].id, messages[3].id]
    assert [row.id for row in fallback] == [m.id for m in messages[1:]]
    assert [row.id for row in excluded_anchor] == [
        m.id for m in messages if m != messages[2]
    ]


def test_timeline_reads_user_text_only(harness_session) -> None:
    messages = _chat(harness_session, "user", "assistant")

    rows, _older = Messages.timeline_window(harness_session.id)

    assert [row.id for row in rows] == [m.id for m in messages]
    assert [row.timeline_content for row in rows] == ["user 0", ""]
    assert Messages.list_for_session(harness_session.id) == messages


def test_timeline_windows_keep_the_newest_rows_and_count_older_ones(
    harness_session,
) -> None:
    messages = _chat(harness_session, *(["user", "assistant"] * 3))

    newest, older = Messages.timeline_window(harness_session.id, limit=2)
    assert [row.position for row in newest] == [4, 5]
    assert older == 4
    assert [row.timeline_content for row in newest] == ["user 4", ""]

    page, older = Messages.timeline_window(harness_session.id, limit=2, before=4)
    assert ([row.position for row in page], older) == ([2, 3], 2)

    since, older = Messages.timeline_window(harness_session.id, since=3)
    assert ([row.position for row in since], older) == ([3, 4, 5], 3)

    everything, older = Messages.timeline_window(harness_session.id)
    assert ([row.id for row in everything], older) == ([m.id for m in messages], 0)

    empty_before, older = Messages.timeline_window(harness_session.id, before=0)
    assert (empty_before, older) == ([], 0)
    empty_since, older = Messages.timeline_window(harness_session.id, since=9)
    assert (empty_since, older) == ([], 6)


def test_single_message_reads(harness_session) -> None:
    user, first, second = _chat(harness_session, "user", "assistant", "assistant")

    assert Messages.get_by_id(user.id) == user
    assert Messages.get_by_id(uuid.uuid4()) is None
    with pytest.raises(HarnessMessage.DoesNotExist):
        Messages.get_required(uuid.uuid4())
    HarnessMessage.objects.filter(id=user.id).update(content="changed")
    assert Messages.refresh(user).content == "changed"
    assert Messages.count_for_session(harness_session.id, role="assistant") == 2
    assert Messages.count_for_session(harness_session.id) == len(
        Messages.list_for_session(harness_session.id)
    )
    assert (
        Messages.get_latest_assistant(harness_session.id, exclude_id=second.id) == first
    )
    assert (
        Messages.get_latest_assistant(harness_session.id, exclude_id=uuid.uuid4())
        == second
    )


def test_summary_reads_up_to_a_session_scoped_assistant_anchor(harness_session) -> None:
    user, assistant, later_user = _chat(harness_session, "user", "assistant", "user")
    Parts.create(message_id=assistant.id, type="tool", output="tool body")
    Parts.create(message_id=assistant.id, type="text", output="answer")

    rows = Messages.list_for_summary(harness_session.id, assistant.id)

    assert [row.id for row in rows] == [user.id, assistant.id]
    assert [row.summary_content for row in rows] == ["user 0", ""]
    assert [(p.type, p.summary_text) for p in rows[1].summary_parts] == [
        ("tool", ""),
        ("text", "answer"),
    ]
    other = _session_like(harness_session)
    _chat(other, "user", "assistant")
    # An anchor of another session never selects this session's messages.
    assert Messages.list_for_summary(other.id, assistant.id) == []
    assert Messages.list_for_summary(harness_session.id, later_user.id) == []
    assert Messages.list_for_summary(harness_session.id, uuid.uuid4()) == []


def test_discarding_an_edit_run_removes_only_its_shells(harness_session) -> None:
    kept, shell = _chat(harness_session, "user", "assistant")
    foreign = _chat(_session_like(harness_session), "assistant")[0]
    stamp = timezone.now() - timedelta(days=1)

    Messages.discard_edit_run(
        harness_session.id,
        message_ids=[shell.id, foreign.id],
        last_message_at=stamp,
        updated_at=stamp,
    )

    assert Messages.list_for_session(harness_session.id) == [kept]
    assert HarnessMessage.objects.filter(id=foreign.id).exists()
    session = HarnessSession.objects.get(id=harness_session.id)
    assert (session.last_message_at, session.updated_at) == (stamp, stamp)


def test_copy_prefix_appends_copies_after_existing_messages(
    harness_session, monkeypatch
) -> None:
    monkeypatch.setattr(messages_module, "FORK_COPY_BATCH_SIZE", 2)
    source = _chat(harness_session, "user", "assistant", "user", "assistant", "user")
    assistant = source[1]
    Parts.create(message_id=assistant.id, type="text", output="answer")
    Messages.add_usage(assistant, cost=0.5, total_tokens=10)
    Messages.complete(assistant, finish="stop")
    target = _session_like(harness_session)
    existing = _chat(target, "assistant")[0]

    id_map = Messages.copy_prefix(harness_session.id, target.id, source[3].id)

    assert list(id_map) == [m.id for m in source[:4]]
    copies = Messages.list_for_session(target.id)
    assert copies[0] == existing
    assert [m.id for m in copies[1:]] == [id_map[m.id] for m in source[:4]]
    assert [m.position for m in copies] == [0, 1, 2, 3, 4]
    copied_assistant = HarnessMessage.objects.get(id=id_map[assistant.id])
    assert (copied_assistant.finish, copied_assistant.cost) == ("stop", 0.5)
    assert copied_assistant.tokens["total"] == 10
    assert copied_assistant.completed_at == assistant.completed_at
    assert HarnessPart.objects.get(message_id=copied_assistant.id).output == "answer"
    last_user_copy = HarnessMessage.objects.get(id=id_map[source[2].id])
    assert _last_message_at(target) == last_user_copy.created_at


def test_copy_prefix_cutoffs(harness_session) -> None:
    _chat(harness_session, "user", "assistant")
    target = _session_like(harness_session)
    before = _last_message_at(target)

    assert len(Messages.copy_prefix(harness_session.id, target.id, None)) == 2
    with pytest.raises(ValueError, match="not in session"):
        Messages.copy_prefix(harness_session.id, target.id, uuid.uuid4())
    empty = _session_like(harness_session)
    assert Messages.copy_prefix(empty.id, target.id, None) == {}

    lone = _chat(_session_like(harness_session), "assistant")[0]
    untouched = _session_like(harness_session)
    stamp = _last_message_at(untouched)
    Messages.copy_prefix(lone.session_id, untouched.id, None)
    assert _last_message_at(untouched) == stamp
    assert _last_message_at(target) > before


def test_latest_completed_assistant_answer_per_session(harness_session) -> None:
    user, done, running = _chat(harness_session, "user", "assistant", "assistant")
    Messages.complete(user, finish="stop")
    Messages.complete(done, finish="stop")
    other = _session_like(harness_session)
    _chat(other, "assistant")

    latest = Messages.latest_assistant_completed_at_by_session(
        [harness_session.id, other.id]
    )

    assert latest == {harness_session.id: Messages.refresh(done).completed_at}
    assert running.completed_at is None
    assert Messages.latest_assistant_completed_at_by_session([]) == {}


def test_append_content_mirrors_text_into_its_part(harness_session) -> None:
    message = Messages.create(session_id=harness_session.id, role="assistant")
    text = Parts.create(message_id=message.id, type="text")
    reasoning = Parts.create(message_id=message.id, type="reasoning")

    Messages.append_content(message, "Hel")
    Messages.append_content(message, "lo", text_part_id=text.id)
    Messages.append_content(message, "!", text_part_id=reasoning.id)

    assert HarnessMessage.objects.get(id=message.id).content == "Hello!"
    assert HarnessPart.objects.get(id=text.id).output == "lo"
    assert HarnessPart.objects.get(id=reasoning.id).output == ""


def test_a_failed_part_write_rolls_back_the_message_text(harness_session) -> None:
    message = Messages.create(
        session_id=harness_session.id, role="assistant", content="kept"
    )

    with pytest.raises(ValidationError):
        Messages.append_content(message, " lost", text_part_id="not-a-uuid")

    assert message.content == "kept"
    assert HarnessMessage.objects.get(id=message.id).content == "kept"


def test_usage_accumulates(harness_session) -> None:
    message = Messages.create(session_id=harness_session.id, role="assistant")

    Messages.add_usage(
        message, cost=0.25, prompt_tokens=3, completion_tokens=2, total_tokens=5
    )
    Messages.add_usage(message, cost=0.5, prompt_tokens=1, total_tokens=1)

    stored = HarnessMessage.objects.get(id=message.id)
    assert stored.cost == 0.75
    assert stored.tokens == {"prompt": 4, "completion": 2, "total": 6}


def test_complete_keeps_an_earlier_finish_and_marks_the_session(
    harness_session,
) -> None:
    message = Messages.create(session_id=harness_session.id, role="assistant")
    Messages.complete(message, finish="stop", error="first")

    Messages.complete(message)

    stored = HarnessMessage.objects.get(id=message.id)
    assert (stored.finish, stored.error) == ("stop", "")
    assert stored.completed_at is not None
    assert _last_message_at(harness_session) == stored.completed_at


def test_dismissing_notices_of_failed_or_stopped_answers(harness_session) -> None:
    failed, stopped, crashed, fine, latest = _chat(
        harness_session, *(["assistant"] * 5)
    )
    Messages.complete(failed, error="boom")
    Messages.complete(stopped, finish="aborted")
    Messages.complete(crashed, finish="error")
    Messages.complete(fine, finish="stop")
    Messages.complete(latest, finish="error")
    user = Messages.create(session_id=harness_session.id, role="user")
    HarnessMessage.objects.filter(id=user.id).update(error="user error")
    Messages.dismiss_notice(crashed)

    count = Messages.dismiss_prior_notices(harness_session.id, exclude_ids=[latest.id])

    assert count == 2
    dismissed = set(
        HarnessMessage.objects.filter(notice_dismissed_at__isnull=False).values_list(
            "id", flat=True
        )
    )
    assert dismissed == {failed.id, stopped.id, crashed.id}
    assert Messages.dismiss_prior_notices(harness_session.id) == 1


def _finished_step(
    message: HarnessMessage, opened: HarnessPart, part_id: str | None = None
) -> HarnessPart:
    return Messages.finish_step(
        message,
        usage=Usage(prompt_tokens=7, completion_tokens=2, total_tokens=9, cost=0.5),
        open_part_ids=[str(opened.id), str(uuid.uuid4())],
        meta={"step": 1},
        part_id=part_id,
    )


def test_a_step_is_finished_in_one_go_and_counted_once(harness_session) -> None:
    """Also when the answer to the first attempt was lost and it is repeated."""
    [message] = _chat(harness_session, "assistant")
    opened = Parts.create(message_id=message.id, type="step-start", state="running")
    part_id = str(uuid.uuid4())

    first = _finished_step(message, opened, part_id)
    again = _finished_step(message, opened, part_id)

    assert str(first.id) == part_id
    assert again.id == first.id
    assert (first.type, first.state, first.meta["step"]) == (
        "step-finish",
        "completed",
        1,
    )
    stored = HarnessMessage.objects.get(id=message.id)
    for counted in (stored, message):
        assert (counted.tokens["total"], float(counted.cost)) == (9, 0.5)
    opened.refresh_from_db()
    assert opened.state == "completed"
    # Without an id every call is a step of its own.
    _finished_step(message, opened)
    assert HarnessPart.objects.filter(type="step-finish").count() == 2


def test_a_step_that_cannot_be_stored_counts_nothing(
    harness_session, monkeypatch
) -> None:
    [message] = _chat(harness_session, "assistant")
    opened = Parts.create(message_id=message.id, type="step-start", state="running")
    before = (message.tokens, message.cost)

    def fail(**_fields: object) -> None:
        raise ValueError("no")

    monkeypatch.setattr(Parts, "create", staticmethod(fail))
    with pytest.raises(ValueError, match="no"):
        _finished_step(message, opened)

    assert (message.tokens, message.cost) == before
    stored = HarnessMessage.objects.get(id=message.id)
    assert (stored.tokens, stored.cost) == before
    opened.refresh_from_db()
    assert opened.state == "running"
