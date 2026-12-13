"""Tests for the encrypted secrets of provider accounts and their bindings."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace

import pytest
from django.utils import timezone

from apps.accounts.models import User
from apps.credentials.domain import ProviderSecretBinding, ProviderSecretScope
from apps.credentials.models import Credential
from apps.credentials.repositories.credentials import (
    CredentialRepository,
    CredentialServiceRepository,
)
from apps.credentials.services.provider_secrets import ProviderSecretService
from apps.harness.models.provider_accounts import ProviderConnection
from apps.organizations.models import Organization
from common.exceptions import ConflictError, NotFoundError
from common.utils import decrypt_value, encrypt_value
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db

SECRET = {"api_key": "sk-test-secret"}


@pytest.fixture
def organization() -> Organization:
    return Organization.objects.create(name="Secrets", slug="provider-secrets")


@pytest.fixture
def user() -> User:
    return create_user("secrets@example.com")


@pytest.fixture
def secrets() -> ProviderSecretService:
    return ProviderSecretService()


@dataclass(frozen=True)
class Account:
    """A provider account, its secret's credential id and its live binding."""

    id: uuid.UUID
    credential_id: uuid.UUID
    binding: ProviderSecretBinding


def _account(
    secrets: ProviderSecretService,
    organization: Organization,
    user: User | None,
    provider: str = "openrouter",
) -> Account:
    credential = secrets.create_provider_secret(
        ProviderSecretScope(
            organization.id, None if user is None else user.id, provider
        ),
        name="Account",
        value=SECRET,
        created_by=user,
    )
    account = ProviderConnection.objects.create(
        organization=organization,
        user=user,
        provider=provider,
        label=uuid.uuid4().hex,
        credential=credential,
    )
    binding = ProviderSecretBinding(
        organization_id=organization.id,
        user_id=None if user is None else user.id,
        provider=provider,
        account_id=account.id,
    )
    return Account(account.id, credential.id, binding)


def test_secrets_are_stored_encrypted_and_never_attachable(
    secrets: ProviderSecretService, organization: Organization, user: User
) -> None:
    """The JSON is encrypted; ordinary credential reads never see the row."""
    account = _account(secrets, organization, user)
    credential = Credential.objects.get(id=account.credential_id)

    assert "sk-test-secret" not in credential.encrypted_value
    assert decrypt_value(credential.encrypted_value) == '{"api_key": "sk-test-secret"}'
    assert credential.service.credential_type == "provider_secret"
    assert credential.service.slug == "provider-account-openrouter"
    assert (credential.user_id, credential.organization_id) == (user.id, None)
    assert credential.created_by_id == user.id
    assert CredentialRepository.get_by_id(credential.id) is None
    assert CredentialServiceRepository.get_by_id(credential.service_id) is None
    assert secrets.get_provider_secret(credential.id, account.binding) == SECRET


def test_shared_accounts_store_organization_owned_secrets(
    secrets: ProviderSecretService, organization: Organization
) -> None:
    """A shared account's secret belongs to the organization."""
    account = _account(secrets, organization, None)
    credential = Credential.objects.get(id=account.credential_id)

    assert (credential.user_id, credential.organization_id) == (None, organization.id)
    assert secrets.get_provider_secret(credential.id, account.binding) == SECRET


def test_one_internal_service_per_organization_and_provider(
    secrets: ProviderSecretService, organization: Organization, user: User
) -> None:
    """Accounts of one provider share the internal service of their org."""
    first = _account(secrets, organization, user)
    second = _account(secrets, organization, None)
    other = _account(secrets, organization, user, provider="chatgpt")

    services = {
        account.id: Credential.objects.get(id=account.credential_id).service_id
        for account in (first, second, other)
    }
    assert services[first.id] == services[second.id] != services[other.id]


def test_a_reserved_slug_taken_by_an_ordinary_service_is_a_conflict(
    secrets: ProviderSecretService, organization: Organization, user: User
) -> None:
    """The internal service never adopts a colliding ordinary service."""
    from apps.credentials.models import CredentialService

    CredentialService.objects.create(
        name="Squatter",
        slug="provider-account-openrouter",
        organization=organization,
        credential_type="env",
    )

    with pytest.raises(ConflictError, match="Reserved provider-account"):
        secrets.create_provider_secret(
            ProviderSecretScope(organization.id, user.id, "openrouter"),
            name="Account",
            value=SECRET,
        )


@pytest.mark.parametrize(
    "change",
    [
        lambda b: replace(b, account_id=uuid.uuid4()),
        lambda b: replace(b, provider="chatgpt"),
        lambda b: replace(b, user_id=None),
        lambda b: replace(b, organization_id=uuid.uuid4()),
    ],
    ids=["account", "provider", "scope", "organization"],
)
def test_reads_require_the_exact_live_binding(
    secrets: ProviderSecretService,
    organization: Organization,
    user: User,
    change: Callable[[ProviderSecretBinding], ProviderSecretBinding],
) -> None:
    """Another account, provider, scope or organization reads nothing."""
    account = _account(secrets, organization, user)
    wrong = change(account.binding)

    with pytest.raises(NotFoundError) as raised:
        secrets.get_provider_secret(account.credential_id, wrong)

    assert raised.value.message == f"Credential '{account.credential_id}' not found"
    assert raised.value.resource == "Credential"


def test_secrets_of_deleted_accounts_are_unreadable(
    secrets: ProviderSecretService, organization: Organization, user: User
) -> None:
    """A soft-deleted account no longer binds its secret."""
    account = _account(secrets, organization, user)
    ProviderConnection.objects.filter(id=account.id).update(deleted_at=timezone.now())

    with pytest.raises(NotFoundError):
        secrets.get_provider_secret(account.credential_id, account.binding)


def test_batch_reads_return_only_visible_bound_accounts(
    secrets: ProviderSecretService, organization: Organization, user: User
) -> None:
    """Shared and own accounts are returned; others are omitted."""
    own = _account(secrets, organization, user)
    shared = _account(secrets, organization, None)
    foreign = _account(secrets, organization, create_user("other@example.com"))

    found = secrets.get_provider_secrets(
        organization_id=organization.id,
        user_id=user.id,
        account_ids=[own.id, shared.id, foreign.id, uuid.uuid4()],
    )

    assert found == {own.id: SECRET, shared.id: SECRET}
    assert (
        secrets.get_provider_secrets(
            organization_id=organization.id, user_id=user.id, account_ids=[]
        )
        == {}
    )


@pytest.mark.parametrize("stored", ['["not", "an", "object"]', "not json"])
def test_secrets_that_are_not_json_objects_read_as_empty(
    secrets: ProviderSecretService,
    organization: Organization,
    user: User,
    stored: str,
) -> None:
    """A corrupt secret decodes to an empty object in single and batch reads."""
    account = _account(secrets, organization, user)
    Credential.objects.filter(id=account.credential_id).update(
        encrypted_value=encrypt_value(stored)
    )

    assert secrets.get_provider_secret(account.credential_id, account.binding) == {}
    assert secrets.get_provider_secrets(
        organization_id=organization.id, user_id=user.id, account_ids=[account.id]
    ) == {account.id: {}}


def test_updates_need_the_live_binding(
    secrets: ProviderSecretService, organization: Organization, user: User
) -> None:
    """A stale binding changes nothing and reports False."""
    account = _account(secrets, organization, user)
    stale = replace(account.binding, user_id=None)

    assert not secrets.update_provider_secret(
        account.credential_id, {"api_key": "x"}, stale
    )
    assert secrets.update_provider_secret(
        account.credential_id, {"api_key": "rotated"}, account.binding
    )
    assert secrets.get_provider_secret(account.credential_id, account.binding) == {
        "api_key": "rotated"
    }


def test_reassigning_moves_the_secret_with_its_account(
    secrets: ProviderSecretService, organization: Organization, user: User
) -> None:
    """Sharing a private account moves its secret to the organization scope."""
    account = _account(secrets, organization, user)

    assert secrets.reassign_provider_secret(
        account.credential_id, account.binding, user_id=None
    )
    ProviderConnection.objects.filter(id=account.id).update(user=None)

    credential = Credential.objects.get(id=account.credential_id)
    assert (credential.user_id, credential.organization_id) == (None, organization.id)
    shared = replace(account.binding, user_id=None)
    assert secrets.get_provider_secret(account.credential_id, shared) == SECRET
    assert not secrets.reassign_provider_secret(
        account.credential_id, account.binding, user_id=user.id
    )


def test_reassigning_a_shared_secret_makes_it_private_to_the_user(
    secrets: ProviderSecretService, organization: Organization, user: User
) -> None:
    account = _account(secrets, organization, None)

    assert secrets.reassign_provider_secret(
        account.credential_id, account.binding, user_id=user.id
    )

    credential = Credential.objects.get(id=account.credential_id)
    assert (credential.user_id, credential.organization_id) == (user.id, None)


def test_a_binding_must_match_the_accounts_current_scope(
    secrets: ProviderSecretService, organization: Organization, user: User
) -> None:
    """After an account is shared, its old private binding writes nothing."""
    account = _account(secrets, organization, user)
    ProviderConnection.objects.filter(id=account.id).update(user=None)

    assert not secrets.update_provider_secret(
        account.credential_id, {"api_key": "x"}, account.binding
    )
    assert not secrets.reassign_provider_secret(
        account.credential_id, account.binding, user_id=None
    )


def test_deletes_need_the_live_binding(
    secrets: ProviderSecretService, organization: Organization, user: User
) -> None:
    """A stale binding deletes nothing."""
    account = _account(secrets, organization, user)
    stale = replace(account.binding, provider="chatgpt")

    secrets.delete_provider_secret(account.credential_id, stale)
    assert Credential.objects.filter(id=account.credential_id).exists()

    secrets.delete_provider_secret(account.credential_id, account.binding)
    assert not Credential.objects.filter(id=account.credential_id).exists()
