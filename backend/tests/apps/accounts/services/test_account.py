"""The signed-in user's own name and password."""

from __future__ import annotations

import pytest

from apps.accounts.models import LoginSession, User
from apps.accounts.services.account import AccountService, has_password
from common.exceptions import ConflictError, InvalidRequestError
from tests.apps.accounts.factories import create_user, login_grant

pytestmark = pytest.mark.django_db


@pytest.fixture
def user() -> User:
    return create_user(
        email="account@example.com",
        password="old-password-value",
        first_name="Ada",
        last_name="Lovelace",
    )


def test_renames_trim_names_and_keep_omitted_ones(user: User) -> None:
    updated = AccountService().update_profile(
        user, first_name="  Grace ", last_name=None
    )

    assert (updated.first_name, updated.last_name) == ("Grace", "Lovelace")
    user.refresh_from_db()
    assert (user.first_name, user.last_name) == ("Grace", "Lovelace")


def test_unchanged_names_write_nothing(user: User, django_assert_num_queries) -> None:
    with django_assert_num_queries(0):
        AccountService().update_profile(user, first_name="Ada", last_name=" Lovelace")


def test_names_longer_than_the_model_allows_are_refused(user: User) -> None:
    with pytest.raises(InvalidRequestError, match="150"):
        AccountService().update_profile(user, first_name=None, last_name="x" * 151)
    user.refresh_from_db()
    assert user.last_name == "Lovelace"


def test_a_new_password_ends_every_session(user: User) -> None:
    login_grant(user)
    login_grant(user)

    AccountService().change_password(user, "a-much-better-passphrase-42")

    user.refresh_from_db()
    assert user.check_password("a-much-better-passphrase-42")
    assert not LoginSession.objects.filter(user=user, revoked_at__isnull=True).exists()


def test_passwords_that_break_the_rules_are_refused(user: User) -> None:
    login_grant(user)

    with pytest.raises(InvalidRequestError, match="too short"):
        AccountService().change_password(user, "abc")

    user.refresh_from_db()
    assert user.check_password("old-password-value")
    assert LoginSession.objects.filter(user=user, revoked_at__isnull=True).exists()


def test_accounts_without_a_password_have_none_to_change() -> None:
    sso_user = create_user(email="sso@example.com")

    assert not has_password(sso_user)
    with pytest.raises(ConflictError) as error:
        AccountService().change_password(sso_user, "a-much-better-passphrase-42")
    assert error.value.code == "password_unavailable"


def test_local_accounts_have_a_password(user: User) -> None:
    assert has_password(user)
    user.password = ""
    assert not has_password(user)
