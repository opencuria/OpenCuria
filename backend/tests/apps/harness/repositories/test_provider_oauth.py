"""Tests for the persisted ChatGPT device-code OAuth flow state."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.harness.models.provider_accounts import ProviderConnection, ProviderOAuthFlow
from apps.harness.repositories.provider_oauth import ProviderOAuthRepository as Repo
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db

Status = ProviderOAuthFlow.Status


@pytest.fixture
def user():
    return create_user(f"oauth-{uuid.uuid4().hex[:8]}@example.com", "secret")


def _flow(organization, user, *, label="ChatGPT", shared=False, target=None):
    return Repo.create(
        organization_id=organization.id,
        user_id=user.id,
        target_account_id=target,
        label=label,
        shared=shared,
        device_auth_id="device-secret",
        user_code="CODE-1234",
        interval=5,
    )


def _age(flow, **delta: float) -> None:
    ProviderOAuthFlow.objects.filter(pk=flow.pk).update(
        created_at=timezone.now() - timedelta(**delta)
    )


def test_device_codes_are_encrypted_at_rest(organization, user) -> None:
    flow = _flow(organization, user)
    assert "device-secret" not in flow.device_auth_id_encrypted
    assert "CODE-1234" not in flow.user_code_encrypted
    assert Repo.device_codes(flow) == ("device-secret", "CODE-1234")
    assert Repo.get_owned(flow.id, organization.id, user.id) == flow
    other = create_user(f"oauth-{uuid.uuid4().hex[:8]}@example.com", "secret")
    assert Repo.get_owned(flow.id, organization.id, other.id) is None
    assert Repo.get_owned(flow.id, uuid.uuid4(), user.id) is None


def test_new_logins_reserve_a_unique_label_per_scope(organization, user) -> None:
    ProviderConnection.objects.create(
        organization=organization, user=user, provider="chatgpt", label="chatgpt"
    )
    assert _flow(organization, user).label == "ChatGPT 2"
    assert _flow(organization, user).label == "ChatGPT 3"
    assert _flow(organization, user, shared=True).label == "ChatGPT"
    target = uuid.uuid4()
    assert _flow(organization, user, target=target).label == "ChatGPT"
    other = create_user(f"oauth-{uuid.uuid4().hex[:8]}@example.com", "secret")
    assert _flow(organization, other).label == "ChatGPT"
    # Shared logins count only shared reservations (not the personal "ChatGPT 3").
    assert _flow(organization, other, shared=True).label == "ChatGPT 2"


def test_finished_flows_and_deleted_accounts_free_their_label(
    organization, user
) -> None:
    done = _flow(organization, user)
    Repo.cancel(done.id, organization.id, user.id)
    ProviderConnection.objects.create(
        organization=organization,
        user=user,
        provider="chatgpt",
        label="ChatGPT",
        deleted_at=timezone.now(),
    )
    assert _flow(organization, user).label == "ChatGPT"


def test_suffixed_labels_stay_within_the_column(organization, user) -> None:
    long_label = "L" * 255
    _flow(organization, user, label=long_label)
    second = _flow(organization, user, label=long_label)
    assert len(second.label) == 255
    assert second.label.endswith(" 2")


def test_a_pending_flow_is_claimed_once_by_its_owner(organization, user) -> None:
    flow = _flow(organization, user)
    other = create_user(f"oauth-{uuid.uuid4().hex[:8]}@example.com", "secret")
    assert Repo.claim(flow.id, organization.id, other.id) == (None, "no_flow")
    claimed, outcome = Repo.claim(flow.id, organization.id, user.id)
    assert outcome == "claimed"
    assert claimed is not None
    assert claimed.status == Status.POLLING
    assert claimed.poll_token is not None
    again, outcome = Repo.claim(flow.id, organization.id, user.id)
    assert (outcome, again) == ("polling", claimed)


def test_old_flows_expire_and_stale_polls_are_recovered(organization, user) -> None:
    old = _flow(organization, user)
    _age(old, seconds=601)
    flow, outcome = Repo.claim(old.id, organization.id, user.id)
    assert outcome == "expired"
    assert flow is not None
    assert flow.status == Status.EXPIRED
    stuck = _flow(organization, user)
    Repo.claim(stuck.id, organization.id, user.id)
    ProviderOAuthFlow.objects.filter(pk=stuck.pk).update(
        updated_at=timezone.now() - timedelta(seconds=121)
    )
    recovered, outcome = Repo.claim(stuck.id, organization.id, user.id)
    assert outcome == "claimed"
    assert recovered is not None
    assert recovered.status == Status.POLLING


def test_only_the_poll_holder_releases_or_finishes(organization, user) -> None:
    flow = _flow(organization, user)
    claimed, _ = Repo.claim(flow.id, organization.id, user.id)
    assert claimed is not None
    token = claimed.poll_token
    assert token is not None
    Repo.release_to_pending(flow.id, uuid.uuid4())
    flow.refresh_from_db()
    assert flow.status == Status.POLLING
    Repo.release_to_pending(flow.id, token)
    flow.refresh_from_db()
    assert (flow.status, flow.poll_token) == (Status.PENDING, None)
    claimed, _ = Repo.claim(flow.id, organization.id, user.id)
    assert claimed is not None
    assert claimed.poll_token is not None
    Repo.set_terminal(flow.id, Status.DENIED, uuid.uuid4())
    flow.refresh_from_db()
    assert flow.status == Status.POLLING
    Repo.set_terminal(flow.id, Status.DENIED, claimed.poll_token)
    flow.refresh_from_db()
    assert flow.status == Status.DENIED
    assert (flow.device_auth_id_encrypted, flow.user_code_encrypted) == ("", "")


def test_a_cancelled_flow_is_never_finished(organization, user) -> None:
    flow = _flow(organization, user)
    claimed, _ = Repo.claim(flow.id, organization.id, user.id)
    assert claimed is not None
    token = claimed.poll_token
    assert token is not None
    other = create_user(f"oauth-{uuid.uuid4().hex[:8]}@example.com", "secret")
    assert Repo.cancel(flow.id, organization.id, other.id) is False
    assert Repo.cancel(flow.id, organization.id, user.id) is True
    assert Repo.cancel(flow.id, organization.id, user.id) is False
    Repo.set_terminal(flow.id, Status.DENIED, token)
    assert Repo.claim_completion(flow.id, organization.id, user.id, token) is None
    flow.refresh_from_db()
    assert flow.status == Status.CANCELLED
    assert flow.user_code_encrypted == ""


def test_a_completion_consumes_the_poll_once_in_time(organization, user) -> None:
    flow = _flow(organization, user)
    claimed, _ = Repo.claim(flow.id, organization.id, user.id)
    assert claimed is not None
    token = claimed.poll_token
    assert token is not None
    assert (
        Repo.claim_completion(flow.id, organization.id, user.id, uuid.uuid4()) is None
    )
    consumed = Repo.claim_completion(flow.id, organization.id, user.id, token)
    assert consumed is not None
    assert consumed.status == Status.CONSUMED
    assert Repo.claim_completion(flow.id, organization.id, user.id, token) is None
    Repo.set_terminal(flow.id, Status.DENIED, token)
    consumed.refresh_from_db()
    assert consumed.status == Status.CONSUMED
    Repo.mark_completed(consumed, "acct-1")
    consumed.refresh_from_db()
    assert (consumed.connected_account_id, consumed.poll_token) == ("acct-1", None)
    assert consumed.device_auth_id_encrypted == ""
    late = _flow(organization, user)
    late_claim, _ = Repo.claim(late.id, organization.id, user.id)
    assert late_claim is not None
    _age(late, seconds=601)
    assert late_claim.poll_token is not None
    assert (
        Repo.claim_completion(late.id, organization.id, user.id, late_claim.poll_token)
        is None
    )


def test_cleanup_keeps_flows_of_the_last_day(organization, user) -> None:
    old = _flow(organization, user)
    recent = _flow(organization, user)
    _age(old, days=1, seconds=1)
    _age(recent, hours=23)
    assert Repo.cleanup_expired() == 1
    assert list(ProviderOAuthFlow.objects.values_list("id", flat=True)) == [recent.id]
