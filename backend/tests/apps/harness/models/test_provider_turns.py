"""Provider turns: one per answer, active until settled, kept after the initiator."""

from __future__ import annotations

import pytest

from apps.harness.models.provider_turns import ProviderTurn, ProviderTurnMutex
from apps.harness.models.sessions import HarnessMessage, HarnessSession

pytestmark = pytest.mark.django_db


def test_a_turn_snapshots_nothing_by_default_and_is_live(
    harness_session: HarnessSession, provider_account_user
):
    answer = HarnessMessage.objects.create(session=harness_session, role="assistant")
    turn = ProviderTurn.objects.create(
        assistant_message=answer,
        organization_id=harness_session.organization_id,
        initiated_by=provider_account_user,
    )
    assert (turn.active, turn.cancel_requested, turn.account_ids) == (True, False, {})
    assert str(turn) == f"ProviderTurn({str(turn.id)[:8]}, active=True)"
    provider_account_user.delete()
    turn.refresh_from_db()
    assert turn.initiated_by_id is None
    answer.delete()
    assert not ProviderTurn.objects.filter(id=turn.id).exists()


def test_the_mutex_row_names_itself():
    mutex = ProviderTurnMutex.objects.create()
    assert str(mutex) == f"ProviderTurnMutex({mutex.id})"
