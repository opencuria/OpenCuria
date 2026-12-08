"""Provider accounts and selections: scoped reads, writes and revocation."""

from __future__ import annotations

import pytest
from django.db import transaction

from apps.accounts.models import User
from apps.credentials.domain import ProviderSecretScope
from apps.credentials.services.provider_secrets import ProviderSecretService
from apps.harness.models.provider_accounts import ProviderConnection, ProviderSelection
from apps.harness.repositories.provider_accounts import ProviderAccountRepository
from apps.organizations.models import Organization
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db

Repo = ProviderAccountRepository


@pytest.fixture
def member() -> User:
    return create_user(email="member@example.invalid")


@pytest.fixture
def other() -> User:
    return create_user(email="other@example.invalid")


def _account(
    organization: Organization,
    user: User | None,
    *,
    provider: str = "openrouter",
    label: str = "account",
) -> ProviderConnection:
    return Repo.create(
        organization_id=organization.id,
        user_id=None if user is None else user.id,
        provider=provider,
        label=label,
        credential_id=None,
        config={"base": label},
    )


def test_members_see_shared_and_their_own_live_accounts(
    organization: Organization, member: User, other: User
) -> None:
    shared = _account(organization, None, label="shared")
    own = _account(organization, member, label="own", provider="chatgpt")
    _account(organization, other, label="foreign")
    deleted = _account(organization, member, label="deleted")
    Repo.soft_delete(deleted)
    elsewhere = Organization.objects.create(name="Elsewhere", slug="elsewhere-pa")
    _account(elsewhere, member, label="elsewhere")

    visible = Repo.list_visible(organization.id, member.id)

    assert {account.label for account in visible} == {"shared", "own"}
    assert Repo.list_visible(organization.id, member.id, "chatgpt") == [own]
    assert Repo.get_visible(organization.id, member.id, shared.id) == shared
    assert Repo.get_visible(organization.id, member.id, own.id, lock=True) == own
    assert Repo.get_visible(organization.id, other.id, own.id) is None
    assert Repo.get_visible(organization.id, member.id, deleted.id) is None
    assert Repo.get_visible(elsewhere.id, member.id, shared.id) is None


def test_internal_reads_by_id_skip_or_keep_deleted_accounts(
    organization: Organization, member: User
) -> None:
    live = _account(organization, member, label="live")
    gone = _account(organization, member, label="gone")
    Repo.soft_delete(gone)

    assert Repo.get_by_id(live.id) == live
    assert Repo.get_by_id(live.id, lock=True) == live
    assert Repo.get_by_id(gone.id) is None
    assert set(Repo.list_by_ids([live.id, gone.id])) == {live, gone}
    assert Repo.list_live_for_user(member.id) == [live]


def test_updates_persist_metadata_and_ownership_scope(
    organization: Organization, member: User
) -> None:
    account = _account(organization, member)

    updated = Repo.update(
        account,
        label="renamed",
        credential_id=None,
        config={"base": "v2"},
        user_id=None,
    )

    stored = ProviderConnection.objects.get(id=account.id)
    assert (stored.label, stored.config, stored.user_id) == (
        "renamed",
        {"base": "v2"},
        None,
    )
    assert updated.label == "renamed"


def test_soft_delete_keeps_the_identity_without_its_secret(
    organization: Organization, member: User
) -> None:
    secret = ProviderSecretService().create_provider_secret(
        ProviderSecretScope(organization.id, member.id, "openrouter"),
        name="Synthetic account",
        value={"api_key": "sk-synthetic"},
        created_by=member,
    )
    account = _account(organization, member)
    Repo.update(
        account, label="keyed", credential_id=secret.id, config={}, user_id=member.id
    )
    assert ProviderConnection.objects.get(id=account.id).credential_id == secret.id

    Repo.soft_delete(account)

    stored = ProviderConnection.objects.get(id=account.id)
    assert stored.deleted_at is not None
    assert stored.credential_id is None


def test_selections_store_explicit_choices_and_revive_revoked_ones(
    organization: Organization, member: User, other: User
) -> None:
    account = _account(organization, member)

    Repo.set_selection(organization.id, member.id, "openrouter", account.id)
    Repo.set_selection(organization.id, member.id, "chatgpt", None)
    Repo.set_selection(organization.id, other.id, "openrouter", account.id)
    Repo.clear_selections(account.id)
    Repo.set_selection(organization.id, member.id, "openrouter", account.id)

    selections = {
        row.provider: (row.account_id, row.is_revoked)
        for row in Repo.list_selections(organization.id, member.id)
    }
    assert selections == {"openrouter": (account.id, False), "chatgpt": (None, False)}
    assert [
        (row.account_id, row.is_revoked)
        for row in Repo.list_selections(organization.id, other.id)
    ] == [(None, True)]


def test_initializing_a_selection_never_overrides_a_choice(
    organization: Organization, member: User
) -> None:
    first = _account(organization, member, label="first")
    second = _account(organization, member, label="second")
    Repo.set_selection(organization.id, member.id, "chatgpt", None)

    kept = Repo.initialize_selection(organization.id, member.id, "chatgpt", first.id)
    created = Repo.initialize_selection(
        organization.id, member.id, "openrouter", first.id
    )
    again = Repo.initialize_selection(
        organization.id, member.id, "openrouter", second.id
    )

    assert kept.account_id is None
    assert created.account_id == first.id
    assert again.account_id == first.id
    assert ProviderSelection.objects.filter(user=member).count() == 2


def test_unsharing_revokes_the_selections_of_everyone_but_the_owner(
    organization: Organization, member: User, other: User
) -> None:
    account = _account(organization, None)
    Repo.set_selection(organization.id, member.id, "openrouter", account.id)
    Repo.set_selection(organization.id, other.id, "openrouter", account.id)

    Repo.clear_selections_for_others(account.id, member.id)

    rows = {
        row.user_id: (row.account_id, row.is_revoked)
        for row in ProviderSelection.objects.filter(provider="openrouter")
    }
    assert rows == {member.id: (account.id, False), other.id: (None, True)}


def _refused_workflow(organization: Organization, member: User) -> None:
    with Repo.account_transaction():
        _account(organization, member, label="rolled back")
        raise RuntimeError("policy refused")


def test_account_workflows_are_atomic_and_effects_wait_for_the_commit(
    organization: Organization, member: User, django_capture_on_commit_callbacks
) -> None:
    effects: list[str] = []

    with pytest.raises(RuntimeError, match="policy refused"):
        _refused_workflow(organization, member)
    with (
        django_capture_on_commit_callbacks(execute=True),
        Repo.account_transaction(),
    ):
        _account(organization, member, label="kept")
        Repo.after_commit(lambda: effects.append("published"))
        assert effects == []
        assert transaction.get_connection().in_atomic_block

    assert effects == ["published"]
    assert [a.label for a in Repo.list_visible(organization.id, member.id)] == ["kept"]
