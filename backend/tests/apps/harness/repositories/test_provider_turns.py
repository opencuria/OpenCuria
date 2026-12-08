"""Tests for per-answer provider snapshots, holders and account revocation."""

from __future__ import annotations

import uuid

import pytest

from apps.harness.models.provider_turns import ProviderTurn
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.provider_turns import ProviderTurnRepository as Repo

pytestmark = pytest.mark.django_db

ACCOUNT = uuid.UUID(int=11)
OTHER = uuid.UUID(int=12)


@pytest.fixture
def new_turn(harness_session, provider_account_user):
    def create(accounts: dict[str, str] | None = None, user=provider_account_user):
        answer = HarnessMessageRepository.create(
            session_id=harness_session.id, role="assistant"
        )
        with Repo.admission_transaction():
            return Repo.create(
                assistant_message_id=answer.id,
                organization_id=harness_session.organization_id,
                user_id=user.id if user else None,
                account_ids=accounts or {},
            )

    return create


def test_a_new_turn_is_live_with_one_holder(new_turn) -> None:
    accounts = {"openrouter": str(ACCOUNT)}
    turn = new_turn(accounts)
    assert (turn.active, turn.cancel_requested) == (True, False)
    assert turn.account_ids == accounts
    assert turn.account_ids is not accounts
    assert len(turn.holder_tokens) == 1
    assert turn.dependency_account_ids == []
    assert Repo.get(turn.id) == turn
    assert Repo.get(uuid.uuid4()) is None


def test_dependencies_are_recorded_once(new_turn) -> None:
    turn = new_turn()
    Repo.add_dependency(turn, ACCOUNT)
    Repo.add_dependency(turn, ACCOUNT)
    stored = Repo.get(turn.id)
    assert stored is not None
    assert stored.used_account_ids == [str(ACCOUNT)]
    assert stored.dependency_account_ids == [str(ACCOUNT)]


def test_revocation_flags_active_turns_using_the_account(new_turn) -> None:
    selected = new_turn({"openrouter": str(ACCOUNT)})
    dependent = new_turn()
    Repo.add_dependency(dependent, ACCOUNT)
    unrelated = new_turn({"openrouter": str(OTHER)})
    finished = new_turn({"openrouter": str(ACCOUNT)})
    Repo.finish_once(finished.id, finished.holder_tokens[0])
    assert Repo.revoke_account(ACCOUNT) == 2
    assert Repo.cancellation_reason(selected.id) == "account_revoked"
    assert Repo.cancellation_reason(dependent.id) == "account_revoked"
    assert Repo.cancellation_reason(unrelated.id) == ""
    assert Repo.cancellation_reason(finished.id) == ""
    stored = Repo.get(selected.id)
    assert stored is not None
    assert stored.revoked_account_id == ACCOUNT
    assert Repo.revoke_account(uuid.UUID(int=99)) == 0


def test_the_allowed_user_keeps_their_turns(new_turn, provider_account_user) -> None:
    mine = new_turn({"openrouter": str(ACCOUNT)})
    assert Repo.revoke_account(ACCOUNT, allowed_user_id=provider_account_user.id) == 0
    assert Repo.cancellation_reason(mine.id) == ""


def test_member_removal_revokes_their_active_turns(
    new_turn, provider_account_user, harness_session
) -> None:
    turn = new_turn({"openrouter": str(ACCOUNT), "bad": "not-a-uuid"})
    Repo.add_dependency(turn, OTHER)
    without_accounts = new_turn()
    accounts = Repo.revoke_member_turns(
        harness_session.organization_id, provider_account_user.id
    )
    assert accounts == {ACCOUNT, OTHER}
    stored = Repo.get(turn.id)
    assert stored is not None
    assert (stored.cancel_requested, stored.revoked_account_id) == (True, ACCOUNT)
    bare = Repo.get(without_accounts.id)
    assert bare is not None
    assert (bare.cancel_requested, bare.revoked_account_id) == (True, None)
    assert Repo.revoke_member_turns(uuid.uuid4(), provider_account_user.id) == set()


def test_a_turn_ends_when_its_last_holder_finishes(new_turn) -> None:
    turn = new_turn()
    first = turn.holder_tokens[0]
    assert Repo.add_hold(turn.id, "follow-up") is True
    assert Repo.add_hold(turn.id, "follow-up") is True
    assert Repo.finish_once(turn.id, first) is True
    assert Repo.finish_once(turn.id, first) is False
    live = Repo.get(turn.id)
    assert live is not None
    assert (live.active, live.holder_tokens) == (True, ["follow-up"])
    assert Repo.finish_once(turn.id, "unknown") is False
    assert Repo.finish_once(turn.id, "follow-up") is True
    done = Repo.get(turn.id)
    assert done is not None
    assert done.active is False
    assert done.completed_at is not None
    assert Repo.add_hold(turn.id, "late") is False
    assert Repo.finish_once(turn.id, "follow-up") is False


def test_revoked_turns_take_no_new_holders(new_turn) -> None:
    turn = new_turn({"openrouter": str(ACCOUNT)})
    with Repo.admission_transaction():
        Repo.mark_revoked(Repo.lock_turn(turn.id), ACCOUNT)
    assert Repo.add_hold(turn.id, "follow-up") is False
    assert Repo.cancellation_reason(turn.id) == "account_revoked"


def test_a_monitor_hold_outlives_the_holders(new_turn) -> None:
    turn = new_turn()
    Repo.set_monitor_required(turn.id)
    assert Repo.monitor_required(turn.id) is True
    Repo.finish_once(turn.id, turn.holder_tokens[0])
    held = Repo.get(turn.id)
    assert held is not None
    assert held.active is True
    Repo.clear_monitor_required(turn.id)
    released = Repo.get(turn.id)
    assert released is not None
    assert released.active is False
    assert Repo.monitor_required(turn.id) is False
    Repo.clear_monitor_required(turn.id)


def test_clearing_the_monitor_keeps_turns_with_holders_alive(new_turn) -> None:
    turn = new_turn()
    Repo.set_monitor_required(turn.id)
    Repo.clear_monitor_required(turn.id)
    live = ProviderTurn.objects.get(id=turn.id)
    assert (live.active, live.monitor_required) == (True, False)
