"""Engine runs: one live attempt per session, unique transcript batches."""

from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from apps.harness.models.engine_runs import HarnessRun, HarnessTranscriptBatch
from apps.harness.models.sessions import HarnessMessage, HarnessSession

pytestmark = pytest.mark.django_db


def _run(session: HarnessSession, status: str = "starting") -> HarnessRun:
    answer = HarnessMessage.objects.create(
        session=session,
        role="assistant",
        position=HarnessMessage.objects.filter(session=session).count(),
    )
    return HarnessRun.objects.create(
        session=session,
        assistant_message=answer,
        organization_id=session.organization_id,
        status=status,
    )


def test_a_session_has_at_most_one_live_run(harness_session: HarnessSession):
    first = _run(harness_session)
    assert str(first) == f"HarnessRun({str(first.id)[:8]}, starting)"
    for status in ("running", "closing"):
        with transaction.atomic(), pytest.raises(IntegrityError):
            _run(harness_session, status)
    first.status = "completed"
    first.save(update_fields=["status"])
    _run(harness_session, "running")
    assert HarnessRun.objects.filter(session=harness_session).count() == 2


def test_transcript_batches_are_unique_by_digest_and_position(
    harness_session: HarnessSession,
):
    def batch(**fields: object) -> HarnessTranscriptBatch:
        values: dict[str, object] = {
            "session": harness_session,
            "external_session_id": "ext",
            "subpath": "",
            "digest": "a" * 64,
            "position": 0,
            "payload_encrypted": "gAAAA",
            **fields,
        }
        return HarnessTranscriptBatch.objects.create(**values)

    batch()
    with transaction.atomic(), pytest.raises(IntegrityError):
        batch(position=1)
    with transaction.atomic(), pytest.raises(IntegrityError):
        batch(digest="b" * 64)
    batch(subpath="subagents/a", position=0)
    harness_session.delete()
    assert not HarnessTranscriptBatch.objects.exists()
