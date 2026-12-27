"""A Codex session forgets its thread and keeps one checkpoint."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from apps.harness.engines.codex.catalog import codex_provider
from apps.harness.models.engine_runs import HarnessRun, HarnessTranscriptBatch
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.engine_transcripts import (
    ExternalBinding,
    HarnessEngineRepository,
    OwnedCheckpoint,
)

pytestmark = pytest.mark.django_db

FIRST, SECOND = str(uuid.uuid4()), str(uuid.uuid4())


def _owned(
    workspace: Any, harness_id: str, thread: str = "thread-1"
) -> tuple[HarnessSession, HarnessRun]:
    """Return a session that is bound to a thread and the run that owns it."""
    session = HarnessSession.objects.create(
        workspace=workspace,
        organization_id=workspace.organization_id,
        harness_id=harness_id,
        model="openrouter/test/model",
        external_session_id=thread,
        engine_state={"provider_id": "openrouter", "codex_generation": "g"},
    )
    message = HarnessMessage.objects.create(session=session, role="assistant")
    run = HarnessRun.objects.create(
        session=session,
        assistant_message=message,
        organization_id=session.organization_id,
        harness_id=harness_id,
        status="running",
    )
    return session, run


def _bind(run: HarnessRun, thread: str, **state: object) -> bool:
    return HarnessEngineRepository.bind_external_session_if_owner(
        run.id,
        run.owner_token,
        run.session_id,
        ExternalBinding(thread, state),
        codex_provider=codex_provider,
    )


def test_a_codex_session_forgets_its_thread_and_takes_a_new_one(harness_workspace):
    session, run = _owned(harness_workspace, "codex")
    assert not _bind(run, "thread-2"), "a thread is never swapped silently"
    assert _bind(run, "", codex_generation="")
    session.refresh_from_db()
    run.refresh_from_db()
    assert (session.external_session_id, run.external_session_id) == ("", "")
    assert session.engine_state == {"provider_id": "openrouter", "codex_generation": ""}
    assert _bind(run, "thread-2")
    session.refresh_from_db()
    assert session.external_session_id == "thread-2"


def test_other_engines_keep_their_session(harness_workspace):
    session, run = _owned(harness_workspace, "claude")
    with pytest.raises(ValueError, match="external_session_id"):
        _bind(run, "")
    session.refresh_from_db()
    assert session.external_session_id == "thread-1"


def _checkpoint(run: HarnessRun, thread: str, generation: str) -> None:
    HarnessEngineRepository.replace_owned_checkpoint(
        OwnedCheckpoint(
            session_id=run.session_id,
            run_id=run.id,
            owner_token=run.owner_token,
            external_session_id=thread,
            subpath="codex/checkpoint-v1",
            generation=generation,
            snapshot={"of": thread},
        )
    )


def test_a_checkpoint_replaces_the_one_of_a_forgotten_thread(harness_workspace):
    session, run = _owned(harness_workspace, "codex", FIRST)
    HarnessEngineRepository.append_transcript_entries(
        session.id, external_session_id=FIRST, subpath="elsewhere", entries=[{"a": 1}]
    )
    _checkpoint(run, FIRST, str(uuid.uuid4()))
    with pytest.raises(ValueError, match="another thread"):
        _checkpoint(run, SECOND, str(uuid.uuid4()))
    assert _bind(run, "")
    _checkpoint(run, SECOND, str(uuid.uuid4()))
    kept = HarnessTranscriptBatch.objects.filter(session=session)
    assert set(kept.values_list("external_session_id", "subpath")) == {
        (FIRST, "elsewhere"),
        (SECOND, "codex/checkpoint-v1"),
    }


def test_only_the_binding_makes_a_forgotten_thread_usable_again(harness_workspace):
    """Whoever dies between checkpoint and binding leaves a session without a thread."""
    session, run = _owned(harness_workspace, "codex", FIRST)
    assert _bind(run, "", codex_generation="")
    generation = str(uuid.uuid4())
    _checkpoint(run, FIRST, generation)
    session.refresh_from_db()
    assert session.external_session_id == ""
    assert _bind(run, FIRST, codex_generation=generation)
    session.refresh_from_db()
    assert session.external_session_id == FIRST
