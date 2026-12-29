"""Login sessions: listing, ending them and the grants of browser surfaces."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.events import login_sessions_ended
from apps.accounts.models import APIKey, LoginSession, User
from apps.accounts.services.api_keys import APIKeyService
from apps.accounts.services.sessions import (
    LoginSessionService,
    api_key_ref,
    session_ref,
)
from common.exceptions import NotFoundError
from tests.apps.accounts.factories import create_user, login_grant

pytestmark = pytest.mark.django_db


@pytest.fixture
def user() -> User:
    return create_user(email="sessions@example.com", password="secret-password")


def _id(ref: str) -> uuid.UUID:
    return uuid.UUID(ref.removeprefix("s:"))


def test_session_grants_last_as_long_as_their_session(user: User) -> None:
    grant = login_grant(user)
    other = create_user(email="other@example.com", password="other-password")
    live = LoginSessionService.grant_live

    assert live(grant.session, user.id)
    assert not live(grant.session, other.id)
    assert not live(session_ref(uuid.uuid4()), user.id)
    LoginSessionService().end(user, _id(grant.session))
    assert not live(grant.session, user.id)


def test_a_new_password_ends_session_grants_by_any_path(user: User) -> None:
    grant = login_grant(user)

    user.set_password("changed-in-the-admin")
    user.save(update_fields=["password"])

    assert not LoginSessionService.grant_live(grant.session, user.id)


@pytest.mark.parametrize("ref", ["", "s:", "s:not-a-uuid", "k:nope", "x:1", "token"])
def test_malformed_grants_admit_nobody(user: User, ref: str) -> None:
    assert not LoginSessionService.grant_live(ref, user.id)


def test_api_key_grants_last_as_long_as_their_key(user: User) -> None:
    service = APIKeyService()
    key, _token = service.create_key(
        user=user, name="viewer", expires_at=None, permissions=[]
    )
    ref = api_key_ref(key.id)
    other = create_user(email="key-other@example.com")
    live = LoginSessionService.grant_live

    assert live(ref, user.id)
    assert not live(ref, other.id)
    APIKey.objects.filter(id=key.id).update(expires_at=timezone.now())
    assert not live(ref, user.id)
    APIKey.objects.filter(id=key.id).update(expires_at=None)
    User.objects.filter(id=user.id).update(is_active=False)
    assert not live(ref, user.id)
    User.objects.filter(id=user.id).update(is_active=True)
    service.revoke(user=user, key_id=key.id)
    assert not live(ref, user.id)


@pytest.fixture
def announced(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Collect the users whose open connections read their sessions again."""
    users: list[int] = []
    monkeypatch.setattr(
        "apps.accounts.services.sessions.announce_ended_session", users.append
    )
    return users


def test_revoking_an_api_key_closes_what_it_opened(
    user: User, announced: list[int], django_capture_on_commit_callbacks
) -> None:
    key, _token = APIKeyService().create_key(
        user=user, name="viewer", expires_at=None, permissions=[]
    )

    with django_capture_on_commit_callbacks() as committed:
        APIKeyService().revoke(user=user, key_id=key.id)

    assert announced == []
    for callback in committed:
        callback()
    assert announced == [user.id]


def test_ending_sessions_closes_their_connections_once_committed(
    user: User, announced: list[int], django_capture_on_commit_callbacks
) -> None:
    first, _second = login_grant(user), login_grant(user)
    service = LoginSessionService()

    with django_capture_on_commit_callbacks() as committed:
        service.end(user, _id(first.session))
    assert announced == []
    for callback in committed:
        callback()
    assert announced == [user.id]

    with django_capture_on_commit_callbacks(execute=True):
        service.end_all(user)
    # Once for all of them; a sign-out that ends nothing announces nothing.
    assert announced == [user.id] * 2
    with django_capture_on_commit_callbacks(execute=True):
        service.end_all(user)
    assert announced == [user.id] * 2


def test_the_end_of_sessions_is_announced_once_committed(
    user: User, django_capture_on_commit_callbacks
) -> None:
    announced: list[list[uuid.UUID]] = []

    def receive(*, session_ids: list[uuid.UUID], **_signal: object) -> None:
        announced.append(session_ids)

    login_sessions_ended.connect(receive)
    try:
        session = _id(login_grant(user).session)
        with django_capture_on_commit_callbacks() as committed:
            LoginSessionService().end(user, session)
        assert announced == []
        for callback in committed:
            callback()
        with django_capture_on_commit_callbacks(execute=True):
            LoginSessionService().end_all(user)  # None is left.
        assert announced == [[session]]
    finally:
        login_sessions_ended.disconnect(receive)


def test_only_open_sessions_of_the_user_can_be_ended(user: User) -> None:
    grant = login_grant(user)
    other = create_user(email="third@example.com", password="third-password")
    foreign = login_grant(other)
    service = LoginSessionService()

    with pytest.raises(NotFoundError):
        service.end(user, _id(foreign.session))
    LoginSession.objects.filter(id=_id(grant.session)).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    with pytest.raises(NotFoundError):
        service.end(user, _id(grant.session))
    assert LoginSessionService.grant_live(foreign.session, other.id)


def test_the_list_shows_live_sessions_with_their_device(user: User) -> None:
    current = login_grant(user, "Mozilla/5.0 (Macintosh; Mac OS X) Safari/605.1")
    login_grant(user, "okhttp/4.12.0")
    revoked = login_grant(user, "curl/8")
    LoginSession.objects.filter(id=_id(revoked.session)).update(
        revoked_at=timezone.now()
    )

    sessions = LoginSessionService().list(user, _id(current.session))

    assert sorted((s.device, s.current) for s in sessions) == [
        ("OpenCuria app on Android", False),
        ("Safari on macOS", True),
    ]


def test_sessions_of_an_old_password_are_not_listed(user: User) -> None:
    login_grant(user)
    user.set_password("another-password")
    user.save(update_fields=["password"])

    assert LoginSessionService().list(user, None) == []
