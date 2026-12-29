"""Creating accounts; the signed-in user's own name and password."""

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


def test_new_accounts_sign_in_with_their_password() -> None:
    created = AccountService().create_account(
        email="new@example.com",
        password="a-strong-passphrase-42",
        first_name=" New ",
        last_name="Person",
    )

    assert (created.email, created.first_name, created.last_name) == (
        "new@example.com",
        "New",
        "Person",
    )
    assert created.is_active
    assert created.check_password("a-strong-passphrase-42")
    assert AccountService.account_exists("NEW@example.com")


def test_an_existing_address_in_any_case_cannot_get_a_second_account(
    user: User,
) -> None:
    with pytest.raises(ConflictError) as raised:
        AccountService().create_account(
            email="Account@Example.com",
            password="a-strong-passphrase-42",
            first_name="",
            last_name="",
        )

    assert raised.value.code == "account_exists"
    assert User.objects.count() == 1


def test_a_concurrent_signup_of_the_same_address_conflicts(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The unique email column decides when the lookup raced another signup."""
    monkeypatch.setattr(AccountService, "account_exists", staticmethod(lambda _: False))

    with pytest.raises(ConflictError, match="Sign in instead"):
        AccountService().create_account(
            email=user.email,
            password="a-strong-passphrase-42",
            first_name="",
            last_name="",
        )


@pytest.mark.parametrize(
    ("password", "first_name", "message"),
    [
        ("short", "", "too short"),
        ("newperson-example", "", "too similar"),
        ("a-strong-passphrase-42", "x" * 151, "at most 150"),
    ],
)
def test_new_accounts_follow_the_password_and_name_rules(
    password: str, first_name: str, message: str
) -> None:
    with pytest.raises(InvalidRequestError, match=message):
        AccountService().create_account(
            email="newperson@example.com",
            password=password,
            first_name=first_name,
            last_name="",
        )

    assert not User.objects.filter(email="newperson@example.com").exists()
