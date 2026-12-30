"""What a run stores about the session of its engine, as long as it owns the chat."""

from __future__ import annotations

import uuid
from datetime import timedelta
from functools import partial
from typing import Any

import pytest
from django.utils import timezone

from apps.harness.engines.codex.catalog import codex_provider
from apps.harness.models.engine_runs import HarnessRun, HarnessTranscriptBatch
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.engine_turns import HarnessEngineRepository

pytestmark = pytest.mark.django_db

BOUND = {"session": {"id": str(uuid.uuid4()), "open": True}}


def _owned(workspace: Any, harness_id: str, **fields: Any) -> HarnessRun:
    """Return a run that owns a chat of the engine."""
    session = HarnessSession.objects.create(
        workspace=workspace,
        organization_id=workspace.organization_id,
        harness_id=harness_id,
        model="openrouter/test/model",
        **fields,
    )
    return HarnessRun.objects.create(
        session=session,
        assistant_message=HarnessMessage.objects.create(
            session=session, role="assistant"
        ),
        organization_id=session.organization_id,
        harness_id=harness_id,
        status="running",
    )


def _store(run: HarnessRun, state: dict[str, Any]) -> bool:
    return HarnessEngineRepository.store_engine_state_if_owner(
        run.id, run.owner_token, run.session_id, state, codex_provider=codex_provider
    )


def _stored(run: HarnessRun) -> HarnessSession:
    return HarnessSession.objects.get(id=run.session_id)


def test_the_engine_state_is_replaced_as_a_whole(harness_workspace):
    run = _owned(harness_workspace, "claude", engine_state={"stale": 1})
    assert _store(run, BOUND)
    assert _stored(run).engine_state == BOUND


def test_a_codex_chat_always_names_its_provider(harness_workspace):
    run = _owned(harness_workspace, "codex", engine_state={"provider_id": "openrouter"})
    assert _store(run, BOUND)
    assert _stored(run).engine_state == {**BOUND, "provider_id": "openrouter"}
    with pytest.raises(ValueError, match="provider cannot be changed"):
        _store(run, {"provider_id": "chatgpt"})


@pytest.mark.parametrize("lost", ["owner_token", "status"])
def test_only_the_owner_of_a_running_turn_stores_it(harness_workspace, lost):
    run = _owned(harness_workspace, "claude", engine_state={"kept": 1})
    successor = {"owner_token": uuid.uuid4(), "status": "interrupted"}[lost]
    HarnessRun.objects.filter(id=run.id).update(**{lost: successor})
    assert not _store(run, BOUND)
    assert _stored(run).engine_state == {"kept": 1}


def _copy(session: HarnessSession) -> None:
    HarnessTranscriptBatch.objects.create(
        session=session,
        external_session_id="ext",
        subpath="",
        digest="a" * 64,
        position=0,
        payload_encrypted="gAAAA",
    )


def test_what_older_releases_copied_goes_with_the_first_turn(harness_workspace):
    """LEGACY(engine-session-copies): they see a chat that has no session yet."""
    run = _owned(harness_workspace, "claude", external_session_id="ext")
    other = _owned(harness_workspace, "claude", external_session_id="other")
    _copy(run.session)
    _copy(other.session)
    assert _store(run, BOUND)
    assert _stored(run).external_session_id == ""
    assert _stored(other).external_session_id == "other"
    copies = HarnessTranscriptBatch.objects.values_list("session_id", flat=True)
    assert list(copies) == [other.session_id]


@pytest.mark.parametrize(
    "settle",
    [
        HarnessEngineRepository.settle_owned_shell,
        partial(HarnessEngineRepository.finalize_owned_turn, status="error"),
    ],
    ids=["shell only", "settled"],
)
@pytest.mark.parametrize("hours", [30, None])
def test_a_turn_ended_by_a_limit_keeps_when_it_resets(harness_workspace, settle, hours):
    retry_at = hours and timezone.now() + timedelta(hours=hours)
    run = _owned(harness_workspace, "codex")
    assert settle(
        run.id, run.owner_token, finish="error", error="Limit.", retry_at=retry_at
    )
    message = HarnessMessage.objects.get(id=run.assistant_message_id)
    assert (message.error, message.retry_at) == ("Limit.", retry_at)
