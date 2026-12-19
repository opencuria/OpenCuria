"""Password reset links: signed, expiring, single-use and only for local passwords."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.core import mail as django_mail
from django.core import signing
from django.utils import timezone
from pytest_django.fixtures import Settings

from apps.accounts.models import LoginSession, User
from apps.accounts.services.password_reset import (
    ADMIN_LINK_LIFETIME,
    EMAIL_LINK_LIFETIME,
    PasswordResetService,
)
from common.exceptions import ConflictError, InvalidRequestError, LinkInvalidError
from common.mail import EmailNotSentError
from tests.apps.accounts.factories import create_user, login_grant
from tests.support.mail import enable_email, send_inline

pytestmark = pytest.mark.django_db

NEW_PASSWORD = "a-much-better-passphrase-42"


@pytest.fixture
def user() -> User:
    return create_user(email="reset@example.com", password="old-password-value")


def token_of(url: str) -> str:
    """Return the token of a reset link."""
    prefix = "http://testserver/reset-password/"
    assert url.startswith(prefix), url
    return url.removeprefix(prefix)


@pytest.fixture(autouse=True)
def _public_url(settings: Settings) -> None:
    settings.PUBLIC_URL = "http://testserver"


def test_links_point_at_the_web_app_and_expire_after_their_lifetime(
    user: User,
) -> None:
    before = timezone.now()

    link = PasswordResetService().link(user, ADMIN_LINK_LIFETIME)

    assert link.url.startswith("http://testserver/reset-password/")
    assert before + ADMIN_LINK_LIFETIME <= link.expires_at
    assert link.expires_at <= timezone.now() + ADMIN_LINK_LIFETIME
    assert PasswordResetService().user_of(token_of(link.url)) == user


def test_a_link_sets_the_password_once_and_ends_every_session(user: User) -> None:
    login_grant(user)
    token = token_of(PasswordResetService().link(user, EMAIL_LINK_LIFETIME).url)
    other = token_of(PasswordResetService().link(user, ADMIN_LINK_LIFETIME).url)

    PasswordResetService().reset(token, NEW_PASSWORD)

    user.refresh_from_db()
    assert user.check_password(NEW_PASSWORD)
    assert not LoginSession.objects.filter(user=user, revoked_at__isnull=True).exists()
    for used in (token, other):
        with pytest.raises(LinkInvalidError):
            PasswordResetService().reset(used, "yet-another-passphrase-7")


def test_expired_links_stop_working(user: User) -> None:
    token = token_of(PasswordResetService().link(user, timedelta(seconds=-1)).url)

    with pytest.raises(LinkInvalidError) as raised:
        PasswordResetService().user_of(token)

    assert raised.value.code == "link_invalid"


@pytest.mark.parametrize(
    "payload",
    [
        "not-a-list",
        [1, 2],
        ["1", 2, "state"],
    ],
)
def test_forged_and_malformed_tokens_are_invalid(user: User, payload: object) -> None:
    signed = signing.dumps(payload, salt="opencuria.accounts.password-reset")

    for token in (signed, "garbage", signing.dumps([user.pk, 9e9, "x"])):
        with pytest.raises(LinkInvalidError):
            PasswordResetService().user_of(token)


def test_links_end_with_a_new_email_deactivation_or_deletion(user: User) -> None:
    def fresh() -> str:
        return token_of(PasswordResetService().link(user, EMAIL_LINK_LIFETIME).url)

    token = fresh()
    user.email = "renamed@example.com"
    user.save(update_fields=["email"])
    with pytest.raises(LinkInvalidError):
        PasswordResetService().user_of(token)

    token = fresh()
    user.is_active = False
    user.save(update_fields=["is_active"])
    with pytest.raises(LinkInvalidError):
        PasswordResetService().user_of(token)

    user.is_active = True
    user.save(update_fields=["is_active"])
    token = fresh()
    user.delete()
    with pytest.raises(LinkInvalidError):
        PasswordResetService().user_of(token)


def test_sso_only_accounts_get_no_link() -> None:
    sso_user = create_user(email="sso@example.com")

    with pytest.raises(ConflictError) as raised:
        PasswordResetService().link(sso_user, ADMIN_LINK_LIFETIME)

    assert raised.value.code == "password_unavailable"


def test_new_passwords_follow_the_rules_and_keep_the_link(user: User) -> None:
    token = token_of(PasswordResetService().link(user, EMAIL_LINK_LIFETIME).url)

    with pytest.raises(InvalidRequestError, match="too short"):
        PasswordResetService().reset(token, "short")

    assert PasswordResetService().user_of(token) == user


def test_requests_need_an_instance_that_sends_email(
    user: User, settings: Settings
) -> None:
    settings.SMTP_HOST = ""

    with pytest.raises(EmailNotSentError, match="does not send email"):
        PasswordResetService().request_by_email(user.email)


def test_requests_mail_a_one_hour_link_to_the_account(
    user: User,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    mailoutbox: list[django_mail.EmailMessage],
) -> None:
    enable_email(settings)
    send_inline(monkeypatch)

    PasswordResetService().request_by_email(" reset@example.com ")

    assert len(mailoutbox) == 1
    sent = mailoutbox[0]
    assert (sent.to, sent.subject) == (
        ["reset@example.com"],
        "Reset your OpenCuria password",
    )
    url = next(
        line for line in str(sent.body).splitlines() if "/reset-password/" in line
    )
    assert PasswordResetService().user_of(token_of(url)) == user
    assert "for one hour" in str(sent.body)


def test_unknown_disabled_and_sso_accounts_get_no_mail(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    mailoutbox: list[django_mail.EmailMessage],
) -> None:
    enable_email(settings)
    send_inline(monkeypatch)
    create_user(email="sso@example.com")
    create_user(email="off@example.com", password="secret-value-1", is_active=False)

    for email in ("nobody@example.com", "sso@example.com", "off@example.com"):
        PasswordResetService().request_by_email(email)

    assert mailoutbox == []
