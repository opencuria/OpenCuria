"""Tests for the accounts repositories: users, SSO identities and API keys."""

from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from apps.accounts.models import APIKey, User
from apps.accounts.repositories import (
    APIKeyRepository,
    NewAPIKey,
    SsoIdentityRepository,
    UserRepository,
)
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db


def test_users_are_found_by_email_and_id_even_when_disabled() -> None:
    """Lookups include deactivated accounts; callers decide what that means."""
    user = create_user("disabled@example.com", is_active=False)

    assert UserRepository.get_by_email("disabled@example.com") == user
    assert UserRepository.get_by_id(user.id) == user


def test_unknown_users_read_as_none() -> None:
    """Missing emails and ids are None, not an exception."""
    create_user("known@example.com")

    assert UserRepository.get_by_email("unknown@example.com") is None
    assert UserRepository.get_by_email("KNOWN@example.com") is None
    assert UserRepository.get_by_id(987654) is None


def test_verify_password_checks_the_stored_hash() -> None:
    """The right password passes; a wrong one fails."""
    user = create_user("pw@example.com", password="correct horse")

    assert UserRepository.verify_password(user, "correct horse")
    assert not UserRepository.verify_password(user, "wrong")


def test_accounts_without_password_cannot_sign_in_with_one() -> None:
    """SSO-only accounts get an unusable password and the given profile."""
    user = UserRepository.create_without_password(
        "sso@example.com", first_name="Ada", last_name="Lovelace"
    )

    stored = User.objects.get(id=user.id)
    assert not stored.has_usable_password()
    assert not UserRepository.verify_password(stored, "")
    assert (stored.first_name, stored.last_name) == ("Ada", "Lovelace")


def test_update_profile_saves_only_the_given_fields() -> None:
    """Fields not passed keep their stored value, even if changed in memory."""
    user = create_user("profile@example.com", first_name="Old", last_name="Name")
    user.last_name = "Unsaved"

    UserRepository.update_profile(user, first_name="New")

    stored = User.objects.get(id=user.id)
    assert (stored.first_name, stored.last_name) == ("New", "Name")


def test_update_profile_without_fields_writes_nothing() -> None:
    """An empty change set does not save the in-memory instance."""
    user = create_user("noop@example.com", first_name="Kept")
    user.first_name = "Unsaved"

    assert UserRepository.update_profile(user) is user
    assert User.objects.get(id=user.id).first_name == "Kept"


def test_sso_identities_resolve_by_issuer_and_subject() -> None:
    """The binding, not the email, decides the account."""
    user = create_user("bound@example.com")
    SsoIdentityRepository.create(user=user, issuer="https://idp", subject="s-1")

    assert SsoIdentityRepository.get_user("https://idp", "s-1") == user
    assert SsoIdentityRepository.get_user("https://other", "s-1") is None
    assert SsoIdentityRepository.get_user("https://idp", "s-2") is None
    assert SsoIdentityRepository.exists_for_user(user)
    assert not SsoIdentityRepository.exists_for_user(create_user("free@example.com"))


def test_an_identity_binds_to_one_account_only() -> None:
    """The (issuer, subject) pair is unique."""
    SsoIdentityRepository.create(
        user=create_user("first@example.com"), issuer="https://idp", subject="s-1"
    )

    with pytest.raises(IntegrityError), transaction.atomic():
        SsoIdentityRepository.create(
            user=create_user("second@example.com"), issuer="https://idp", subject="s-1"
        )


def _key(user: User, key_hash: str, **fields: object) -> APIKey:
    key = APIKeyRepository.create(
        NewAPIKey(
            user=user,
            name="key",
            key_hash=key_hash,
            key_prefix=key_hash[:12],
            expires_at=None,
            permissions=["workspaces:read"],
        )
    )
    if fields:
        APIKey.objects.filter(id=key.id).update(**fields)
    return key


def test_active_keys_of_active_users_are_found_by_hash() -> None:
    """Revoked keys and keys of deactivated users are invisible to auth."""
    active = create_user("active@example.com")
    offboarded = create_user("offboarded@example.com", is_active=False)
    found = _key(active, "a" * 64)
    _key(active, "b" * 64, is_active=False)
    _key(offboarded, "c" * 64)

    assert APIKeyRepository.get_active_by_hash("a" * 64) == found
    assert APIKeyRepository.get_active_by_hash("b" * 64) is None
    assert APIKeyRepository.get_active_by_hash("c" * 64) is None
    assert APIKeyRepository.get_active_by_hash("d" * 64) is None


def test_keys_are_fetched_only_for_their_owner() -> None:
    """get_for_user scopes by owner."""
    owner = create_user("owner@example.com")
    key = _key(owner, "e" * 64)

    assert APIKeyRepository.get_for_user(key.id, owner) == key
    assert APIKeyRepository.get_for_user(key.id, create_user("x@example.com")) is None


def test_key_writes_persist_permissions_revocation_and_use() -> None:
    """Each write changes only its own column."""
    key = _key(create_user("writes@example.com"), "f" * 64)

    APIKeyRepository.update_permissions(key, ["runners:read"])
    APIKeyRepository.touch_last_used(key)
    APIKeyRepository.deactivate(key)

    stored = APIKey.objects.get(id=key.id)
    assert stored.permissions == ["runners:read"]
    assert stored.last_used_at is not None
    assert not stored.is_active
