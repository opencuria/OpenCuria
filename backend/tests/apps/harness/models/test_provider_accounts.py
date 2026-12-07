"""Provider accounts, selections, OAuth flows and refresh leases."""

from __future__ import annotations

import uuid

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.harness.models.provider_accounts import (
    ProviderConfig,
    ProviderConnection,
    ProviderOAuthFlow,
    ProviderRefreshLease,
    ProviderSelection,
)
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db


@pytest.fixture
def user():
    return create_user(f"accounts-{uuid.uuid4().hex[:8]}@example.com", "secret")


def _account(organization, user=None, *, label="Work", **fields) -> ProviderConnection:
    return ProviderConnection.objects.create(
        organization=organization,
        user=user,
        provider="openrouter",
        label=label,
        **fields,
    )


def test_accounts_name_their_scope_and_auth_type_without_secrets(organization, user):
    shared = _account(organization, config={"auth_type": "api_token"})
    personal = _account(organization, user)
    assert (shared.scope, personal.scope) == ("organization", "personal")
    assert (shared.auth_type, personal.auth_type) == ("api_token", "")
    assert str(shared) == f"ProviderConnection(org={organization.id}, openrouter)"


def test_live_labels_are_unique_per_scope(organization, user):
    _account(organization)
    _account(organization, user)
    other = create_user(f"accounts-{uuid.uuid4().hex[:8]}@example.com", "secret")
    _account(organization, other)
    with transaction.atomic(), pytest.raises(IntegrityError):
        _account(organization)
    with transaction.atomic(), pytest.raises(IntegrityError):
        _account(organization, user)


def test_deleted_accounts_free_their_label(organization, user):
    gone = _account(organization, user, deleted_at=timezone.now())
    again = _account(organization, user)
    assert gone.label == again.label
    _account(organization, deleted_at=timezone.now())
    _account(organization)


def test_accounts_are_listed_by_provider_then_age(organization):
    first = _account(organization, label="a")
    chatgpt = ProviderConnection.objects.create(
        organization=organization, provider="chatgpt", label="b"
    )
    second = _account(organization, label="c")
    assert list(ProviderConnection.objects.filter(organization=organization)) == [
        chatgpt,
        first,
        second,
    ]


def test_one_selection_per_user_and_provider_survives_account_deletion(
    organization, user
):
    account = _account(organization, user)
    selection = ProviderSelection.objects.create(
        organization=organization, user=user, provider="openrouter", account=account
    )
    assert selection.is_revoked is False
    assert str(selection) == f"ProviderSelection(org={organization.id}, openrouter)"
    with transaction.atomic(), pytest.raises(IntegrityError):
        ProviderSelection.objects.create(
            organization=organization, user=user, provider="openrouter"
        )
    account.delete()
    selection.refresh_from_db()
    assert selection.account_id is None


def test_oauth_flows_start_pending_and_hide_their_codes(organization, user):
    flow = ProviderOAuthFlow.objects.create(
        organization=organization,
        user=user,
        device_auth_id_encrypted="enc-device",
        user_code_encrypted="enc-code",
    )
    assert flow.status == ProviderOAuthFlow.Status.PENDING
    assert (flow.label, flow.shared, flow.interval) == ("ChatGPT", False, 5)
    assert str(flow) == f"ProviderOAuthFlow({flow.id}, status=pending)"
    assert "enc" not in str(flow)


def test_refresh_leases_start_unowned_and_go_with_the_account(organization):
    account = _account(organization)
    lease = ProviderRefreshLease.objects.create(account=account)
    assert (lease.owner, lease.generation, lease.expires_at) == (None, 0, None)
    assert str(lease) == f"ProviderRefreshLease({account.id}, generation=0)"
    account.delete()
    assert not ProviderRefreshLease.objects.filter(account_id=account.id).exists()


def test_helper_model_defaults_exist_once_per_org(organization):
    config = ProviderConfig.objects.create(organization=organization)
    assert (config.small_model, config.speech_model) == ("", "")
    assert str(config) == f"ProviderConfig(org={organization.id})"
    with transaction.atomic(), pytest.raises(IntegrityError):
        ProviderConfig.objects.create(organization=organization)
