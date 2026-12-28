"""Tests for issuing, managing and authenticating API keys."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import APIKey, APIKeyPermission, User
from apps.accounts.services import api_keys
from apps.accounts.services.api_keys import API_KEY_MARKER, APIKeyService
from common.exceptions import NotFoundError, ServiceError
from common.utils import hash_token
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db


@pytest.fixture
def service() -> APIKeyService:
    return APIKeyService()


@pytest.fixture
def owner() -> User:
    return create_user("key-owner@example.com")


def _create(
    service: APIKeyService,
    user: User,
    permissions: list[str] | None = None,
    *,
    expires_at: datetime | None = None,
) -> tuple[APIKey, str]:
    return service.create_key(
        user=user, name="CI", expires_at=expires_at, permissions=permissions
    )


def test_created_key_stores_only_the_hash_and_a_display_prefix(
    service: APIKeyService, owner: User
) -> None:
    """The raw token is returned once; the row keeps its hash and 12 characters."""
    key, token = _create(service, owner, ["workspaces:read"])

    assert token.startswith(API_KEY_MARKER)
    stored = APIKey.objects.get(id=key.id)
    assert stored.key_hash == hash_token(token)
    assert stored.key_prefix == token[:12]
    assert token not in {stored.key_hash, stored.key_prefix, stored.name}
    assert stored.permissions == ["workspaces:read"]


@pytest.mark.parametrize("permissions", [None, []])
def test_omitted_or_empty_permissions_grant_every_permission(
    service: APIKeyService, owner: User, permissions: list[str] | None
) -> None:
    """A key without an explicit allowlist gets the full allowlist."""
    key, _ = _create(service, owner, permissions)

    assert key.permissions == APIKeyPermission.all_values()


def test_unknown_permissions_are_rejected_before_anything_is_stored(
    service: APIKeyService, owner: User
) -> None:
    """Invalid permission names fail with invalid_permissions."""
    with pytest.raises(ServiceError) as raised:
        _create(service, owner, ["workspaces:read", "root"])

    assert raised.value.code == "invalid_permissions"
    assert "root" in raised.value.message
    assert not APIKey.objects.filter(user=owner).exists()


def test_tokens_are_unique_per_key(service: APIKeyService, owner: User) -> None:
    """Two keys never share a token."""
    _, first = _create(service, owner)
    _, second = _create(service, owner)

    assert first != second


def test_list_keys_returns_only_own_keys_newest_first(
    service: APIKeyService, owner: User
) -> None:
    """Listing is scoped to the user."""
    older, _ = _create(service, owner)
    newer, _ = _create(service, owner)
    _create(service, create_user("other@example.com"))
    APIKey.objects.filter(id=older.id).update(
        created_at=timezone.now() - timedelta(days=1)
    )

    assert [key.id for key in service.list_keys(owner)] == [newer.id, older.id]


def test_update_permissions_replaces_the_allowlist(
    service: APIKeyService, owner: User
) -> None:
    """The new list replaces the old one; an empty list means every permission."""
    key, _ = _create(service, owner, ["workspaces:read"])

    service.update_permissions(user=owner, key_id=key.id, permissions=["runners:read"])
    assert APIKey.objects.get(id=key.id).permissions == ["runners:read"]

    service.update_permissions(user=owner, key_id=key.id, permissions=[])
    assert APIKey.objects.get(id=key.id).permissions == APIKeyPermission.all_values()


def test_update_permissions_rejects_unknown_names(
    service: APIKeyService, owner: User
) -> None:
    """The stored list is unchanged after a rejected update."""
    key, _ = _create(service, owner, ["workspaces:read"])

    with pytest.raises(ServiceError):
        service.update_permissions(user=owner, key_id=key.id, permissions=["nope"])

    assert APIKey.objects.get(id=key.id).permissions == ["workspaces:read"]


@pytest.mark.parametrize("action", ["update", "revoke"])
def test_another_users_key_reads_as_not_found(
    service: APIKeyService, owner: User, action: str
) -> None:
    """A user can neither change nor revoke a key they do not own."""
    key, _ = _create(service, owner, ["workspaces:read"])
    intruder = create_user("intruder@example.com")

    actions = {
        "update": lambda: service.update_permissions(
            user=intruder, key_id=key.id, permissions=None
        ),
        "revoke": lambda: service.revoke(user=intruder, key_id=key.id),
    }

    with pytest.raises(NotFoundError):
        actions[action]()

    stored = APIKey.objects.get(id=key.id)
    assert stored.is_active
    assert stored.permissions == ["workspaces:read"]


def test_unknown_key_id_reads_as_not_found(service: APIKeyService, owner: User) -> None:
    """Revoking a key that does not exist fails."""
    with pytest.raises(NotFoundError):
        service.revoke(user=owner, key_id=uuid.uuid4())


def test_authenticate_accepts_an_active_key_and_records_the_use(
    service: APIKeyService, owner: User
) -> None:
    """A valid token returns its key with last_used_at set."""
    key, token = _create(service, owner)
    assert key.last_used_at is None

    authenticated = service.authenticate(token)

    assert authenticated is not None
    assert authenticated.id == key.id
    assert APIKey.objects.get(id=key.id).last_used_at is not None


def test_authenticate_accepts_a_key_before_its_expiry(
    service: APIKeyService, owner: User
) -> None:
    """A key with a future expiry still authenticates."""
    _, token = _create(service, owner, expires_at=timezone.now() + timedelta(hours=1))

    assert service.authenticate(token) is not None


@pytest.mark.parametrize("reason", ["revoked", "expired", "user_disabled"])
def test_authenticate_rejects_unusable_keys_without_recording_a_use(
    service: APIKeyService, owner: User, reason: str
) -> None:
    """Revoked, expired and offboarded keys are refused and never touched."""
    key, token = _create(service, owner)
    if reason == "revoked":
        service.revoke(user=owner, key_id=key.id)
    elif reason == "expired":
        APIKey.objects.filter(id=key.id).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )
    else:
        User.objects.filter(id=owner.id).update(is_active=False)

    assert service.authenticate(token) is None
    assert APIKey.objects.get(id=key.id).last_used_at is None


@pytest.mark.parametrize("token", ["", "kai_unknown", "not-a-key"])
def test_authenticate_rejects_empty_and_unknown_tokens(
    service: APIKeyService, owner: User, token: str
) -> None:
    """Tokens without a stored hash authenticate nobody."""
    _create(service, owner)

    assert service.authenticate(token) is None


def test_a_key_keeps_the_expiry_it_was_created_with(
    service: APIKeyService, owner: User
) -> None:
    expires_at = timezone.now() + timedelta(days=3)

    key, _ = _create(service, owner, expires_at=expires_at)

    assert APIKey.objects.get(id=key.id).expires_at == expires_at


def test_a_key_works_up_to_its_expiry_instant(
    service: APIKeyService, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    expires_at = timezone.now() + timedelta(hours=1)
    _, token = _create(service, owner, expires_at=expires_at)

    monkeypatch.setattr(api_keys, "timezone", _Clock(expires_at))
    assert service.authenticate(token) is not None
    monkeypatch.setattr(api_keys, "timezone", _Clock(expires_at + timedelta(0, 0, 1)))
    assert service.authenticate(token) is None


def test_not_found_names_the_api_key_and_its_id(
    service: APIKeyService, owner: User
) -> None:
    missing = uuid.uuid4()

    with pytest.raises(NotFoundError) as raised:
        service.revoke(user=owner, key_id=missing)

    assert raised.value.message == f"API key '{missing}' not found"
    assert (raised.value.resource, raised.value.identifier) == ("API key", str(missing))


class _Clock:
    """Stands in for django.utils.timezone in the service: a fixed now()."""

    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


def test_revoking_every_key_ends_what_they_opened_for_that_user_alone(
    service: APIKeyService,
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks,
) -> None:
    closed: list[int] = []
    monkeypatch.setattr(
        "apps.accounts.services.sessions.announce_ended_session", closed.append
    )
    tokens = [_create(service, owner)[1] for _ in range(2)]
    _key, foreign = _create(service, create_user("other@example.com"))

    with django_capture_on_commit_callbacks(execute=True):
        service.revoke_all(owner)

    assert [service.authenticate(token) for token in tokens] == [None, None]
    assert service.authenticate(foreign) is not None
    assert closed == [owner.id]
